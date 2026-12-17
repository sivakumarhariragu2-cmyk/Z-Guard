from pathlib import Path
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app
from app.models.document import DetectionRecord, TranslatedArtifactRecord


@pytest.fixture()
def client(tmp_path: Path):
    db_path = tmp_path / "test_review_workflow.db"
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
        yield test_client, TestingSessionLocal, storage_path

    engine.dispose()


def _make_pdf_bytes(text: str) -> bytes:
    pdf = pymupdf.open()
    pdf.new_page().insert_text((50, 72), text)
    data = pdf.tobytes()
    pdf.close()
    return data


def test_edited_mask_and_redacted_placeholders_do_not_false_trigger_credential_in_translated_pdf(client):
    test_client, _, _ = client
    orig_bytes = _make_pdf_bytes(
        "Employee Portal Details\nPassword: ZgTest#91234\nAccount report ready for review."
    )
    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("cred_doc.pdf", orig_bytes, "application/pdf")},
    )
    assert up.status_code == 200
    doc_id = up.json()["document"]["id"]

    assert test_client.post(f"/api/v1/documents/{doc_id}/extract").status_code == 200
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    assert any(d["category"] == "credential" for d in dets)

    # Reproduces the exact live failure condition: custom XXXXXXXXXXXXX mask edited replacement
    for d in dets:
        if d["category"] == "credential":
            res = test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "edited", "edited_replacement": "XXXXXXXXXXXXX"},
            )
            assert res.status_code == 200
        else:
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "approved"},
            )

    assert test_client.post(f"/api/v1/documents/{doc_id}/redact", json={}).status_code == 200
    orig_ver = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert orig_ver["status"] == "Verified", orig_ver["failure_reasons"]
    assert orig_ver["residual_issues"] == []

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

    tr_ver = test_client.post(f"/api/v1/documents/{doc_id}/verify?variant=translated").json()
    assert tr_ver["status"] == "Verified", tr_ver["failure_reasons"]
    assert tr_ver["residual_issues"] == []
    assert tr_ver["download_allowed"] is True
    assert test_client.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=translated").status_code == 200


def test_residual_credential_failure_returns_structured_masked_issue_linked_to_review_queue(client):
    test_client, SessionLocal, _ = client
    secret = "ZgLeak#7788"
    orig_bytes = _make_pdf_bytes(f"Server note\nEmail: safe.check@example.com\npassword: {secret}")

    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("residual_cred.pdf", orig_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]

    # Reject email false positive if desired, approve credential
    for d in dets:
        status_val = "approved" if d["category"] == "credential" else "rejected"
        test_client.patch(
            f"/api/v1/documents/{doc_id}/detections/{d['id']}",
            json={"status": status_val, "rejection_reason": "Synthetic contact" if status_val == "rejected" else None},
        )

    assert test_client.post(f"/api/v1/documents/{doc_id}/redact", json={}).status_code == 200
    assert test_client.post(f"/api/v1/documents/{doc_id}/verify").json()["status"] == "Verified"

    # Translate & generate translated PDF, then inject an unmasked credential leak into the generated translated PDF
    assert (
        test_client.post(
            f"/api/v1/documents/{doc_id}/translate",
            json={"target_language": "ta", "mask_before_processing": True},
        ).status_code
        == 200
    )
    assert (
        test_client.post(
            f"/api/v1/documents/{doc_id}/redact?variant=translated",
            json={"strip_metadata": True},
        ).status_code
        == 200
    )

    with SessionLocal() as db:
        tr_art = (
            db.query(TranslatedArtifactRecord)
            .filter(TranslatedArtifactRecord.document_id == doc_id)
            .first()
        )
        assert tr_art is not None and tr_art.output_path is not None
        tampered = pymupdf.open()
        tampered.new_page().insert_text((50, 72), f"Leaked password: {secret}\nOther note: [REDACTED_EMAIL]")
        tampered.save(tr_art.output_path)
        tampered.close()

    tr_ver = test_client.post(f"/api/v1/documents/{doc_id}/verify?variant=translated").json()
    assert tr_ver["status"] == "Failed"
    assert tr_ver["download_allowed"] is False
    assert len(tr_ver["residual_issues"]) >= 1

    issue = tr_ver["residual_issues"][0]
    assert issue["page_number"] == 1
    assert issue["category"] == "credential"
    assert issue["status"] == "Requires Human Review"
    assert issue["detection_id"]
    # Raw credential must never appear in UI-safe residual issue fields or failure reasons
    assert secret not in issue["value_preview"]
    assert secret not in issue["reason"]
    assert all(secret not in r for r in tr_ver["failure_reasons"])

    # Download blocked until fixed and verified
    dl_blocked = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=translated")
    assert dl_blocked.status_code == 403


