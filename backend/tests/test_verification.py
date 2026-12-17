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
    db_path = tmp_path / "test_verify.db"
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


def _prepare_redacted_pdf(client: TestClient, pages: list[str]) -> tuple[str, str]:
    pdf = pymupdf.open()
    pdf.set_metadata({"author": "TestAdmin", "title": "Synthetic Sensitive Doc"})
    for txt in pages:
        p = pdf.new_page()
        p.insert_text((50, 72), txt)
    pdf_bytes = pdf.tobytes()
    pdf.close()

    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("doc.pdf", pdf_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    client.post(f"/api/v1/documents/{doc_id}/extract")
    scan = client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()
    for det in scan["detections"]:
        client.patch(
            f"/api/v1/documents/{doc_id}/detections/{det['id']}",
            json={"status": "approved"},
        )
    red = client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200
    return doc_id, red.json()["output_filename"]


def test_successful_multipage_redaction_and_verification(client):
    test_client, _ = client
    doc_id, _ = _prepare_redacted_pdf(
        test_client,
        [
            "Public Intro\nEmail: verify.user@example.com\nPublic End 1",
            "Public Page 2\nPAN: ABCPE1234F\nPublic End 2",
        ],
    )

    res = test_client.post(f"/api/v1/documents/{doc_id}/verify")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "Verified"
    assert data["download_allowed"] is True
    assert data["failure_reasons"] == []
    assert all(c["status"] == "passed" for c in data["checks"])

    doc = test_client.get(f"/api/v1/documents/{doc_id}").json()
    assert doc["stage"] == "verified"


def test_residual_sensitive_text_and_partial_redaction_fail(client):
    test_client, storage_path = client
    doc_id, out_name = _prepare_redacted_pdf(
        test_client,
        ["Email: leak.target@example.com"],
    )
    out_path = storage_path / out_name

    # Tamper protected PDF to re-introduce the sensitive email
    doc = pymupdf.open(str(out_path))
    doc.load_page(0).insert_text((50, 120), "leak.target@example.com")
    doc.save(str(out_path), incremental=False) if False else None
    tmp_out = storage_path / f"tmp_{out_name}"
    doc.save(str(tmp_out))
    doc.close()
    tmp_out.replace(out_path)

    res = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert res["status"] == "Failed"
    assert res["download_allowed"] is False
    text_chk = next(c for c in res["checks"] if c["id"] == "chk-text")
    assert text_chk["status"] == "failed"

    # Partial redaction (only part of card/email core remains)
    doc2 = pymupdf.open()
    p = doc2.new_page()
    p.insert_text((50, 120), "target@example.com")
    doc2.save(str(tmp_out))
    doc2.close()
    tmp_out.replace(out_path)

    # Check partial core detection: 'leak.target@example.com' vs 'target@example.com'
    # Add a longer numeric test for partial digit core check
    doc_id2, out_name2 = _prepare_redacted_pdf(
        test_client,
        ["Account No: 987654321098"],
    )
    out_path2 = storage_path / out_name2
    d_part = pymupdf.open()
    d_part.new_page().insert_text((50, 100), "Partial leftover: 321098")
    tmp2 = storage_path / f"tmp_{out_name2}"
    d_part.save(str(tmp2))
    d_part.close()
    tmp2.replace(out_path2)

    res2 = test_client.post(f"/api/v1/documents/{doc_id2}/verify").json()
    assert res2["status"] == "Failed"


def test_metadata_and_xml_metadata_leakage_fail(client):
    test_client, storage_path = client
    doc_id, out_name = _prepare_redacted_pdf(
        test_client,
        ["Email: meta.user@example.com"],
    )
    out_path = storage_path / out_name
    tmp_out = storage_path / f"tmp_{out_name}"

    doc = pymupdf.open(str(out_path))
    doc.set_metadata({"author": "LeakedAuthor"})
    doc.set_xml_metadata(
        '<?xpacket begin=""?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>meta.user@example.com</dc:creator></rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    )
    doc.save(str(tmp_out))
    doc.close()
    tmp_out.replace(out_path)

    res = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert res["status"] == "Failed"
    meta_chk = next(c for c in res["checks"] if c["id"] == "chk-metadata")
    assert meta_chk["status"] == "failed"


def test_missing_redaction_page_coverage_fails(client):
    test_client, storage_path = client
    doc_id, out_name = _prepare_redacted_pdf(
        test_client,
        ["Page 1: Email: a@example.com", "Page 2: PAN ABCPE1234F"],
    )
    out_path = storage_path / out_name
    tmp_out = storage_path / f"tmp_{out_name}"

    # Drop page 2 from protected PDF -> page count mismatch
    doc = pymupdf.open(str(out_path))
    doc.delete_page(1)
    doc.save(str(tmp_out))
    doc.close()
    tmp_out.replace(out_path)

    res = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert res["status"] == "Failed"
    cov_chk = next(c for c in res["checks"] if c["id"] == "chk-coverage")
    assert cov_chk["status"] == "failed"


def test_original_file_integrity_missing_and_corrupt_protected_pdf(client):
    test_client, storage_path = client
    doc_id, out_name = _prepare_redacted_pdf(
        test_client,
        ["Email: integrity@example.com"],
    )
    out_path = storage_path / out_name
    orig_path = storage_path / f"{doc_id}.pdf"

    # 1. Corrupt protected PDF
    out_path.write_bytes(b"corrupted-not-a-pdf")
    res_corrupt = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert res_corrupt["status"] == "Failed"
    assert res_corrupt["download_allowed"] is False

    # 2. Missing protected PDF
    out_path.unlink()
    res_missing = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert res_missing["status"] == "Failed"

    # 3. Re-generate valid redacted PDF, then tamper original file -> integrity check fails
    test_client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    orig_path.write_bytes(b"tampered-original")
    res_orig = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert res_orig["status"] == "Failed"
    int_chk = next(c for c in res_orig["checks"] if c["id"] == "chk-integrity")
    assert int_chk["status"] == "failed"


def test_reverification_and_artifact_tamper_invalidation(client):
    test_client, storage_path = client
    doc_id, out_name = _prepare_redacted_pdf(
        test_client,
        ["Email: clean@example.com"],
    )
    v1 = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert v1["status"] == "Verified"

    # Modify protected artifact on disk after verification
    out_path = storage_path / out_name
    out_path.write_bytes(out_path.read_bytes() + b"\n%tamper")

    # GET /verification must detect hash mismatch and invalidate Verified status
    v_get = test_client.get(f"/api/v1/documents/{doc_id}/verification").json()
    assert v_get["status"] == "Failed"
    assert v_get["download_allowed"] is False

    # Re-redact and re-verify cleanly
    test_client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    v2 = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert v2["status"] == "Verified"
