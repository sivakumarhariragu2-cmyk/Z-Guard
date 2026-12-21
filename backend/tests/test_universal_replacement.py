import hashlib
import io
import zipfile
from pathlib import Path
from unittest.mock import patch

import docx
import numpy as np
from PIL import Image, ImageDraw
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app
from app.models.document import DetectionRecord, DocumentRecord
from app.services.ocr.base import OcrLine, OcrResult
from app.services.verification.verifier import verify_protected_document


@pytest.fixture()
def client(tmp_path: Path):
    db_path = tmp_path / "test_universal_rep.db"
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
        yield test_client, storage_path, TestingSessionLocal

    engine.dispose()


def _upload_extract_scan(tc: TestClient, filename: str, content: bytes, mime: str):
    up = tc.post("/api/v1/documents/upload", files={"file": (filename, content, mime)})
    assert up.status_code == 200, up.text
    doc_id = up.json()["document"]["id"]
    ext = tc.post(f"/api/v1/documents/{doc_id}/extract")
    assert ext.status_code == 200, ext.text
    scan = tc.post(f"/api/v1/documents/{doc_id}/scan", json={})
    assert scan.status_code == 200, scan.text
    return doc_id, scan.json()["detections"]


def test_pdf_universal_edited_replacement_across_categories_approved_and_rejected(client):
    tc, _, _ = client
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((50, 72), "Name: Hariharan")
    page.insert_text((50, 102), "Email: hariharan@gmail.com")
    page.insert_text((50, 132), "Phone: 9876543210")
    page.insert_text((50, 162), "PAN: ABCPD1234F")
    page.insert_text((50, 192), "Email: public.keep@example.com")
    page.insert_text((50, 222), "Email: secret.blackbox@example.com")
    pdf_bytes = pdf.tobytes()
    pdf.close()

    doc_id, dets = _upload_extract_scan(tc, "universal.pdf", pdf_bytes, "application/pdf")

    replacements = {
        "person_name": "HARI_REDACTED",
        "phone": "98XXXXXX10",
        "pan": "ABCDEXXXXF",
    }

    for d in dets:
        cat = d["category"]
        vp = d["value_preview"]
        if cat == "email" and vp.startswith("publ"):
            tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "rejected"})
        elif cat == "email" and vp.startswith("secr"):
            tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "approved"})
        elif cat == "email":
            tc.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "edited", "edited_replacement": "hariXX@gmail.com"},
            )
        elif cat in replacements:
            tc.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "edited", "edited_replacement": replacements[cat]},
            )
        else:
            tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "approved"})

    red = tc.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200, red.text

    ver = tc.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified", ver
    assert ver["download_allowed"] is True

    dl = tc.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200
    out_pdf = pymupdf.open(stream=dl.content, filetype="pdf")
    out_page = out_pdf.load_page(0)
    out_text = out_page.get_text("text")

    # Original values must be unrecoverable
    assert "hariharan@gmail.com" not in out_text
    assert "9876543210" not in out_text
    assert "ABCPD1234F" not in out_text
    assert "secret.blackbox@example.com" not in out_text
    assert "Hariharan" not in out_text

    # Edited replacements must be visibly present in text layer
    assert "hariXX@gmail.com" in out_text
    assert "HARI_REDACTED" in out_text
    assert "98XXXXXX10" in out_text
    assert "ABCDEXXXXF" in out_text

    # Rejected detection must remain untouched
    assert "public.keep@example.com" in out_text

    # Edited email region must NOT be covered by a black box (mean brightness should be light)
    rep_rects = out_page.search_for("hariXX@gmail.com")
    assert rep_rects, "Expected hariXX@gmail.com to be searchable in protected PDF"
    pix = out_page.get_pixmap(clip=rep_rects[0], dpi=150)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    assert float(arr.mean()) > 160.0

    # Approved-without-edit region must still be blacked out
    black_clip = pymupdf.Rect(50, 210, 260, 230)
    bpix = out_page.get_pixmap(clip=black_clip, dpi=150)
    barr = np.frombuffer(bpix.samples, dtype=np.uint8).reshape(bpix.height, bpix.width, bpix.n)
    assert float(barr.min()) < 30.0
    out_pdf.close()

    # Secure Sharing must accept this verified replacement artifact
    share = tc.post(
        "/api/v1/shares",
        json={"document_id": doc_id, "expires_in_minutes": 60, "max_accesses": 3},
    )
    assert share.status_code in {200, 201}, share.text
    share_data = share.json()
    token = share_data.get("access_token")
    assert token
    pub = tc.post(f"/api/v1/shares/access/{token}", json={})
    assert pub.status_code == 200


