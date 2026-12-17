import hashlib
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app


@pytest.fixture()
def client(tmp_path: Path):
    db_path = tmp_path / "test_zguard.db"
    storage_path = tmp_path / "storage"

    test_settings = Settings(
        database_url=f"sqlite:///{db_path}",
        storage_dir=str(storage_path),
    )

    engine = create_engine(
        test_settings.database_url,
        connect_args={"check_same_thread": False},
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

    with TestClient(app) as test_client:
        yield test_client, storage_path

    engine.dispose()


def test_health_endpoint(client):
    test_client, _ = client
    res = test_client.get("/api/v1/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["database"] == "connected"
    assert data["storage"] == "ready"
    assert "pymupdf" in data["engines"]
    assert "python_docx" in data["engines"]


def test_upload_deduplication_delete_and_audit(client):
    test_client, storage_path = client
    payload = b"Z-Guard sample confidential document text."
    expected_sha = hashlib.sha256(payload).hexdigest()

    # 1. Upload initial file
    res1 = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("sample.txt", payload, "text/plain")},
    )
    assert res1.status_code == 200
    body1 = res1.json()
    assert body1["duplicate"] is False
    assert body1["document"]["sha256"] == expected_sha
    doc_id = body1["document"]["id"]
    assert len(list(storage_path.iterdir())) == 1

    # 2. Upload exact duplicate with different filename
    res2 = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("sample_copy.txt", payload, "text/plain")},
    )
    assert res2.status_code == 200
    body2 = res2.json()
    assert body2["duplicate"] is True
    assert body2["message"] == "Duplicate Document Detected"
    assert body2["document"]["id"] == doc_id
    # Duplicate file should NOT be stored on disk
    assert len(list(storage_path.iterdir())) == 1

    # 3. Unsupported extension rejected
    bad_ext = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
    )
    assert bad_ext.status_code == 400

    # 4. Empty file rejected
    empty_res = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert empty_res.status_code == 400

    # 5. List documents & audit logs
    list_res = test_client.get("/api/v1/documents")
    assert list_res.status_code == 200
    assert len(list_res.json()) == 1

    audit_res = test_client.get("/api/v1/audit")
    assert audit_res.status_code == 200
    actions = [evt["action"] for evt in audit_res.json()]
    assert "DOCUMENT_INGESTED" in actions
    assert "DUPLICATE_DETECTED" in actions

    # 6. Delete document & verify storage cleanup
    del_res = test_client.delete(f"/api/v1/documents/{doc_id}")
    assert del_res.status_code == 200
    assert len(list(storage_path.iterdir())) == 0


def test_cors_allows_vercel_production_and_preview_origins(client):
    test_client, _ = client
    for origin in [
        "https://z-guard-frontend-nine.vercel.app",
        "https://z-guard-frontend-git-preview-demo.vercel.app",
        "http://localhost:5173",
    ]:
        pre = test_client.options(
            "/api/v1/documents",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert pre.status_code == 200
        assert pre.headers.get("access-control-allow-origin") == origin

    untrusted = test_client.options(
        "/api/v1/documents",
        headers={
            "Origin": "https://untrusted-site.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert untrusted.headers.get("access-control-allow-origin") is None
