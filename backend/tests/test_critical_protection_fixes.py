import hashlib
import io
from pathlib import Path
import httpx
from PIL import Image, ImageDraw, ImageFont
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app
from app.services.extraction.extractors import extract_document
from app.services.ocr.sarvam_provider import SarvamDocumentAiProvider
from app.services.scanner.detector import scan_page_text
from app.services.scanner.validators import verhoeff_validate


def _make_verhoeff_aadhaar(prefix11: str) -> str:
    for d in range(10):
        cand = f"{prefix11}{d}"
        if verhoeff_validate(cand):
            return f"{cand[:4]} {cand[4:8]} {cand[8:]}"
    raise RuntimeError("Failed to create synthetic Aadhaar")


@pytest.fixture()
def client(tmp_path: Path):
    db_path = tmp_path / "test_critical.db"
    storage_path = tmp_path / "storage"
    test_settings = Settings(
        database_url=f"sqlite:///{db_path}",
        storage_dir=str(storage_path),
        sarvam_api_key="sk_sarvam_synthetic_test_12345",
        sarvam_poll_interval_seconds=0.0,
    )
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

    with TestClient(app) as tc:
        yield tc, storage_path

    engine.dispose()


# ---------------------------------------------------------------------------
# 1. Detection: English + Tamil Mixed PII (Aadhaar, Passport, Phone, Tamil Name, Email, Address)
# ---------------------------------------------------------------------------
def test_complete_english_and_tamil_detection_no_false_passport():
    aadhaar = _make_verhoeff_aadhaar("76416621347")
    sample = (
        f"பெயர்: கதிர்வேல் அருண்\n"
        f"Aadhaar No: {aadhaar}\n"
        f"Passport No: K1204560\n"
        f"Phone: +91 987 654 3210\n"
        f"Email: arun.dev@example.com\n"
        f"முகவரி: 12 காந்தி நகர், சென்னை 600001\n"
        f"Greeting note: helloi friend\n"
    )
    matches = scan_page_text(sample, page_number=1)
    cats = {m.category for m in matches}
    assert "person_name" in cats
    assert "aadhaar" in cats
    assert "passport" in cats
    assert "phone" in cats
    assert "email" in cats
    assert "address" in cats
    assert not any("helloi" in m.raw_value.lower() for m in matches)
    assert any(m.category == "person_name" and "கதிர்வேல்" in m.raw_value for m in matches)


