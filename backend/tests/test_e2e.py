import io
from pathlib import Path
import docx
import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app


@pytest.fixture()
def client(tmp_path: Path):
    db_path = tmp_path / "test_e2e.db"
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


def test_full_end_to_end_pipeline_and_reports(client):
    test_client, storage_path = client

    # 1. Create synthetic multi-page digital PDF
    pdf = pymupdf.open()
    pdf.set_metadata({"author": "E2EOperator", "title": "E2E Privacy Test"})
    p1 = pdf.new_page()
    p1.insert_text(
        (50, 72),
        "STRICTLY CONFIDENTIAL\nEmail: approve.me@example.com\nPublic Contact: keep.public@example.com",
    )
    p2 = pdf.new_page()
    p2.insert_text((50, 72), "Page 2 Financial\nPAN: ABCPE1234F\nIFSC: SBIN0001234")
    pdf_bytes = pdf.tobytes()
    pdf.close()

    # 2. Upload & Exact Duplicate Check
    up1 = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("e2e_contract.pdf", pdf_bytes, "application/pdf")},
    )
    assert up1.status_code == 200
    doc_id = up1.json()["document"]["id"]
    orig_sha = up1.json()["document"]["sha256"]

    up_dup = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("e2e_copy.pdf", pdf_bytes, "application/pdf")},
    )
    assert up_dup.status_code == 200
    assert up_dup.json()["duplicate"] is True
    assert up_dup.json()["message"] == "Duplicate Document Detected"

    # 3. Extract
    ext = test_client.post(f"/api/v1/documents/{doc_id}/extract")
    assert ext.status_code == 200
    assert ext.json()["total_pages"] == 2

    # 4. Privacy Scan
    scan = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={})
    assert scan.status_code == 200
    dets = scan.json()["detections"]
    assert len(dets) >= 4

    # 5. Human Review (reject 'keep.public@example.com' as false-positive/keep, approve others)
    for d in dets:
        if "keep" in d["value_preview"]:
            r = test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "rejected"},
            )
        else:
            r = test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "approved"},
            )
        assert r.status_code == 200

    # 6. Mask + Translate (En -> Ta) + Summarize
    tr = test_client.post(
        f"/api/v1/documents/{doc_id}/translate",
        json={"target_language": "ta", "mask_before_processing": True},
    )
    assert tr.status_code == 200, tr.text
    assert "[REDACTED_EMAIL]" in tr.json()["full_translated_text"]
    assert "approve.me@example.com" not in tr.json()["full_translated_text"]

    sm = test_client.post(
        f"/api/v1/documents/{doc_id}/summarize",
        json={"mask_before_processing": True},
    )
    assert sm.status_code == 200
    assert "ABCPE1234F" not in sm.json()["detailed_summary"]

    # 7. Permanent Redact (download is blocked until independent verification passes)
    red = test_client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200
    out_filename = red.json()["output_filename"]

    blocked_dl = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert blocked_dl.status_code == 403

    # 8. Independent Verification
    ver = test_client.post(f"/api/v1/documents/{doc_id}/verify")
    assert ver.status_code == 200
    assert ver.json()["status"] == "Verified"
    assert ver.json()["original_sha256"] == orig_sha
    assert ver.json()["download_allowed"] is True

    # 9. Download & Independently Inspect Redacted PDF
    dl = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200
    red_pdf = pymupdf.open(stream=dl.content, filetype="pdf")
    p1_red_text = red_pdf.load_page(0).get_text("text")
    p2_red_text = red_pdf.load_page(1).get_text("text")
    assert "approve.me@example.com" not in p1_red_text
    assert "keep.public@example.com" in p1_red_text  # Rejected item preserved
    assert "ABCPE1234F" not in p2_red_text
    red_pdf.close()

    # Confirm original file untouched
    orig_pdf = pymupdf.open(str(storage_path / f"{doc_id}.pdf"))
    assert "approve.me@example.com" in orig_pdf.load_page(0).get_text("text")
    orig_pdf.close()

    # 10. Upload & Extract DOCX, Printed PNG, Scanned PDF in same workspace
    d = docx.Document()
    d.add_paragraph("DOCX E2E Paragraph")
    docx_buf = io.BytesIO()
    d.save(docx_buf)
    docx_up = test_client.post(
        "/api/v1/documents/upload",
        files={
            "file": (
                "e2e.docx",
                docx_buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    docx_id = docx_up.json()["document"]["id"]
    assert test_client.post(f"/api/v1/documents/{docx_id}/extract").status_code == 200

    img = Image.new("RGB", (480, 120), "white")
    draw = ImageDraw.Draw(img)
    draw.text((20, 40), "E2E IMAGE 2026", fill="black", font=ImageFont.load_default(size=28))
    png_buf = io.BytesIO()
    img.save(png_buf, format="PNG")
    png_up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("e2e.png", png_buf.getvalue(), "image/png")},
    )
    png_id = png_up.json()["document"]["id"]
    assert test_client.post(f"/api/v1/documents/{png_id}/extract").status_code == 200

    # 11. Reports (Workspace JSON + PDF, Individual JSON + PDF)
    ws_rep = test_client.get("/api/v1/reports/workspace")
    assert ws_rep.status_code == 200
    s = ws_rep.json()["summary"]
    assert s["total_documents"] == 3
    assert s["documents_processed"] == 3
    assert s["verified_documents"] == 1
    assert s["duplicate_detections"] == 1

    ws_pdf = test_client.get("/api/v1/reports/workspace/pdf")
    assert ws_pdf.status_code == 200
    assert ws_pdf.headers["content-type"] == "application/pdf"

    doc_rep = test_client.get(f"/api/v1/reports/documents/{doc_id}")
    assert doc_rep.status_code == 200
    assert doc_rep.json()["verification"]["status"] == "Verified"

    doc_pdf = test_client.get(f"/api/v1/reports/documents/{doc_id}/pdf")
    assert doc_pdf.status_code == 200
    assert doc_pdf.headers["content-type"] == "application/pdf"

    # 12. Missing protected file triggers Failed verification
    (storage_path / out_filename).unlink()
    ver_fail = test_client.post(f"/api/v1/documents/{doc_id}/verify")
    assert ver_fail.status_code == 200
    assert ver_fail.json()["status"] == "Failed"
    assert ver_fail.json()["download_allowed"] is False

    # 13. Audit log leakage check
    audits = test_client.get("/api/v1/audit").json()
    all_details = " ".join(a["detail"] for a in audits)
    assert "approve.me@example.com" not in all_details
    assert "ABCPE1234F" not in all_details
