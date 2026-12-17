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
    db_path = tmp_path / "test_extract.db"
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


def _upload(client: TestClient, filename: str, content: bytes, mime: str) -> str:
    res = client.post("/api/v1/documents/upload", files={"file": (filename, content, mime)})
    assert res.status_code == 200, res.text
    return res.json()["document"]["id"]


def test_multipage_digital_pdf_extraction(client: TestClient):
    pdf = pymupdf.open()
    p1 = pdf.new_page()
    p1.insert_text((72, 72), "Page One: Enterprise Confidentiality Agreement 2026")
    p2 = pdf.new_page()
    p2.insert_text((72, 72), "Page Two: Financial Disclosures and Governance Terms")
    pdf_bytes = pdf.tobytes()
    pdf.close()

    doc_id = _upload(client, "contract.pdf", pdf_bytes, "application/pdf")
    res = client.post(f"/api/v1/documents/{doc_id}/extract")
    assert res.status_code == 200
    data = res.json()
    assert data["method"] == "digital"
    assert data["total_pages"] == 2
    assert data["needs_review"] is False
    assert "Enterprise Confidentiality Agreement" in data["pages"][0]["text"]
    assert data["pages"][0]["page_number"] == 1
    assert data["pages"][1]["page_number"] == 2
    assert "Latin" in data["scripts_detected"]

    # Verify GET extraction endpoint works too
    get_res = client.get(f"/api/v1/documents/{doc_id}/extraction")
    assert get_res.status_code == 200
    assert get_res.json()["total_pages"] == 2


def test_docx_paragraphs_and_tables_extraction(client: TestClient):
    d = docx.Document()
    d.add_paragraph("Employee Onboarding Record")
    table = d.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Field"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "Department"
    table.cell(1, 1).text = "Security"

    buf = io.BytesIO()
    d.save(buf)

    doc_id = _upload(
        client,
        "onboarding.docx",
        buf.getvalue(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    res = client.post(f"/api/v1/documents/{doc_id}/extract")
    assert res.status_code == 200
    data = res.json()
    assert data["method"] == "digital"
    assert "Employee Onboarding Record" in data["full_text"]
    assert "Department | Security" in data["full_text"]


def test_image_ocr_and_blank_image_review_flag(client: TestClient):
    img = Image.new("RGB", (460, 120), "white")
    draw = ImageDraw.Draw(img)
    draw.text((24, 42), "Z-GUARD DOCUMENT 2026", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    doc_id = _upload(client, "printed.png", buf.getvalue(), "image/png")
    res = client.post(f"/api/v1/documents/{doc_id}/extract")
    assert res.status_code == 200
    data = res.json()
    assert data["method"] == "ocr"
    assert data["pages"][0]["engine"] == "rapidocr"
    assert "Z-GUARD" in data["full_text"].upper()
    assert len(data["pages"][0]["preprocessing_steps"]) >= 3

    # Blank image should flag needs_review = True with warning
    blank = Image.new("RGB", (200, 100), "white")
    blank_buf = io.BytesIO()
    blank.save(blank_buf, format="PNG")
    blank_id = _upload(client, "blank.png", blank_buf.getvalue(), "image/png")
    blank_res = client.post(f"/api/v1/documents/{blank_id}/extract")
    assert blank_res.status_code == 200
    assert blank_res.json()["needs_review"] is True


def test_scanned_pdf_ocr_fallback(client: TestClient):
    # Create an image with realistic document-sized text, embed it into a PDF with no text layer
    img = Image.new("RGB", (520, 140), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=28)
    draw.text((24, 48), "SCANNED PDF TEST 991", fill="black", font=font)
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")

    pdf = pymupdf.open()
    page = pdf.new_page(width=520, height=140)
    page.insert_image(page.rect, stream=img_buf.getvalue())
    pdf_bytes = pdf.tobytes()
    pdf.close()

    doc_id = _upload(client, "scanned.pdf", pdf_bytes, "application/pdf")
    res = client.post(f"/api/v1/documents/{doc_id}/extract")
    assert res.status_code == 200
    data = res.json()
    assert data["method"] == "ocr"
    assert data["pages"][0]["source"] == "ocr"
    assert "SCANNED" in data["full_text"].upper()


def test_corrupt_file_returns_422(client: TestClient):
    doc_id = _upload(client, "corrupt.pdf", b"not-a-real-pdf-header", "application/pdf")
    res = client.post(f"/api/v1/documents/{doc_id}/extract")
    assert res.status_code == 422

    audit_res = client.get("/api/v1/audit")
    actions = [evt["action"] for evt in audit_res.json()]
    assert "EXTRACTION_FAILED" in actions
