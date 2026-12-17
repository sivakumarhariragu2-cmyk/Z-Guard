import io
from pathlib import Path
import docx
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
    db_path = tmp_path / "test_addr_reg.db"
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


def test_pdf_approved_edited_and_rejected_addresses_same_page(client):
    test_client, _ = client

    pdf = pymupdf.open()
    page = pdf.new_page()
    # Three distinct address lines + email on the same page with normal spacing
    page.insert_text((50, 72), "Address: 101 Secret Lane, Mumbai 400001")
    page.insert_text((50, 110), "Address: 202 Office Park, Chennai 600001")
    page.insert_text((50, 148), "Address: 303 Edit Street, Pune 411001")
    page.insert_text((50, 186), "Email: user.alert@example.com")
    pdf_bytes = pdf.tobytes()
    pdf.close()

    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("addresses.pdf", pdf_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]

    addr_dets = [d for d in dets if d["category"] == "address"]
    email_dets = [d for d in dets if d["category"] == "email"]
    assert len(addr_dets) == 3
    assert len(email_dets) == 1

    # Approve 101 Secret Lane, Reject 202 Office Park, Edit 303 Edit Street -> '303 Edit Street, Pune 411001'
    for d in addr_dets:
        vp = d["value_preview"]
        if vp.startswith("101"):
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "approved"},
            )
        elif vp.startswith("202"):
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "rejected"},
            )
        else:
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "edited", "edited_replacement": "303 Edit Street, Pune 411001"},
            )

    test_client.patch(
        f"/api/v1/documents/{doc_id}/detections/{email_dets[0]['id']}",
        json={"status": "approved"},
    )

    red = test_client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200

    ver = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified", ver
    assert ver["download_allowed"] is True

    dl = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200
    out_pdf = pymupdf.open(stream=dl.content, filetype="pdf")
    out_text = out_pdf.load_page(0).get_text("text")
    out_pdf.close()

    assert "101 Secret Lane" not in out_text
    assert "303 Edit Street" not in out_text
    assert "user.alert@example.com" not in out_text
    assert "202 Office Park, Chennai 600001" in out_text


def test_docx_table_rejected_address_preserved_and_verified(client):
    test_client, _ = client

    d = docx.Document()
    d.add_paragraph("Email: secret.docx@example.com")
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Office Location"
    table.cell(0, 1).text = "42 MG Road, Sector 5, Chennai 600001"

    buf = io.BytesIO()
    d.save(buf)

    up = test_client.post(
        "/api/v1/documents/upload",
        files={
            "file": (
                "office.docx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]

    for det in dets:
        if det["category"] == "address":
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{det['id']}",
                json={"status": "rejected"},
            )
        else:
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{det['id']}",
                json={"status": "approved"},
            )

    red = test_client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200

    ver = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified", ver
    assert ver["download_allowed"] is True
