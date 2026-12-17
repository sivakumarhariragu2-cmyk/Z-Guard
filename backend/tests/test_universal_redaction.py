import io
from pathlib import Path
import zipfile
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
    db_path = tmp_path / "test_universal.db"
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


def test_pdf_embedded_file_removal_and_scanned_pdf_redaction(client):
    test_client, _ = client

    # 1. Digital PDF with an embedded file attachment
    pdf = pymupdf.open()
    pdf.new_page().insert_text((50, 72), "Email: attach.secret@example.com\nPublic: ok.keep@example.com")
    pdf.embfile_add("secret_attachment.txt", b"Secret attachment payload")
    pdf_bytes = pdf.tobytes()
    pdf.close()

    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("with_embed.pdf", pdf_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    for d in dets:
        status_val = "rejected" if d["value_preview"].startswith("ok.k") else "approved"
        test_client.patch(
            f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": status_val}
        )

    assert test_client.post(f"/api/v1/documents/{doc_id}/redact", json={}).status_code == 200
    ver = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified"

    dl = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200
    out_pdf = pymupdf.open(stream=dl.content, filetype="pdf")
    assert out_pdf.embfile_count() == 0
    txt = out_pdf.load_page(0).get_text("text")
    assert "attach.secret@example.com" not in txt
    assert "ok.keep@example.com" in txt
    out_pdf.close()

    # 2. Scanned PDF (image-only) redaction via OCR coordinates
    img = Image.new("RGB", (560, 140), "white")
    draw = ImageDraw.Draw(img)
    draw.text((20, 48), "Email: scan@example.com", fill="black", font=ImageFont.load_default(size=28))
    ibuf = io.BytesIO()
    img.save(ibuf, format="PNG")
    spdf = pymupdf.open()
    sp = spdf.new_page(width=560, height=140)
    sp.insert_image(sp.rect, stream=ibuf.getvalue())
    spdf_bytes = spdf.tobytes()
    spdf.close()

    sup = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("scanned_pii.pdf", spdf_bytes, "application/pdf")},
    )
    sdoc_id = sup.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{sdoc_id}/extract")
    sdets = test_client.post(f"/api/v1/documents/{sdoc_id}/scan", json={}).json()["detections"]
    assert len(sdets) >= 1
    for d in sdets:
        test_client.patch(
            f"/api/v1/documents/{sdoc_id}/detections/{d['id']}", json={"status": "approved"}
        )

    assert test_client.post(f"/api/v1/documents/{sdoc_id}/redact", json={}).status_code == 200
    sver = test_client.post(f"/api/v1/documents/{sdoc_id}/verify").json()
    assert sver["status"] == "Verified"


def test_docx_universal_redaction_split_runs_tables_headers_footers_and_xml(client):
    test_client, storage_path = client

    d = docx.Document()
    d.core_properties.author = "DocxAdmin"
    # Header & footer
    d.sections[0].header.paragraphs[0].text = "Header PAN: ABCPE1234F"
    d.sections[0].footer.paragraphs[0].text = "Footer Keep: keep.footer@example.com"

    # Split across multiple Word runs
    p = d.add_paragraph()
    p.add_run("Employee Email: ")
    p.add_run("split.")
    p.add_run("user@example.com")

    # Table
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text = "IFSC"
    t.cell(0, 1).text = "SBIN0001234"

    buf = io.BytesIO()
    d.save(buf)

    up = test_client.post(
        "/api/v1/documents/upload",
        files={
            "file": (
                "record.docx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    doc_id = up.json()["document"]["id"]
    ext = test_client.post(f"/api/v1/documents/{doc_id}/extract").json()
    assert "split.user@example.com" in ext["full_text"]

    # Scan detects body + table; approve all
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    assert len(dets) >= 2
    for det in dets:
        test_client.patch(
            f"/api/v1/documents/{doc_id}/detections/{det['id']}", json={"status": "approved"}
        )

    red = test_client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200
    out_name = red.json()["output_filename"]
    assert out_name.endswith(".docx")

    ver = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified"

    # Independently inspect DOCX XML package
    out_path = storage_path / out_name
    with zipfile.ZipFile(out_path, "r") as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        assert "split.user@example.com" not in doc_xml
        assert "SBIN0001234" not in doc_xml

    dl = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200


@pytest.mark.parametrize("ext,pil_fmt,mime", [("png", "PNG", "image/png"), ("jpg", "JPEG", "image/jpeg")])
def test_image_universal_pixel_redaction_and_verification(client, ext, pil_fmt, mime):
    test_client, _ = client

    img = Image.new("RGB", (560, 140), "white")
    draw = ImageDraw.Draw(img)
    draw.text(
        (20, 48),
        "Email: img@example.com",
        fill="black",
        font=ImageFont.load_default(size=28),
    )
    buf = io.BytesIO()
    img.save(buf, format=pil_fmt)

    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": (f"card.{ext}", buf.getvalue(), mime)},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    assert len(dets) >= 1
    for d in dets:
        test_client.patch(
            f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "approved"}
        )

    red = test_client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200
    assert red.json()["output_filename"].endswith(f".{ext}")

    ver = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified"

    dl = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200