def test_pdf_tamil_and_manual_bbox_replacement(client):
    tc, _, _ = client
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((60, 80), "Email: tamil.user@example.com")
    page.insert_text((60, 130), "Note: manual_secret_code")
    pdf_bytes = pdf.tobytes()
    pdf.close()

    doc_id, dets = _upload_extract_scan(tc, "tamil_manual.pdf", pdf_bytes, "application/pdf")
    email_det = next(d for d in dets if d["category"] == "email")

    # Edit email to Tamil + English replacement
    tc.patch(
        f"/api/v1/documents/{doc_id}/detections/{email_det['id']}",
        json={"status": "edited", "edited_replacement": "மறைக்கப்பட்ட_மின்னஞ்சல்"},
    )
    # Also set a manual bbox on an approved/edited detection
    tc.patch(
        f"/api/v1/documents/{doc_id}/detections/{email_det['id']}",
        json={
            "status": "edited",
            "edited_replacement": "மறைக்கப்பட்ட_மின்னஞ்சல்",
            "manual_bbox": {"x0": 0.08, "y0": 0.07, "x1": 0.55, "y1": 0.12},
        },
    )

    red = tc.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200, red.text
    ver = tc.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified", ver

    dl = tc.get(f"/api/v1/documents/{doc_id}/redacted/download")
    out_pdf = pymupdf.open(stream=dl.content, filetype="pdf")
    out_text = out_pdf.load_page(0).get_text("text")
    out_pdf.close()
    assert "tamil.user@example.com" not in out_text
    assert "மறைக்கப்பட்ட_மின்னஞ்சல்" in out_text


