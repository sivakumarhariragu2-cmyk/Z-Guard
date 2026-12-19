from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app
from app.models.document import AuditLogRecord, ShareLinkRecord


@pytest.fixture()
def share_env(tmp_path: Path):
    db_path = tmp_path / "test_shares.db"
    storage_path = tmp_path / "storage"
    test_settings = Settings(database_url=f"sqlite:///{db_path}", storage_dir=str(storage_path))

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

    with TestClient(app) as test_client:
        yield test_client, TestingSessionLocal, storage_path

    engine.dispose()


def _build_pdf_bytes(text: str) -> bytes:
    pdf = pymupdf.open()
    pdf.set_metadata({"author": "SecretAuthor", "title": "Confidential Memo"})
    page = pdf.new_page()
    page.insert_text((50, 72), text)
    data = pdf.tobytes()
    pdf.close()
    return data


def _upload_extract_scan_approve_redact(
    client: TestClient,
    *,
    verify: bool = True,
    redact: bool = True,
    email: str = "share.secret@example.com",
) -> str:
    pdf_bytes = _build_pdf_bytes(f"Public Header\nContact Email: {email}\nPublic Footer")
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("shared_case.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 200
    doc_id = up.json()["document"]["id"]

    if not redact:
        return doc_id

    ext = client.post(f"/api/v1/documents/{doc_id}/extract")
    assert ext.status_code == 200
    scan = client.post(f"/api/v1/documents/{doc_id}/scan", json={})
    assert scan.status_code == 200
    for det in scan.json()["detections"]:
        patch = client.patch(
            f"/api/v1/documents/{doc_id}/detections/{det['id']}",
            json={"status": "approved"},
        )
        assert patch.status_code == 200

    red = client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200

    if verify:
        ver = client.post(f"/api/v1/documents/{doc_id}/verify")
        assert ver.status_code == 200
        assert ver.json()["status"] == "Verified"

    return doc_id


def test_unredacted_and_unverified_documents_rejected(share_env):
    client, _, _ = share_env

    unredacted_id = _upload_extract_scan_approve_redact(client, redact=False, verify=False)
    res_unredacted = client.post(
        "/api/v1/shares",
        json={"document_id": unredacted_id, "variant": "original"},
    )
    assert res_unredacted.status_code == 403

    unverified_id = _upload_extract_scan_approve_redact(
        client, redact=True, verify=False, email="second.secret@example.com"
    )
    res_unverified = client.post(
        "/api/v1/shares",
        json={"document_id": unverified_id, "variant": "original"},
    )
    assert res_unverified.status_code == 403

    # Using internal document ID as access token must never work
    bad_lookup = client.get(f"/api/v1/shares/access/{unredacted_id}")
    assert bad_lookup.status_code == 404
    bad_download = client.post(f"/api/v1/shares/access/{unverified_id}", json={})
    assert bad_download.status_code == 404


def test_unique_token_generation_and_no_secret_leak(share_env):
    client, SessionLocal, _ = share_env
    doc_id = _upload_extract_scan_approve_redact(client)

    r1 = client.post(
        "/api/v1/shares",
        json={
            "document_id": doc_id,
            "variant": "original",
            "expires_in_minutes": 30,
            "max_accesses": 3,
            "password_protected": True,
            "password": "StrongSharePass!99",
        },
    )
    r2 = client.post(
        "/api/v1/shares",
        json={
            "document_id": doc_id,
            "variant": "original",
            "expires_in_minutes": 120,
            "max_accesses": 10,
            "password_protected": False,
        },
    )
    assert r1.status_code == 201
    assert r2.status_code == 201

    t1 = r1.json()["access_token"]
    t2 = r2.json()["access_token"]
    assert t1 != t2
    assert t1 != doc_id and t2 != doc_id
    assert len(t1) >= 24

    # List response must never return raw tokens or password hashes
    listed = client.get("/api/v1/shares").json()
    assert len(listed) == 2
    serialized_list = str(listed)
    assert t1 not in serialized_list
    assert t2 not in serialized_list
    assert "StrongSharePass!99" not in serialized_list

    # DB stores only token_hash and salted password_hash, never plaintext secrets
    with SessionLocal() as db:
        rows = db.query(ShareLinkRecord).all()
        assert len(rows) == 2
        for row in rows:
            assert row.token_hash != t1
            assert row.token_hash != t2
            assert row.password_hash != "StrongSharePass!99"
        audits = db.query(AuditLogRecord).all()
        audit_text = " ".join(a.detail for a in audits)
        assert "StrongSharePass!99" not in audit_text
        assert t1 not in audit_text
        assert t2 not in audit_text


def test_password_protection_and_independent_configs(share_env):
    client, _, _ = share_env
    doc_id = _upload_extract_scan_approve_redact(client)

    protected = client.post(
        "/api/v1/shares",
        json={
            "document_id": doc_id,
            "variant": "original",
            "expires_in_minutes": 60,
            "max_accesses": 2,
            "password_protected": True,
            "password": "ValidPassword42",
        },
    ).json()

    open_link = client.post(
        "/api/v1/shares",
        json={
            "document_id": doc_id,
            "variant": "original",
            "expires_in_minutes": 60,
            "max_accesses": 1,
            "password_protected": False,
        },
    ).json()

    p_token = protected["access_token"]
    o_token = open_link["access_token"]

    # Wrong and missing passwords must return 401 and MUST NOT consume access quota
    assert client.post(f"/api/v1/shares/access/{p_token}", json={}).status_code == 401
    assert (
        client.post(
            f"/api/v1/shares/access/{p_token}",
            json={"password": "WrongPassword"},
        ).status_code
        == 401
    )

    info_after_fail = client.get(f"/api/v1/shares/access/{p_token}").json()
    assert info_after_fail["access_count"] == 0
    assert info_after_fail["remaining_accesses"] == 2

    # Correct password succeeds and serves verified redacted PDF (not sensitive original text)
    ok_res = client.post(
        f"/api/v1/shares/access/{p_token}",
        json={"password": "ValidPassword42"},
    )
    assert ok_res.status_code == 200
    assert ok_res.headers["content-type"] == "application/pdf"
    downloaded_pdf = pymupdf.open(stream=ok_res.content, filetype="pdf")
    extracted = "\n".join(page.get_text("text") for page in downloaded_pdf)
    downloaded_pdf.close()
    assert "share.secret@example.com" not in extracted
    assert "Public Header" in extracted

    # Open link independent quota exhaustion does not affect password-protected link
    assert client.post(f"/api/v1/shares/access/{o_token}", json={}).status_code == 200
    assert client.post(f"/api/v1/shares/access/{o_token}", json={}).status_code == 403
    o_info = client.get(f"/api/v1/shares/access/{o_token}").json()
    assert o_info["status"] == "Access Limit Reached"

    p_info = client.get(f"/api/v1/shares/access/{p_token}").json()
    assert p_info["status"] == "Active"
    assert p_info["remaining_accesses"] == 1


def test_expiration_and_revocation_enforcement(share_env):
    client, SessionLocal, _ = share_env
    doc_id = _upload_extract_scan_approve_redact(client)

    expired_share = client.post(
        "/api/v1/shares",
        json={"document_id": doc_id, "expires_in_minutes": 10, "max_accesses": 5},
    ).json()
    revoked_share = client.post(
        "/api/v1/shares",
        json={"document_id": doc_id, "expires_in_minutes": 60, "max_accesses": 5},
    ).json()

    with SessionLocal() as db:
        row = (
            db.query(ShareLinkRecord)
            .filter(ShareLinkRecord.id == expired_share["share"]["id"])
            .first()
        )
        assert row is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

    exp_token = expired_share["access_token"]
    assert client.get(f"/api/v1/shares/access/{exp_token}").json()["status"] == "Expired"
    assert client.post(f"/api/v1/shares/access/{exp_token}", json={}).status_code == 410

    rev_id = revoked_share["share"]["id"]
    rev_token = revoked_share["access_token"]
    revoke_res = client.post(f"/api/v1/shares/{rev_id}/revoke")
    assert revoke_res.status_code == 200
    assert revoke_res.json()["status"] == "Revoked"
    assert client.get(f"/api/v1/shares/access/{rev_token}").json()["status"] == "Revoked"
    assert client.post(f"/api/v1/shares/access/{rev_token}", json={}).status_code == 403


def test_concurrent_access_cannot_exceed_limit(share_env):
    client, _, _ = share_env
    doc_id = _upload_extract_scan_approve_redact(client)

    share = client.post(
        "/api/v1/shares",
        json={
            "document_id": doc_id,
            "variant": "original",
            "expires_in_minutes": 60,
            "max_accesses": 2,
            "password_protected": False,
        },
    ).json()
    token = share["access_token"]

    def attempt(_: int) -> int:
        resp = client.post(f"/api/v1/shares/access/{token}", json={})
        return resp.status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(attempt, range(10)))

    assert statuses.count(200) == 2
    assert statuses.count(403) == 8

    info = client.get(f"/api/v1/shares/access/{token}").json()
    assert info["access_count"] == 2
    assert info["remaining_accesses"] == 0
    assert info["status"] == "Access Limit Reached"


def test_translated_variant_requires_independent_verification(share_env):
    client, _, _ = share_env
    doc_id = _upload_extract_scan_approve_redact(client, redact=True, verify=True)

    # Original is Verified, but translated artifact does not exist / is not Verified -> blocked
    res = client.post(
        "/api/v1/shares",
        json={"document_id": doc_id, "variant": "translated"},
    )
    assert res.status_code == 403


def test_re_redaction_blocks_previously_created_share_until_reverified(share_env):
    client, _, _ = share_env
    doc_id = _upload_extract_scan_approve_redact(client, redact=True, verify=True)

    share = client.post(
        "/api/v1/shares",
        json={"document_id": doc_id, "variant": "original", "max_accesses": 3},
    ).json()
    token = share["access_token"]

    # Re-running redaction resets VerificationRecord to Verification Pending
    re_red = client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert re_red.status_code == 200

    blocked = client.post(f"/api/v1/shares/access/{token}", json={})
    assert blocked.status_code == 403
