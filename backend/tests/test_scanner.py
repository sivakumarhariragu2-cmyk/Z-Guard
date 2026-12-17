from pathlib import Path
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app
from app.services.scanner.validators import luhn_validate, verhoeff_validate


def _make_verhoeff_aadhaar(prefix11: str) -> str:
    """Generate a synthetic 12-digit Verhoeff-valid test number."""
    for d in range(10):
        cand = f"{prefix11}{d}"
        if verhoeff_validate(cand):
            return f"{cand[:4]} {cand[4:8]} {cand[8:]}"
    raise RuntimeError("Could not generate Verhoeff test number")


@pytest.fixture()
def client(tmp_path: Path):
    db_path = tmp_path / "test_scanner.db"
    storage_path = tmp_path / "storage"
    test_settings = Settings(database_url=f"sqlite:///{db_path}", storage_dir=str(storage_path))

    engine = create_engine(
        test_settings.database_url, connect_args={"check_same_thread": False}, future=True
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
    Base.metadata.create_all(bind=engine)

    app = create_app()

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as test_client:
        yield test_client

    engine.dispose()


def _upload_and_extract_pdf(client: TestClient, pages_text: list[str]) -> str:
    pdf = pymupdf.open()
    for text in pages_text:
        p = pdf.new_page()
        p.insert_text((50, 72), text)
    pdf_bytes = pdf.tobytes()
    pdf.close()

    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("synthetic.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 200
    doc_id = up.json()["document"]["id"]
    ext = client.post(f"/api/v1/documents/{doc_id}/extract")
    assert ext.status_code == 200
    return doc_id


def test_scan_requires_extraction_first(client: TestClient):
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("raw.txt", b"Email: test@example.com", "text/plain")},
    )
    doc_id = up.json()["document"]["id"]
    res = client.post(f"/api/v1/documents/{doc_id}/scan", json={})
    assert res.status_code == 400
    assert "extracted" in res.json()["detail"].lower()


def test_multipage_scanner_validators_and_false_positives(client: TestClient):
    valid_aadhaar = _make_verhoeff_aadhaar("23456789012")
    invalid_aadhaar_digits = valid_aadhaar[:-1] + str((int(valid_aadhaar[-1]) + 1) % 10)
    assert verhoeff_validate(valid_aadhaar.replace(" ", ""))
    assert not verhoeff_validate(invalid_aadhaar_digits.replace(" ", ""))
    assert luhn_validate("4532015112830366")
    assert not luhn_validate("4532015112830367")

    page1 = (
        f"STRICTLY CONFIDENTIAL\n"
        f"Aadhaar: {valid_aadhaar}\n"
        f"Invalid Aadhaar: {invalid_aadhaar_digits}\n"
        f"PAN: ABCPE1234F\n"
        f"Email: operator@zguard-test.example\n"
        f"Mobile: +91 9876543210\n"
    )
    page2 = (
        "IFSC: SBIN0001234\n"
        "Account No: 123456789012\n"
        "Unrelated ID: 123456789012\n"
        "Card: 4532 0151 1283 0366\n"
        "Bad Card: 4532 0151 1283 0367\n"
        "api_key=sk-testSyntheticKey123456789012\n"
    )

    doc_id = _upload_and_extract_pdf(client, [page1, page2])
    scan_res = client.post(f"/api/v1/documents/{doc_id}/scan", json={})
    assert scan_res.status_code == 200
    body = scan_res.json()
    assert body["total_detections"] >= 9

    cats = [d["category"] for d in body["detections"]]
    assert "aadhaar" in cats
    assert "pan" in cats
    assert "email" in cats
    assert "phone" in cats
    assert "ifsc" in cats
    assert "bank_account" in cats
    assert "card" in cats
    assert "credential" in cats
    assert "business_confidential" in cats

    # Unrelated 12-digit ID without bank/Aadhaar context should NOT be detected as bank_account
    bank_dets = [d for d in body["detections"] if d["category"] == "bank_account"]
    assert len(bank_dets) == 1

    # Invalid card (bad Luhn) should NOT be detected
    card_dets = [d for d in body["detections"] if d["category"] == "card"]
    assert len(card_dets) == 1

    # Raw secrets must never appear in audit logs
    audit_res = client.get("/api/v1/audit")
    audit_text = " ".join(e["detail"] for e in audit_res.json())
    assert "sk-testSyntheticKey123456789012" not in audit_text
    assert valid_aadhaar not in audit_text

    # Test human review workflow (approve + edit)
    first_det = body["detections"][0]
    rev = client.patch(
        f"/api/v1/documents/{doc_id}/detections/{first_det['id']}",
        json={"status": "edited", "edited_replacement": "[CUSTOM_MASK]"},
    )
    assert rev.status_code == 200
    assert rev.json()["status"] == "edited"
    assert rev.json()["edited_replacement"] == "[CUSTOM_MASK]"

    # Persisted GET /scan reflects review decision
    get_scan = client.get(f"/api/v1/documents/{doc_id}/scan")
    assert get_scan.status_code == 200
    updated = next(d for d in get_scan.json()["detections"] if d["id"] == first_det["id"])
    assert updated["status"] == "edited"


def test_empty_extraction_produces_zero_detections(client: TestClient):
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("empty_text.txt", b"   \n  ", "text/plain")},
    )
    doc_id = up.json()["document"]["id"]
    client.post(f"/api/v1/documents/{doc_id}/extract")
    scan_res = client.post(f"/api/v1/documents/{doc_id}/scan", json={})
    assert scan_res.status_code == 200
    assert scan_res.json()["total_detections"] == 0


def test_passport_rejects_arbitrary_words_and_detects_hyphenated_phone_and_repeated_values(
    client: TestClient,
):
    text = (
        "Passport: helloi\n"
        "Passport: A1234567\n"
        "Phone: +91-98765-43210\n"
        "Address: 42 MG Road, Sector 5, Chennai 600001\n"
        "Email: repeat@example.com and again repeat@example.com\n"
    )
    doc_id = _upload_and_extract_pdf(client, [text])
    res = client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()
    cats = [d["category"] for d in res["detections"]]

    # 'helloi' must NOT be detected as passport; 'A1234567' MUST be detected
    passports = [d for d in res["detections"] if d["category"] == "passport"]
    assert len(passports) == 1
    assert "helloi" not in passports[0]["value_preview"].lower()

    assert "phone" in cats
    assert "address" in cats
    # Repeated email must produce 2 separate detections with distinct offsets
    emails = [d for d in res["detections"] if d["category"] == "email"]
    assert len(emails) == 2
    assert emails[0]["start_offset"] != emails[1]["start_offset"]
