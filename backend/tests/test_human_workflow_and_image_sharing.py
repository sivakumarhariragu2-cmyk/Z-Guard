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
from app.models.document import DetectionRecord
from app.services.ocr.sarvam_provider import SarvamDocumentAiProvider
from app.services.sharing_service import reset_share_rate_limits
from app.services.verification.verifier import clear_verification_extraction_cache


@pytest.fixture()
def workflow_client(tmp_path: Path):
    reset_share_rate_limits()
    clear_verification_extraction_cache()

    db_path = tmp_path / "workflow.db"
    storage_path = tmp_path / "storage"
    test_settings = Settings(
        database_url=f"sqlite:///{db_path}",
        storage_dir=str(storage_path),
        sarvam_api_key="synthetic_test_sarvam_key",
    )

    engine = create_engine(
        test_settings.database_url,
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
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

    with TestClient(app) as client:
        yield client, TestingSessionLocal, storage_path, test_settings

    engine.dispose()
    reset_share_rate_limits()
    clear_verification_extraction_cache()


def _make_image_bytes(
    fmt: str,
    width: int,
    height: int,
    lines: list[tuple[int, int, str]],
) -> bytes:
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=24)
    for x, y, txt in lines:
        draw.text((x, y), txt, fill=(0, 0, 0), font=font)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def test_accepting_detection_requires_redaction_and_never_reasks_approval(workflow_client):
    client, SessionLocal, _, _ = workflow_client

    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text(
        (50, 72),
        "Name: Arjun Kumar\nEmail: arjun.workflow@example.com\nPublic Note: Approved keep",
    )
    pdf_bytes = pdf.tobytes()
    pdf.close()

    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("review_flow.pdf", pdf_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    assert client.post(f"/api/v1/documents/{doc_id}/extract").status_code == 200
    scan = client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()
    dets = scan["detections"]
    email_det = next(d for d in dets if d["category"] == "email")
    name_det = next(d for d in dets if d["category"] == "person_name")

    # Approve email, reject person_name
    assert (
        client.patch(
            f"/api/v1/documents/{doc_id}/detections/{email_det['id']}",
            json={"status": "approved"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/documents/{doc_id}/detections/{name_det['id']}",
            json={"status": "rejected", "rejection_reason": "Public speaker"},
        ).status_code
        == 200
    )

    # Approving alone MUST NOT mark verified before redaction & independent verification
    assert client.get(f"/api/v1/documents/{doc_id}/verification").status_code == 404

    # Redact and verify
    red = client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200
    ver = client.post(f"/api/v1/documents/{doc_id}/verify", json={}).json()
    assert ver["status"] == "Verified"
    assert ver["download_allowed"] is True

    # Ensure rejected detection remained preserved in output and approved detection removed
    dl = client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200
    out_pdf = pymupdf.open(stream=dl.content, filetype="pdf")
    out_txt = out_pdf.load_page(0).get_text("text")
    out_pdf.close()
    assert "arjun.workflow@example.com" not in out_txt
    assert "Arjun Kumar" in out_txt

    # Simulate partial/unredacted PDF still containing approved email -> verification fails,
    # points to the ALREADY-APPROVED detection ID instead of creating a duplicate pending approval!
    red2 = client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red2.status_code == 200
    with SessionLocal() as db:
        from app.models.document import RedactionRecord

        rr = db.query(RedactionRecord).filter(RedactionRecord.document_id == doc_id).first()
        assert rr is not None
        Path(rr.output_path).write_bytes(pdf_bytes)

    ver_fail = client.post(f"/api/v1/documents/{doc_id}/verify", json={}).json()
    assert ver_fail["status"] == "Failed"
    assert ver_fail["download_allowed"] is False
    email_issues = [i for i in ver_fail["residual_issues"] if i["category"] == "email"]
    assert len(email_issues) >= 1
    assert email_issues[0]["detection_id"] == email_det["id"]

    with SessionLocal() as db:
        all_dets = db.query(DetectionRecord).filter(DetectionRecord.document_id == doc_id).all()
        assert len([d for d in all_dets if d.status == "pending"]) == 0


def test_missing_bbox_manual_selection_and_tamil_unicode_names(workflow_client, monkeypatch):
    client, _, _, _ = workflow_client
    img_bytes = _make_image_bytes(
        "PNG",
        780,
        280,
        [
            (40, 40, "Name: Kathirvel"),
            (40, 120, "PAN: ABCPK1234F"),
            (40, 200, "Public Ref: Safe Footer"),
        ],
    )
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("manual_box.png", img_bytes, "image/png")},
    )
    doc_id = up.json()["document"]["id"]

    # Cloud OCR omits bbox for the Name line while providing bbox for PAN; also verify preview endpoint
    def _mock_client(self, settings):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={})

        return httpx.Client(base_url=settings.sarvam_base_url, transport=httpx.MockTransport(handler))

    call_phase = {"n": 0}

    def _mock_parse(self, *, file_bytes, filename, mime_type, page_dimensions, language="en-IN", content_type="mixed"):
        from app.services.ocr.base import OcrLine
        from app.services.ocr.sarvam_provider import SarvamDocumentExtraction, SarvamPageExtraction

        call_phase["n"] += 1
        if call_phase["n"] == 1:
            return SarvamDocumentExtraction(
                job_id="job-1",
                status="Completed",
                content_type=content_type,
                pages=[
                    SarvamPageExtraction(
                        page_number=1,
                        text="Name: Kathirvel\nபெயர்: கதிர்\nPAN: ABCPK1234F\nPublic Ref: Safe Footer",
                        lines=[
                            OcrLine(text="Name: Kathirvel", confidence=0.92, bbox=None),
                            OcrLine(text="பெயர்: கதிர்", confidence=0.92, bbox=[[40, 10], [220, 10], [220, 35], [40, 35]]),
                            OcrLine(text="PAN: ABCPK1234F", confidence=0.95, bbox=[[40, 115], [340, 115], [340, 155], [40, 155]]),
                        ],
                        average_confidence=0.93,
                        needs_review=False,
                        has_missing_bbox=True,
                    )
                ],
            )
        return SarvamDocumentExtraction(
            job_id="job-2",
            status="Completed",
            content_type=content_type,
            pages=[
                SarvamPageExtraction(
                    page_number=1,
                    text="Public Ref: Safe Footer",
                    lines=[OcrLine(text="Public Ref: Safe Footer", confidence=0.96, bbox=[[40, 200], [340, 200], [340, 235], [40, 235]])],
                    average_confidence=0.96,
                    needs_review=False,
                )
            ],
        )

    monkeypatch.setattr(SarvamDocumentAiProvider, "_build_client", _mock_client)
    monkeypatch.setattr(SarvamDocumentAiProvider, "parse_document", _mock_parse)

    ext = client.post(
        f"/api/v1/documents/{doc_id}/extract",
        json={"use_cloud_ocr": True, "cloud_consent": True, "content_type": "mixed"},
    )
    assert ext.status_code == 200

    # Workspace page preview endpoint returns PNG for manual region UI
    prev = client.get(f"/api/v1/documents/{doc_id}/pages/1/preview")
    assert prev.status_code == 200
    assert prev.headers["content-type"] == "image/png"

    scan = client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()
    dets = scan["detections"]
    assert len(dets) >= 3  # English name, Tamil name, PAN

    # Check visual bbox tracking & reject Tamil name check while approving English name & PAN
    en_name = next(d for d in dets if d["category"] == "person_name" and "Kathirvel" in d["location"] or d["category"] == "person_name")
    ta_name = next(
        (d for d in dets if d["category"] == "person_name" and d["id"] != en_name["id"]),
        None,
    )
    pan_det = next(d for d in dets if d["category"] == "pan")

    # Identify which person_name lacked visual bbox (Kathirvel)
    missing_det = next(d for d in dets if d["category"] == "person_name" and not d["has_visual_bbox"])
    assert missing_det["has_visual_bbox"] is False
    if ta_name and ta_name["id"] != missing_det["id"]:
        assert client.patch(
            f"/api/v1/documents/{doc_id}/detections/{ta_name['id']}",
            json={"status": "approved"},
        ).status_code == 200
    assert client.patch(
        f"/api/v1/documents/{doc_id}/detections/{missing_det['id']}",
        json={"status": "approved"},
    ).status_code == 200
    assert client.patch(
        f"/api/v1/documents/{doc_id}/detections/{pan_det['id']}",
        json={"status": "approved"},
    ).status_code == 200

    # Provide manual normalized bounding box [x0, y0, x1, y1] covering Name: Kathirvel (y=35..75 on 280px high image)
    patch_manual = client.patch(
        f"/api/v1/documents/{doc_id}/detections/{missing_det['id']}",
        json={"status": "approved", "manual_bbox": [0.04, 0.12, 0.45, 0.28]},
    )
    assert patch_manual.status_code == 200
    assert patch_manual.json()["has_visual_bbox"] is True
    assert patch_manual.json()["manual_bbox"] == [0.04, 0.12, 0.45, 0.28]

    red = client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200, red.text
    ver = client.post(f"/api/v1/documents/{doc_id}/verify", json={})
    assert ver.status_code == 200
    assert ver.json()["status"] == "Verified", ver.json()