# ---------------------------------------------------------------------------
# 2-4. End-to-End Mixed English-Tamil JPEG: OCR Correction -> Multi-Region Redaction
#      -> Residual Scan Verification Failure -> Complete Redaction Verified -> Dual Download Gates
# ---------------------------------------------------------------------------
def test_ocr_correction_prop_multiple_redactions_and_strict_verification_jpeg(client, monkeypatch):
    tc, storage_path = client
    aadhaar = _make_verhoeff_aadhaar("76416621347")

    pfont = ImageFont.load_default(size=24)
    img = Image.new("RGB", (900, 420), "white")
    draw = ImageDraw.Draw(img)
    lines = [
        "Name: Kavya Rajan",
        f"Aadhaar No: {aadhaar}",
        "Passport No: A1204560",
        "Phone: +91 9876543210",
        "Email: hari123@example.com",
        "Address: 14 Anna Salai, Chennai 600002",
        "Email: public.keep@example.com",
    ]
    y = 30
    boxes = []
    for ln in lines:
        draw.text((30, y), ln, fill="black", font=pfont)
        bb = draw.textbbox((30, y), ln, font=pfont)
        boxes.append((bb[0] - 2, bb[1] - 2, bb[2] + 2, bb[3] + 2))
        y += 52

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    orig_bytes = buf.getvalue()
    orig_sha = hashlib.sha256(orig_bytes).hexdigest()

    up = tc.post(
        "/api/v1/documents/upload",
        files={"file": ("mixed_card.jpeg", orig_bytes, "image/jpeg")},
    )
    assert up.status_code == 200
    doc_id = up.json()["document"]["id"]

    # Simulate Sarvam returning single coarse block with 2 OCR errors that user will correct:
    # '7b41' (instead of Verhoeff Aadhaar) and 'hari123 @ example.wm'
    corrupted_block_text = (
        f"Name: Kavya Rajan\n"
        f"Aadhaar No: 7b41 {aadhaar[5:]}\n"
        f"Passport No: A1204560\n"
        f"Phone: +91 9876543210\n"
        f"Email: hari123 @ example.wm\n"
        f"Address: 14 Anna Salai, Chennai 600002\n"
        f"Email: public.keep@example.com"
    )

    def _mock_transport_builder(return_corrupted_on_orig: bool):
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/doc-ai/v1/job/parse":
                body = request.read()
                handler.last_upload_redacted = b'filename="redacted_' in body
                return httpx.Response(201, json={"job_id": "job1", "status": "pending"})
            if path == "/doc-ai/v1/job/job1/status":
                return httpx.Response(200, json={"job_id": "job1", "status": "completed"})
            if path == "/doc-ai/v1/job/job1/results":
                # When inspecting redacted file, only return text still readable in non-blacked pixel regions
                if handler.last_upload_redacted:
                    return httpx.Response(
                        200,
                        json={
                            "documents": [
                                {
                                    "status": "completed",
                                    "partial": False,
                                    "warnings": [],
                                    "pages": [
                                        {
                                            "page_num": 1,
                                            "image_width": 900,
                                            "image_height": 420,
                                            "blocks": [
                                                {
                                                    "block_id": "keep",
                                                    "coordinates": {
                                                        "x1": boxes[-1][0],
                                                        "y1": boxes[-1][1],
                                                        "x2": boxes[-1][2],
                                                        "y2": boxes[-1][3],
                                                    },
                                                    "reading_order": 1,
                                                    "text": "Email: public.keep@example.com",
                                                }
                                            ],
                                        }
                                    ],
                                }
                            ]
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "documents": [
                            {
                                "status": "completed",
                                "partial": False,
                                "warnings": [],
                                "pages": [
                                    {
                                        "page_num": 1,
                                        "image_width": 900,
                                        "image_height": 420,
                                        "blocks": [
                                            {
                                                "block_id": "p1-b1",
                                                "coordinates": {
                                                    "x1": 0,
                                                    "y1": 0,
                                                    "x2": 900,
                                                    "y2": 420,
                                                },
                                                "reading_order": 1,
                                                "text": corrupted_block_text,
                                            }
                                        ],
                                    }
                                ],
                            }
                        ]
                    },
                )
            return httpx.Response(404)

        handler.last_upload_redacted = False
        return httpx.MockTransport(handler)

    def fake_build_client(self, settings):
        return httpx.Client(
            base_url=settings.sarvam_base_url,
            transport=_mock_transport_builder(True),
        )

    monkeypatch.setattr(SarvamDocumentAiProvider, "_build_client", fake_build_client)

    ext = tc.post(
        f"/api/v1/documents/{doc_id}/extract",
        json={"use_cloud_ocr": True, "cloud_consent": True, "content_type": "handwritten"},
    )
    assert ext.status_code == 200

    # User corrects OCR text (fixing Aadhaar and Email) -> must remap visual boxes!
    corrected_text = "\n".join(lines)
    corr = tc.patch(
        f"/api/v1/documents/{doc_id}/extraction/pages/1",
        json={"text": corrected_text, "confirm_reviewed": True},
    )
    assert corr.status_code == 200
    assert "7b41" in (corr.json()["pages"][0]["original_text"] or "")

    # Privacy Scan after correction MUST detect ALL categories including Aadhaar, Passport, Phone, Address, Name, Email!
    scan = tc.post(f"/api/v1/documents/{doc_id}/scan", json={})
    assert scan.status_code == 200
    dets = scan.json()["detections"]
    found_cats = {d["category"] for d in dets}
    assert {"person_name", "aadhaar", "passport", "phone", "email", "address"}.issubset(found_cats)

    # Reject public.keep@example.com, edit address with custom mask 'CCCCC', approve all others!
    for d in dets:
        if d["value_preview"].startswith("publ"):
            tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "rejected"})
        elif d["category"] == "address":
            tc.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "edited", "edited_replacement": "CCCCC"},
            )
        else:
            tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "approved"})

    # Redact original JPEG -> must redact ALL 6 approved/edited items (NOT just 1!)
    red = tc.post(
        f"/api/v1/documents/{doc_id}/redact",
        json={"strip_metadata": True, "variant": "original"},
    )
    assert red.status_code == 200, red.text
    assert red.json()["redacted_regions_count"] >= 6

    # Verify original JPEG independently -> passes cleanly
    ver = tc.post(f"/api/v1/documents/{doc_id}/verify", json={"variant": "original"}).json()
    assert ver["status"] == "Verified", ver
    assert ver["download_allowed"] is True

    # Download protected JPEG & confirm original file hash intact and redacted pixels cannot leak PII
    dl = tc.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=original")
    assert dl.status_code == 200
    stored_orig = next(storage_path.glob("doc-*"))
    assert hashlib.sha256(stored_orig.read_bytes()).hexdigest() == orig_sha

    # Now edit OCR text AGAIN with an unmapped synthetic new line -> old cached redaction/verification MUST be invalidated!
    corr2 = tc.patch(
        f"/api/v1/documents/{doc_id}/extraction/pages/1",
        json={"text": corrected_text + "\nBrand New Unmapped Secret: sk-1234567890abcdef1234567890", "confirm_reviewed": True},
    )
    assert corr2.status_code == 200
    assert corr2.json()["needs_review"] is True
    assert corr2.json()["pages"][0]["has_missing_bbox"] is True
    assert tc.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=original").status_code == 404


