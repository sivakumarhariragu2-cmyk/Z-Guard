import re
from pathlib import Path
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app


@pytest.fixture()
def client(tmp_path: Path):
    db_path = tmp_path / "test_protection.db"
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
        yield test_client, storage_path

    engine.dispose()


def _create_multipage_pdf(pages: list[str], author: str = "SensitiveAuthor") -> bytes:
    pdf = pymupdf.open()
    pdf.set_metadata({"author": author, "title": "Confidential HR Record"})
    for txt in pages:
        p = pdf.new_page()
        p.insert_text((50, 72), txt)
    data = pdf.tobytes()
    pdf.close()
    return data


def test_translation_en_to_ta_and_ta_to_en_with_placeholders(client, monkeypatch):
    test_client, _ = client
    pdf_bytes = _create_multipage_pdf(
        [
            "Employee Email: alice@example.com\nThe security report is ready for review.",
            "Page two notes: PAN ABCPE1234F must be protected before sharing.",
        ]
    )

    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("hr.pdf", pdf_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    scan = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()
    assert scan["total_detections"] >= 2

    # 1. Genuine English -> Tamil translation
    tr = test_client.post(
        f"/api/v1/documents/{doc_id}/translate",
        json={"target_language": "ta", "mask_before_processing": True},
    )
    assert tr.status_code == 200, tr.text
    tr_data = tr.json()
    assert tr_data["target_language"] == "ta"
    assert tr_data["placeholders_preserved"] >= 2
    assert "[REDACTED_EMAIL]" in tr_data["full_translated_text"]
    assert "[REDACTED_PAN]" in tr_data["full_translated_text"]
    assert "alice@example.com" not in tr_data["full_translated_text"]
    assert "ABCPE1234F" not in tr_data["full_translated_text"]
    assert "--- Page 1 ---" in tr_data["full_translated_text"]
    assert "--- Page 2 ---" in tr_data["full_translated_text"]
    # Verify actual Tamil Unicode characters exist in output
    assert re.search(r"[\u0B80-\u0BFF]", tr_data["full_translated_text"])

    # 2. Genuine Tamil -> English translation (using UTF-8 .txt with Tamil text + masked placeholder)
    ta_up = test_client.post(
        "/api/v1/documents/upload",
        files={
            "file": (
                "tamil.txt",
                "பாதுகாப்பு அறிக்கை ஆய்வுக்கு தயாராக உள்ளது. [REDACTED_EMAIL]".encode("utf-8"),
                "text/plain",
            )
        },
    )
    ta_doc_id = ta_up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{ta_doc_id}/extract")
    ta_tr = test_client.post(
        f"/api/v1/documents/{ta_doc_id}/translate",
        json={"target_language": "en", "mask_before_processing": True},
    )
    assert ta_tr.status_code == 200, ta_tr.text
    ta_out = ta_tr.json()["full_translated_text"]
    assert "[REDACTED_EMAIL]" in ta_out
    assert re.search(r"[A-Za-z]{3,}", ta_out)

    # 3. Unsupported language returns 400
    bad_tr = test_client.post(
        f"/api/v1/documents/{doc_id}/translate",
        json={"target_language": "xx"},
    )
    assert bad_tr.status_code == 400

    # 4. Missing model / unconfigured provider returns 501
    from app.services.document_service import _translation_provider

    monkeypatch.setattr(_translation_provider, "is_configured", lambda: False)
    unconf = test_client.post(
        f"/api/v1/documents/{doc_id}/translate",
        json={"target_language": "ta"},
    )
    assert unconf.status_code == 501
    assert "Translation provider not configured" in unconf.json()["detail"]


def test_summarization_ranking(client):
    test_client, _ = client
    pdf_bytes = _create_multipage_pdf(
        [
            "STRICTLY CONFIDENTIAL\nEmployee Email: alice@example.com\nQuarterly security review meeting scheduled on 15/05/2026 for compliance.",
            "Page two notes: PAN ABCPE1234F must be protected before sharing with external auditors.",
        ]
    )

    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("hr_sum.pdf", pdf_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    test_client.post(f"/api/v1/documents/{doc_id}/scan", json={})

    # Summarize preserving source references and deprioritizing watermark header
    sm = test_client.post(
        f"/api/v1/documents/{doc_id}/summarize",
        json={"mask_before_processing": True},
    )
    assert sm.status_code == 200
    sm_data = sm.json()
    assert "[Page 1]" in sm_data["short_summary"]
    assert not sm_data["short_summary"].startswith("[Page 1] STRICTLY CONFIDENTIAL")
    assert "alice@example.com" not in sm_data["detailed_summary"]
    assert any("15/05/2026" in item for item in sm_data["key_dates_and_entities"])
    assert len(sm_data["confidentiality_warnings"]) >= 1


def test_summarization_empty_extraction(client):
    test_client, _ = client
    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("blank.txt", b"   \n", "text/plain")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    sm = test_client.post(f"/api/v1/documents/{doc_id}/summarize", json={})
    assert sm.status_code == 200
    assert "No extractable text" in sm.json()["short_summary"]


def test_multipage_pdf_redaction_requires_verification_before_download(client):
    test_client, storage_path = client
    pdf_bytes = _create_multipage_pdf(
        [
            "Public Header Page 1\nEmail: secret.user@example.com\nPublic Footer 1",
            "Public Header Page 2\nPAN: ABCPE1234F\nPublic Footer 2",
        ],
        author="InternalHRAdmin",
    )

    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("multi.pdf", pdf_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    scan = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()

    for det in scan["detections"]:
        test_client.patch(
            f"/api/v1/documents/{doc_id}/detections/{det['id']}",
            json={"status": "approved"},
        )

    red_res = test_client.post(
        f"/api/v1/documents/{doc_id}/redact",
        json={"strip_metadata": True},
    )
    assert red_res.status_code == 200
    assert red_res.json()["verified"] is False

    # Download BEFORE verification must be blocked (403 Forbidden)
    blocked_dl = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert blocked_dl.status_code == 403

    # Verify independently -> passes -> download permitted (200 OK)
    ver_res = test_client.post(f"/api/v1/documents/{doc_id}/verify")
    assert ver_res.status_code == 200
    assert ver_res.json()["status"] == "Verified"

    dl_res = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl_res.status_code == 200
    redacted_pdf = pymupdf.open(stream=dl_res.content, filetype="pdf")
    p1_text = redacted_pdf.load_page(0).get_text("text")
    p2_text = redacted_pdf.load_page(1).get_text("text")
    assert "secret.user@example.com" not in p1_text
    assert "Public Header Page 1" in p1_text
    assert "ABCPE1234F" not in p2_text
    assert (redacted_pdf.metadata or {}).get("author", "") == ""
    redacted_pdf.close()

    # Original file must still be intact
    orig_doc = pymupdf.open(str(storage_path / f"{doc_id}.pdf"))
    assert "secret.user@example.com" in orig_doc.load_page(0).get_text("text")
    orig_doc.close()
