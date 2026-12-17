import io
from pathlib import Path
import re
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
    db_path = tmp_path / "test_hw_ocr.db"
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


def _upload_and_extract(client: TestClient, filename: str, content: bytes, mime: str) -> tuple[str, dict]:
    up = client.post("/api/v1/documents/upload", files={"file": (filename, content, mime)})
    assert up.status_code == 200
    doc_id = up.json()["document"]["id"]
    ext = client.post(f"/api/v1/documents/{doc_id}/extract")
    assert ext.status_code == 200
    return doc_id, ext.json()


def test_english_cursive_handwriting_jpg_and_png(client: TestClient):
    font = ImageFont.truetype("C:/Windows/Fonts/segoesc.ttf", 34)
    img = Image.new("RGB", (640, 130), "white")
    ImageDraw.Draw(img).text((20, 40), "Account Holder John", fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")

    _, ext = _upload_and_extract(client, "cursive_en.jpg", buf.getvalue(), "image/jpeg")
    assert ext["method"] == "ocr"
    assert "Latin" in ext["scripts_detected"]
    assert "account" in ext["full_text"].lower()
    assert "john" in ext["full_text"].lower()
    assert ext["needs_review"] is True  # Handwriting flagged for human review


def test_tamil_recognition_preserves_unicode_and_scripts(client: TestClient):
    tfont = ImageFont.truetype("C:/Windows/Fonts/Nirmala.ttc", 36)
    img = Image.new("RGB", (680, 140), "white")
    ImageDraw.Draw(img).text((20, 40), "தமிழ் ஆவணம் 2026", fill="black", font=tfont)
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    _, ext = _upload_and_extract(client, "tamil_only.png", buf.getvalue(), "image/png")
    assert "Tamil" in ext["scripts_detected"]
    assert re.search(r"[\u0B80-\u0BFF]", ext["full_text"])
    assert "தமிழ்" in ext["full_text"]


def test_mixed_english_and_tamil_scanned_pdf_and_redaction(client: TestClient):
    efont = ImageFont.truetype("C:/Windows/Fonts/Inkfree.ttf", 34)
    pfont = ImageFont.load_default(size=28)
    tfont = ImageFont.truetype("C:/Windows/Fonts/Nirmala.ttc", 34)

    img = Image.new("RGB", (760, 260), "white")
    draw = ImageDraw.Draw(img)
    draw.text((20, 20), "Email: mix.hw@example.com", fill="black", font=pfont)
    draw.text((20, 95), "Account Holder John", fill="black", font=efont)
    draw.text((20, 175), "தமிழ் ஆவணம் 2026", fill="black", font=tfont)

    ibuf = io.BytesIO()
    img.save(ibuf, format="PNG")

    pdf = pymupdf.open()
    page = pdf.new_page(width=760, height=260)
    page.insert_image(page.rect, stream=ibuf.getvalue())
    pdf_bytes = pdf.tobytes()
    pdf.close()

    doc_id, ext = _upload_and_extract(client, "mixed_hw_scan.pdf", pdf_bytes, "application/pdf")
    assert "Latin" in ext["scripts_detected"]
    assert "Tamil" in ext["scripts_detected"]
    assert "தமிழ்" in ext["full_text"]
    assert "john" in ext["full_text"].lower()

    # Scan -> Approve detected email -> Redact -> Independently Verify
    dets = client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    assert any(d["category"] == "email" for d in dets)
    for d in dets:
        client.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "approved"})

    red = client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200

    ver = client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified"
    assert ver["download_allowed"] is True