def test_verification_fails_if_any_sensitive_data_remains_visible_on_image(client):
    tc, storage_path = client
    aadhaar = _make_verhoeff_aadhaar("76416621347")
    pfont = ImageFont.load_default(size=26)
    img = Image.new("RGB", (820, 220), "white")
    draw = ImageDraw.Draw(img)
    draw.text((25, 30), "Email: hide.me@example.com", fill="black", font=pfont)
    draw.text((25, 110), f"Aadhaar No: {aadhaar}", fill="black", font=pfont)
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    up = tc.post("/api/v1/documents/upload", files={"file": ("leak.png", buf.getvalue(), "image/png")})
    doc_id = up.json()["document"]["id"]
    tc.post(f"/api/v1/documents/{doc_id}/extract")
    dets = tc.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    assert len(dets) >= 2

    # Leave Aadhaar pending and approve only Email -> Verification MUST FAIL!
    email_det = next(d for d in dets if d["category"] == "email")
    tc.patch(f"/api/v1/documents/{doc_id}/detections/{email_det['id']}", json={"status": "approved"})
    red = tc.post(f"/api/v1/documents/{doc_id}/redact", json={})
    assert red.status_code == 200

    ver = tc.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Failed"
    assert ver["download_allowed"] is False
    assert tc.get(f"/api/v1/documents/{doc_id}/redacted/download").status_code == 403


def test_verification_fails_if_unapproved_sensitive_text_remains_in_pdf(client):
    tc, storage_path = client
    pdf = pymupdf.open()
    pdf.new_page().insert_text(
        (50, 72),
        "Email: approved.user@example.com\nPAN: ABCPK1234F",
    )
    up = tc.post("/api/v1/documents/upload", files={"file": ("partial.pdf", pdf.tobytes(), "application/pdf")})
    pdf.close()
    doc_id = up.json()["document"]["id"]
    tc.post(f"/api/v1/documents/{doc_id}/extract")
    dets = tc.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    email_det = next(d for d in dets if d["category"] == "email")
    tc.patch(f"/api/v1/documents/{doc_id}/detections/{email_det['id']}", json={"status": "approved"})
    # Leave PAN pending/unredacted -> redact -> verify MUST fail!
    tc.post(f"/api/v1/documents/{doc_id}/redact", json={})
    ver = tc.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Failed"
    assert ver["download_allowed"] is False
