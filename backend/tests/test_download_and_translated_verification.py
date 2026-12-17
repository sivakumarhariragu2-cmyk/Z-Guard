from pathlib import Path
import re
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
    db_path = tmp_path / "test_downloads.db"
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


def test_original_and_translated_protected_pdfs_enforce_separate_verification(client):
    test_client, storage_path = client

    pdf = pymupdf.open()
    pdf.new_page().insert_text(
        (50, 72),
        "Employee Email: dual.check@example.com\nThe security report is ready for review.",
    )
    orig_bytes = pdf.tobytes()
    pdf.close()

    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("dual.pdf", orig_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    for d in dets:
        test_client.patch(
            f"/api/v1/documents/{doc_id}/detections/{d['id']}",
            json={"status": "approved"},
        )

    # 1. Original-language redacted PDF: blocked before verification, allowed after
    orig_red = test_client.post(f"/api/v1/documents/{doc_id}/redact", json={}).json()
    assert orig_red["output_filename"].endswith(".pdf")
    assert test_client.get(f"/api/v1/documents/{doc_id}/redacted/download").status_code == 403
    orig_ver = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert orig_ver["status"] == "Verified"
    assert test_client.get(f"/api/v1/documents/{doc_id}/redacted/download").status_code == 200

    # 2. Translate to Tamil and generate genuine translated protected PDF
    tr_res = test_client.post(
        f"/api/v1/documents/{doc_id}/translate",
        json={"target_language": "ta", "mask_before_processing": True},
    )
    assert tr_res.status_code == 200

    tr_red = test_client.post(
        f"/api/v1/documents/{doc_id}/redact?variant=translated",
        json={"strip_metadata": True},
    )
    assert tr_red.status_code == 200
    tr_filename = tr_red.json()["output_filename"]
    assert tr_filename.endswith(".pdf")
    assert tr_filename != orig_red["output_filename"]
    assert tr_red.json()["verified"] is False

    # Translated download MUST be blocked even though original-language PDF is Verified!
    assert (
        test_client.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=translated").status_code
        == 403
    )

    # Verify translated PDF independently -> separate SHA-256 hash, all PDF checks pass
    tr_ver = test_client.post(f"/api/v1/documents/{doc_id}/verify?variant=translated").json()
    assert tr_ver["status"] == "Verified"
    assert tr_ver["download_allowed"] is True
    assert tr_ver["protected_sha256"] != orig_ver["protected_sha256"]

    # Download genuine translated PDF & inspect with PyMuPDF
    tr_dl = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=translated")
    assert tr_dl.status_code == 200
    assert tr_dl.headers["content-type"] == "application/pdf"
    tr_pdf = pymupdf.open(stream=tr_dl.content, filetype="pdf")
    tr_page = tr_pdf.load_page(0)
    tr_black_rects = [d for d in tr_page.get_drawings() if d.get("fill") == (0.0, 0.0, 0.0)]
    tr_annots = [a for page in tr_pdf for a in (page.annots() or [])]
    tr_pdf_text = "\n".join(tr_pdf.load_page(i).get_text("text") for i in range(tr_pdf.page_count))
    tr_pdf.close()

    assert len(tr_black_rects) >= 1
    assert tr_annots == []
    assert b"dual.check@example.com" not in tr_dl.content
    assert "dual.check@example.com" not in tr_pdf_text
    assert "[REDACTED_EMAIL]" in tr_pdf_text
    assert re.search(r"[\u0B80-\u0BFF]", tr_pdf_text)

    # Re-running redaction invalidates original-language verification
    test_client.post(f"/api/v1/documents/{doc_id}/redact", json={})
    assert test_client.get(f"/api/v1/documents/{doc_id}/verification").status_code == 404
    assert test_client.get(f"/api/v1/documents/{doc_id}/redacted/download").status_code == 403

    # Re-running translation invalidates translated artifact verification
    test_client.post(
        f"/api/v1/documents/{doc_id}/translate",
        json={"target_language": "ta", "mask_before_processing": True},
    )
    assert test_client.get(f"/api/v1/documents/{doc_id}/verification?variant=translated").status_code == 404
    assert (
        test_client.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=translated").status_code
        == 404
    )

    # Re-generate + verify + tamper translated PDF -> Failed & blocked
    tr_red2 = test_client.post(
        f"/api/v1/documents/{doc_id}/redact?variant=translated",
        json={"strip_metadata": True},
    ).json()
    test_client.post(f"/api/v1/documents/{doc_id}/verify?variant=translated")
    (storage_path / tr_red2["output_filename"]).write_bytes(b"corrupted-tampered-pdf")
    tr_ver_after = test_client.get(
        f"/api/v1/documents/{doc_id}/verification?variant=translated"
    ).json()
    assert tr_ver_after["status"] == "Failed"
    assert (
        test_client.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=translated").status_code
        == 403
    )


def test_mixed_language_translation_and_protected_pdf(client):
    test_client, _ = client
    mixed_text = (
        "Employee Email: mixed.user@example.com\n"
        "The security report is ready for review.\n"
        "தமிழ் ஆவணம் 2026"
    ).encode("utf-8")

    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("mixed.txt", mixed_text, "text/plain")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    for d in dets:
        test_client.patch(
            f"/api/v1/documents/{doc_id}/detections/{d['id']}",
            json={"status": "approved"},
        )

    tr = test_client.post(
        f"/api/v1/documents/{doc_id}/translate",
        json={"target_language": "ta", "mask_before_processing": True},
    )
    assert tr.status_code == 200
    tr_text = tr.json()["full_translated_text"]
    assert "mixed.user@example.com" not in tr_text
    assert "[REDACTED_EMAIL]" in tr_text
    assert "தமிழ் ஆவணம் 2026" in tr_text

    assert test_client.post(f"/api/v1/documents/{doc_id}/redact?variant=translated", json={}).status_code == 200
    ver = test_client.post(f"/api/v1/documents/{doc_id}/verify?variant=translated").json()
    assert ver["status"] == "Verified"