def test_cached_verification_invalidates_after_artifact_change(workflow_client):
    client, SessionLocal, _, _ = workflow_client

    pdf = pymupdf.open()
    p = pdf.new_page()
    p.insert_text((50, 72), "Public Header\nPAN: ABCPK1234F\nPublic Footer")
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("cache_test.pdf", pdf.tobytes(), "application/pdf")},
    )
    pdf.close()
    doc_id = up.json()["document"]["id"]
    client.post(f"/api/v1/documents/{doc_id}/extract")
    scan = client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()
    for d in scan["detections"]:
        client.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "approved"})
    client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})

    ver1 = client.post(f"/api/v1/documents/{doc_id}/verify", json={}).json()
    assert ver1["status"] == "Verified"

    # Re-running verify on unchanged artifact hits SHA-256 cache cleanly
    ver2 = client.post(f"/api/v1/documents/{doc_id}/verify", json={}).json()
    assert ver2["status"] == "Verified"
    assert any("Reused" in s["detail"] for s in ver2["stage_timings"])

    # Tamper protected artifact with leaked PAN -> new SHA-256 MUST invalidate cache & fail verification
    tampered = pymupdf.open()
    tp = tampered.new_page()
    tp.insert_text((50, 72), "Leaked PAN: ABCPK1234F")
    tampered_bytes = tampered.tobytes()
    tampered.close()

    with SessionLocal() as db:
        from app.models.document import RedactionRecord

        rr = db.query(RedactionRecord).filter(RedactionRecord.document_id == doc_id).first()
        assert rr is not None
        Path(rr.output_path).write_bytes(tampered_bytes)

    # Reading verification must immediately detect hash drift and block download
    get_ver = client.get(f"/api/v1/documents/{doc_id}/verification").json()
    assert get_ver["status"] == "Failed"
    assert get_ver["download_allowed"] is False

    # Re-running verification scans fresh artifact (does NOT reuse old Verified cache) and fails
    ver3 = client.post(f"/api/v1/documents/{doc_id}/verify", json={}).json()
    assert ver3["status"] == "Failed"
    assert ver3["download_allowed"] is False