def test_review_decisions_reject_reason_edit_invalidation_and_unrelated_issue_isolation(client):
    test_client, SessionLocal, _ = client
    orig_bytes = _make_pdf_bytes(
        "Ref ID: AB123456\n"
        "Address: 901 Demo Plaza, Chennai 600001\n"
        "password: SecretToken#55\n"
        "Support phone: 9876543210"
    )
    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("review_actions.pdf", orig_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]

    cred_det = next(d for d in dets if d["category"] == "credential")
    phone_det = next(d for d in dets if d["category"] == "phone")
    addr_det = next(d for d in dets if d["category"] == "address")

    # Approve phone, leave credential pending, reject address with explicit reason
    rej_res = test_client.patch(
        f"/api/v1/documents/{doc_id}/detections/{addr_det['id']}",
        json={"status": "rejected", "rejection_reason": "Public office address"},
    )
    assert rej_res.status_code == 200
    assert rej_res.json()["rejection_reason"] == "Public office address"

    test_client.patch(
        f"/api/v1/documents/{doc_id}/detections/{phone_det['id']}",
        json={"status": "approved"},
    )

    # Redact and verify while credential is STILL pending -> verification MUST fail cleanly!
    test_client.post(f"/api/v1/documents/{doc_id}/redact", json={})
    ver_pending = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver_pending["status"] == "Failed"
    assert ver_pending["download_allowed"] is False
    assert any(i["category"] == "credential" and i["detection_id"] == cred_det["id"] for i in ver_pending["residual_issues"])
    assert test_client.get(f"/api/v1/documents/{doc_id}/redacted/download").status_code == 403

    # Edit phone with safe mask replacement and approve credential -> then translate & verify both
    edit_res = test_client.patch(
        f"/api/v1/documents/{doc_id}/detections/{phone_det['id']}",
        json={"status": "edited", "edited_replacement": "[REDACTED_PHONE]"},
    )
    assert edit_res.status_code == 200
    test_client.patch(
        f"/api/v1/documents/{doc_id}/detections/{cred_det['id']}",
        json={"status": "approved"},
    )
    # Rejecting a false positive did NOT hide unrelated credential; approving it + re-redacting allows pass
    test_client.post(f"/api/v1/documents/{doc_id}/redact", json={})
    ver_ok = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver_ok["status"] == "Verified", ver_ok["failure_reasons"]
    assert ver_ok["download_allowed"] is True

    # Translate & verify independently; rejected address decision preserves invalidation boundary
    test_client.post(
        f"/api/v1/documents/{doc_id}/translate",
        json={"target_language": "ta", "mask_before_processing": True},
    )
    test_client.post(f"/api/v1/documents/{doc_id}/redact?variant=translated", json={})
    tr_ver = test_client.post(f"/api/v1/documents/{doc_id}/verify?variant=translated").json()
    assert tr_ver["status"] == "Verified", tr_ver["failure_reasons"]

    # Changing any review decision invalidates BOTH original and translated verifications
    test_client.patch(
        f"/api/v1/documents/{doc_id}/detections/{cred_det['id']}",
        json={"status": "rejected", "rejection_reason": "Testing invalidation"},
    )
    assert test_client.get(f"/api/v1/documents/{doc_id}/redacted/download").status_code == 403
    assert test_client.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=translated").status_code == 403