def test_docx_universal_replacement_and_xml_unrecoverability(client):
    tc, _, _ = client
    d = docx.Document()
    p = d.add_paragraph()
    r1 = p.add_run("Primary Contact: ")
    r1.bold = True
    p.add_run("hariharan@gmail.com | Phone: 9876543210")
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "PAN"
    table.cell(0, 1).text = "ABCPD1234F"
    buf = io.BytesIO()
    d.save(buf)

    doc_id, dets = _upload_extract_scan(
        tc,
        "universal.docx",
        buf.getvalue(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

    for det in dets:
        if det["category"] == "email":
            tc.patch(
                f"/api/v1/documents/{doc_id}/detections/{det['id']}",
                json={"status": "edited", "edited_replacement": "hariXX@gmail.com"},
            )
        elif det["category"] == "pan":
            tc.patch(
                f"/api/v1/documents/{doc_id}/detections/{det['id']}",
                json={"status": "edited", "edited_replacement": "ABCDEXXXXF"},
            )
        elif det["category"] == "phone":
            tc.patch(
                f"/api/v1/documents/{doc_id}/detections/{det['id']}",
                json={"status": "rejected"},
            )
        else:
            tc.patch(f"/api/v1/documents/{doc_id}/detections/{det['id']}", json={"status": "approved"})

    red = tc.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200, red.text
    ver = tc.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified", ver

    dl = tc.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200

    # Verify raw XML inside DOCX has zero trace of original email/PAN and preserves replacements
    with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
        xml_bytes = zf.read("word/document.xml").decode("utf-8", errors="replace")
    assert "hariharan@gmail.com" not in xml_bytes
    assert "ABCPD1234F" not in xml_bytes
    assert "hariXX@gmail.com" in xml_bytes
    assert "ABCDEXXXXF" in xml_bytes
    assert "9876543210" in xml_bytes


@pytest.mark.parametrize("ext,mime", [("png", "image/png"), ("jpg", "image/jpeg"), ("jpeg", "image/jpeg")])
def test_image_formats_universal_edited_replacement(client, ext, mime):
    tc, _, _ = client
    img = Image.new("RGB", (900, 300), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((40, 60), "Email: hariharan@gmail.com", fill=(20, 20, 20))
    draw.text((40, 140), "PAN: ABCPD1234F", fill=(20, 20, 20))
    buf = io.BytesIO()
    img.save(buf, format="JPEG" if ext in {"jpg", "jpeg"} else "PNG")

    fake_lines = [
        OcrLine(text="Email: hariharan@gmail.com", confidence=0.98, bbox=[[40, 55], [460, 55], [460, 90], [40, 90]]),
        OcrLine(text="PAN: ABCPD1234F", confidence=0.98, bbox=[[40, 135], [320, 135], [320, 170], [40, 170]]),
    ]
    fake_ocr = OcrResult(
        text="Email: hariharan@gmail.com\nPAN: ABCPD1234F",
        average_confidence=0.98,
        engine="mock-ocr",
        lines=fake_lines,
        needs_review=False,
    )

    with patch("app.services.ocr.router.OcrRouter.run_ocr", return_value=fake_ocr):
        doc_id, dets = _upload_extract_scan(tc, f"sample.{ext}", buf.getvalue(), mime)

        for det in dets:
            if det["category"] == "email":
                tc.patch(
                    f"/api/v1/documents/{doc_id}/detections/{det['id']}",
                    json={"status": "edited", "edited_replacement": "hariXX@gmail.com"},
                )
            else:
                tc.patch(f"/api/v1/documents/{doc_id}/detections/{det['id']}", json={"status": "approved"})

        red = tc.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
        assert red.status_code == 200, red.text

    # On verification, mock OCR reading the replacement text and NOT the original text
    post_ocr = OcrResult(
        text="Email: hariXX@gmail.com\nPAN: [REDACTED]",
        average_confidence=0.97,
        engine="mock-ocr",
        lines=[],
        needs_review=False,
    )
    with patch("app.services.verification.verifier.OcrRouter.run_ocr", return_value=post_ocr):
        ver = tc.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified", ver

    dl = tc.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200
    out_img = Image.open(io.BytesIO(dl.content))
    out_arr = np.array(out_img)
    # Email region (edited) must NOT be a solid black box (background is light)
    email_crop = out_arr[55:95, 130:460]
    assert float(email_crop.mean()) > 170.0
    # PAN region (approved without edit) must be blacked out
    pan_crop = out_arr[140:168, 120:315]
    assert float(pan_crop.mean()) < 25.0


def test_verification_fails_when_edited_replacement_missing_or_original_leaks(tmp_path: Path):
    orig = tmp_path / "orig.pdf"
    prot = tmp_path / "prot.pdf"

    pdf1 = pymupdf.open()
    pdf1.new_page().insert_text((50, 72), "Email: hariharan@gmail.com")
    pdf1.save(str(orig))
    pdf1.close()

    # Protected PDF mistakenly kept original text OR omitted the edited replacement
    pdf2 = pymupdf.open()
    pdf2.new_page().insert_text((50, 72), "Email: [BLANK]")
    pdf2.save(str(prot))
    pdf2.close()

    orig_sha = hashlib.sha256(orig.read_bytes()).hexdigest()
    det = DetectionRecord(
        id="det-1",
        document_id="doc-fail-rep",
        category="email",
        label="Email Address",
        page_number=1,
        start_offset=7,
        end_offset=26,
        raw_value="hariharan@gmail.com",
        value_masked="hari***@gmail.com",
        confidence=0.99,
        risk_level="medium",
        detection_method="regex",
        location="Page 1",
        status="edited",
        edited_replacement="hariXX@gmail.com",
    )

    res = verify_protected_document(
        extension="pdf",
        original_path=orig,
        expected_original_sha256=orig_sha,
        protected_path=prot,
        detections=[det],
        expected_pages_redacted=[1],
        expected_regions_count=1,
        extraction_pages=[{"page_number": 1, "text": "Email: hariharan@gmail.com"}],
    )
    assert res.overall_status == "Failed"
    assert any("missing" in r.lower() or "replacement" in r.lower() for r in res.failure_reasons)


def test_ifsc_code_pdf_edited_replacement_verification_and_missing_failure(client, tmp_path: Path):
    tc, _, _ = client
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((50, 72), "Primary IFSC: SBIN0001234")
    page.insert_text((50, 108), "Secondary IFSC: HDFC0009876")
    pdf_bytes = pdf.tobytes()
    pdf.close()

    doc_id, dets = _upload_extract_scan(tc, "ifsc_sample.pdf", pdf_bytes, "application/pdf")
    ifsc_dets = [d for d in dets if d["category"] == "ifsc"]
    assert len(ifsc_dets) == 2

    for d in ifsc_dets:
        rep = "SBINXXXX234" if d["value_preview"].startswith("SBIN") else "IFSC_MASKED"
        r = tc.patch(
            f"/api/v1/documents/{doc_id}/detections/{d['id']}",
            json={"status": "edited", "edited_replacement": rep},
        )
        assert r.status_code == 200, r.text

    # Regenerate protected PDF and verify independently
    red = tc.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200, red.text

    ver = tc.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified", ver
    assert ver["download_allowed"] is True
    rep_chk = next((c for c in ver["checks"] if c["id"] == "chk-replacement"), None)
    assert rep_chk is not None and rep_chk["status"] == "passed"

    dl = tc.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200
    out_pdf = pymupdf.open(stream=dl.content, filetype="pdf")
    out_text = out_pdf.load_page(0).get_text("text")
    out_pdf.close()

    assert "SBIN0001234" not in out_text
    assert "HDFC0009876" not in out_text
    assert "SBINXXXX234" in out_text
    assert "IFSC_MASKED" in out_text

    # Verify font segmentation keeps ASCII IFSC replacements extractable even if Unicode font lacks ASCII
    from app.services.protection.redactor import _segment_text_by_font

    class _TamilOnlyMockFont:
        def has_glyph(self, cp: int) -> bool:
            return 0x0B80 <= cp <= 0x0BFF

        def text_length(self, s: str, fontsize: float = 10.0) -> float:
            return float(len(s)) * fontsize * 0.6

    helv = pymupdf.Font("helv")
    segs = _segment_text_by_font("SBINXXXX234", _TamilOnlyMockFont(), "zguard_uni", helv, "helv")
    assert segs == [("SBINXXXX234", helv, "helv")]

    # Negative check: verifier must fail if expected IFSC replacement is absent from protected PDF text layer
    orig = tmp_path / "ifsc_orig.pdf"
    prot = tmp_path / "ifsc_missing_rep.pdf"
    p1 = pymupdf.open()
    p1.new_page().insert_text((50, 72), "IFSC: SBIN0001234")
    p1.save(str(orig))
    p1.close()

    p2 = pymupdf.open()
    p2.new_page().insert_text((50, 72), "IFSC: [OTHER]")
    p2.save(str(prot))
    p2.close()

    det = DetectionRecord(
        id="det-ifsc-fail",
        document_id="doc-ifsc-fail",
        category="ifsc",
        label="IFSC Code",
        page_number=1,
        start_offset=6,
        end_offset=17,
        raw_value="SBIN0001234",
        value_masked="SBIN***1234",
        confidence=0.94,
        risk_level="medium",
        detection_method="regex+format",
        location="Page 1",
        status="edited",
        edited_replacement="SBINXXXX234",
    )
    fail_res = verify_protected_document(
        extension="pdf",
        original_path=orig,
        expected_original_sha256=hashlib.sha256(orig.read_bytes()).hexdigest(),
        protected_path=prot,
        detections=[det],
        expected_pages_redacted=[1],
        expected_regions_count=1,
        extraction_pages=[{"page_number": 1, "text": "IFSC: SBIN0001234"}],
    )
    assert fail_res.overall_status == "Failed"
    assert any("IFSC Code" in r and "missing" in r.lower() for r in fail_res.failure_reasons)