@pytest.mark.parametrize("ext,fmt", [("png", "PNG"), ("jpg", "JPEG"), ("jpeg", "JPEG")])
def test_password_protected_image_sharing_and_rate_limiting(workflow_client, ext: str, fmt: str):
    client, _, storage_path, _ = workflow_client
    img_bytes = _make_image_bytes(
        fmt,
        760,
        240,
        [
            (40, 40, "Public Badge Header"),
            (40, 120, "PAN: ABCPK1234F"),
        ],
    )
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": (f"secret_card.{ext}", img_bytes, f"image/{'jpeg' if fmt == 'JPEG' else 'png'}")},
    )
    assert up.status_code == 200
    doc_id = up.json()["document"]["id"]

    # Must reject sharing before redaction and before verification
    assert (
        client.post(
            "/api/v1/shares",
            json={"document_id": doc_id, "password_protected": True, "password": "ImagePass!99"},
        ).status_code
        == 403
    )

    assert client.post(f"/api/v1/documents/{doc_id}/extract").status_code == 200
    scan = client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()
    pan_det = next(d for d in scan["detections"] if d["category"] == "pan")
    client.patch(f"/api/v1/documents/{doc_id}/detections/{pan_det['id']}", json={"status": "approved"})
    assert client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True}).status_code == 200

    # Still blocked until verification passes
    assert (
        client.post(
            "/api/v1/shares",
            json={"document_id": doc_id, "password_protected": True, "password": "ImagePass!99"},
        ).status_code
        == 403
    )

    ver = client.post(f"/api/v1/documents/{doc_id}/verify", json={}).json()
    assert ver["status"] == "Verified", ver

    # Create password-protected share for verified redacted image
    created = client.post(
        "/api/v1/shares",
        json={
            "document_id": doc_id,
            "variant": "original",
            "expires_in_minutes": 60,
            "max_accesses": 3,
            "password_protected": True,
            "password": "ImagePass!99",
        },
    )
    assert created.status_code == 201
    token = created.json()["access_token"]
    assert created.json()["share"]["artifact_format"] == ext

    # Direct storage URL access is impossible (no static mount)
    assert client.get(f"/storage/redacted_{doc_id}.{ext}").status_code == 404
    for p in storage_path.iterdir():
        assert client.get(f"/storage/{p.name}").status_code == 404

    # Public metadata check does NOT leak raw image or original document_id
    info = client.get(f"/api/v1/shares/access/{token}")
    assert info.status_code == 200
    assert info.json()["password_protected"] is True
    assert "document_id" not in info.json()

    # Wrong password attempts -> 401 until threshold, then 429 rate-limit with Retry-After!
    for _ in range(5):
        bad = client.post(f"/api/v1/shares/access/{token}", json={"password": "wrong"})
        assert bad.status_code == 401

    limited = client.post(f"/api/v1/shares/access/{token}", json={"password": "ImagePass!99"})
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers

    # Reset rate limit window and verify correct password delivers ONLY the protected redacted image bytes
    reset_share_rate_limits()
    ok = client.post(f"/api/v1/shares/access/{token}", json={"password": "ImagePass!99"})
    assert ok.status_code == 200
    assert ok.content != img_bytes
    unlocked_img = Image.open(io.BytesIO(ok.content))
    assert unlocked_img.size == (760, 240)
