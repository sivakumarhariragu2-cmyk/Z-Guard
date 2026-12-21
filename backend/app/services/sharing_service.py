from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
import time
import uuid
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import (
    compute_sha256_bytes,
    generate_share_token,
    hash_share_password,
    sanitize_filename,
    verify_share_password,
)
from app.models.document import (
    DocumentRecord,
    RedactionRecord,
    ShareLinkRecord,
    TranslatedArtifactRecord,
)
from app.schemas.document import (
    ShareLinkCreateOut,
    ShareLinkCreateRequest,
    ShareLinkOut,
    SharePublicInfoOut,
)
from app.services.document_service import get_document_verification, record_audit_event

_SHARE_ACCESS_LOCK = threading.Lock()
_RATE_LIMIT_LOCK = threading.Lock()
_FAILED_PASSWORD_ATTEMPTS: dict[tuple[str, str], list[float]] = {}
_SHARE_PASSWORD_MAX_ATTEMPTS = 5
_SHARE_PASSWORD_WINDOW_SECONDS = 300


def reset_share_rate_limits() -> None:
    """Clear in-memory password attempt rate-limit counters (used in tests)."""
    with _RATE_LIMIT_LOCK:
        _FAILED_PASSWORD_ATTEMPTS.clear()


def _check_password_rate_limit(token_hash: str, client_ip: str) -> int | None:
    """Return Retry-After seconds if caller exceeded failed password threshold, else None."""
    now_mono = time.monotonic()
    cutoff = now_mono - _SHARE_PASSWORD_WINDOW_SECONDS
    key = (token_hash, client_ip or "unknown")
    with _RATE_LIMIT_LOCK:
        recent = [ts for ts in _FAILED_PASSWORD_ATTEMPTS.get(key, []) if ts >= cutoff]
        if recent:
            _FAILED_PASSWORD_ATTEMPTS[key] = recent
        else:
            _FAILED_PASSWORD_ATTEMPTS.pop(key, None)
        if len(recent) >= _SHARE_PASSWORD_MAX_ATTEMPTS:
            retry_after = max(1, int(_SHARE_PASSWORD_WINDOW_SECONDS - (now_mono - recent[0])))
            return retry_after
    return None


def _record_failed_password_attempt(token_hash: str, client_ip: str) -> None:
    now_mono = time.monotonic()
    cutoff = now_mono - _SHARE_PASSWORD_WINDOW_SECONDS
    key = (token_hash, client_ip or "unknown")
    with _RATE_LIMIT_LOCK:
        recent = [ts for ts in _FAILED_PASSWORD_ATTEMPTS.get(key, []) if ts >= cutoff]
        recent.append(now_mono)
        _FAILED_PASSWORD_ATTEMPTS[key] = recent


def _clear_failed_password_attempts(token_hash: str, client_ip: str) -> None:
    with _RATE_LIMIT_LOCK:
        _FAILED_PASSWORD_ATTEMPTS.pop((token_hash, client_ip or "unknown"), None)

_MIME_MAP = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "txt": "text/plain",
    "csv": "text/csv",
    "json": "application/json",
    "md": "text/markdown",
}


class ShareAccessError(Exception):
    """Domain exception carrying an exact HTTP status code for share validation failures."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.headers = headers or {}


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _compute_share_status(share: ShareLinkRecord, now: datetime | None = None) -> str:
    if share.revoked:
        return "Revoked"
    ref_now = now or datetime.now(timezone.utc)
    if ref_now >= _as_utc(share.expires_at):
        return "Expired"
    if share.access_count >= share.max_accesses:
        return "Access Limit Reached"
    return "Active"


def _resolve_verified_artifact(
    db: Session,
    settings: Settings,
    document_id: str,
    variant: str,
) -> tuple[DocumentRecord, Path, str, str]:
    """Validate that the requested protected artifact exists, is permanently redacted,
    passes independent verification, and matches its verified SHA-256 hash on disk."""
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise ShareAccessError(404, "Document not found.")

    if variant == "translated":
        tr_art = (
            db.query(TranslatedArtifactRecord)
            .filter(TranslatedArtifactRecord.document_id == document_id)
            .first()
        )
        if not tr_art or not tr_art.output_path or not tr_art.output_filename:
            raise ShareAccessError(
                403,
                "Only permanently redacted and independently verified documents can be shared.",
            )
        ver_out = get_document_verification(db, document_id, variant="translated")
        if ver_out is None or ver_out.status != "Verified":
            status_label = ver_out.status if ver_out else "Verification Pending"
            raise ShareAccessError(
                403,
                f"Sharing blocked: translated protected artifact status is '{status_label}'. Independent verification is required.",
            )
        target = Path(tr_art.output_path).resolve()
        filename = tr_art.output_filename
        media_type = "application/pdf"
    else:
        red_rec = (
            db.query(RedactionRecord)
            .filter(RedactionRecord.document_id == document_id)
            .first()
        )
        if not red_rec or not red_rec.output_path or not red_rec.output_filename:
            raise ShareAccessError(
                403,
                "Only permanently redacted and independently verified documents can be shared.",
            )
        ver_out = get_document_verification(db, document_id, variant="original")
        if ver_out is None or ver_out.status != "Verified":
            status_label = ver_out.status if ver_out else "Verification Pending"
            raise ShareAccessError(
                403,
                f"Sharing blocked: document verification status is '{status_label}'. Independent verification is required.",
            )
        target = Path(red_rec.output_path).resolve()
        filename = red_rec.output_filename
        ext = target.suffix.lower().lstrip(".")
        media_type = _MIME_MAP.get(ext, "application/octet-stream")

    storage_root = settings.resolved_storage_path.resolve()
    if storage_root not in target.parents or not target.exists() or not target.is_file():
        raise ShareAccessError(403, "Protected artifact is missing or invalid on disk.")

    actual_hash = compute_sha256_bytes(target.read_bytes())
    if actual_hash != ver_out.protected_sha256:
        raise ShareAccessError(
            403,
            "Sharing blocked: protected artifact integrity hash no longer matches verified record.",
        )

    safe_name = sanitize_filename(filename)
    return record, target, safe_name, media_type


def _artifact_format_for_share(db: Session, share: ShareLinkRecord, doc: DocumentRecord | None) -> str:
    if share.artifact_variant == "translated":
        return "pdf"
    red_rec = (
        db.query(RedactionRecord)
        .filter(RedactionRecord.document_id == share.document_id)
        .first()
    )
    if red_rec and red_rec.output_filename and "." in red_rec.output_filename:
        return red_rec.output_filename.rsplit(".", 1)[-1].lower()
    if doc and doc.file_type:
        return doc.file_type.lower()
    return "pdf"


def _to_share_out(
    db: Session,
    share: ShareLinkRecord,
    doc: DocumentRecord | None = None,
) -> ShareLinkOut:
    doc_record = doc or db.query(DocumentRecord).filter(DocumentRecord.id == share.document_id).first()
    doc_name = doc_record.original_filename if doc_record else "Deleted Document"
    artifact_format = _artifact_format_for_share(db, share, doc_record)
    status = _compute_share_status(share)
    remaining = 0 if status != "Active" else max(0, share.max_accesses - share.access_count)
    return ShareLinkOut(
        id=share.id,
        document_id=share.document_id,
        document_name=doc_name,
        artifact_variant=share.artifact_variant,
        artifact_format=artifact_format,
        token_prefix=share.token_prefix,
        expires_at=_as_utc(share.expires_at),
        max_accesses=share.max_accesses,
        access_count=share.access_count,
        remaining_accesses=remaining,
        password_protected=bool(share.password_protected),
        status=status,
        created_at=_as_utc(share.created_at),
        revoked_at=_as_utc(share.revoked_at) if share.revoked_at else None,
        last_accessed_at=_as_utc(share.last_accessed_at) if share.last_accessed_at else None,
    )


def create_share_link_service(
    db: Session,
    settings: Settings,
    body: ShareLinkCreateRequest,
) -> ShareLinkCreateOut:
    if body.password_protected:
        if not body.password or not body.password.strip():
            raise ValueError("A non-empty password is required when password protection is enabled.")
        if len(body.password) < 4:
            raise ValueError("Share link password must be at least 4 characters.")

    record, target, _, _ = _resolve_verified_artifact(
        db, settings, body.document_id, body.variant
    )

    raw_token, token_hash, token_prefix = generate_share_token()
    password_hash = hash_share_password(body.password) if body.password_protected and body.password else None

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=body.expires_in_minutes)

    share = ShareLinkRecord(
        id=f"shr-{uuid.uuid4().hex[:12]}",
        document_id=record.id,
        artifact_variant=body.variant,
        token_hash=token_hash,
        token_prefix=token_prefix,
        expires_at=expires_at,
        max_accesses=body.max_accesses,
        access_count=0,
        password_protected=1 if body.password_protected else 0,
        password_hash=password_hash,
        revoked=0,
        created_at=now,
    )
    db.add(share)
    db.commit()
    db.refresh(share)

    record_audit_event(
        db,
        action="SHARE_LINK_CREATED",
        severity="info",
        detail=(
            f"Created secure share link ({token_prefix}...) for '{record.original_filename}' "
            f"[{body.variant}, max_accesses={body.max_accesses}, "
            f"expires_in={body.expires_in_minutes}m, password_protected={bool(body.password_protected)}]."
        ),
        document_id=record.id,
        document_name=record.original_filename,
    )

    share_out = _to_share_out(db, share, record)
    if target.suffix:
        share_out.artifact_format = target.suffix.lower().lstrip(".")

    return ShareLinkCreateOut(
        share=share_out,
        access_token=raw_token,
        share_path=f"/share/{raw_token}",
    )


def list_share_links_service(
    db: Session,
    document_id: str | None = None,
) -> list[ShareLinkOut]:
    query = db.query(ShareLinkRecord).order_by(ShareLinkRecord.created_at.desc())
    if document_id:
        query = query.filter(ShareLinkRecord.document_id == document_id)
    rows = query.all()
    docs_by_id = {
        doc.id: doc
        for doc in db.query(DocumentRecord).all()
    }
    return [_to_share_out(db, row, docs_by_id.get(row.document_id)) for row in rows]


def revoke_share_link_service(db: Session, share_id: str) -> ShareLinkOut:
    share = db.query(ShareLinkRecord).filter(ShareLinkRecord.id == share_id).first()
    if not share:
        raise FileNotFoundError("Share link not found.")

    doc = db.query(DocumentRecord).filter(DocumentRecord.id == share.document_id).first()
    doc_name = doc.original_filename if doc else "Deleted Document"

    if not share.revoked:
        share.revoked = 1
        share.revoked_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(share)
        record_audit_event(
            db,
            action="SHARE_LINK_REVOKED",
            severity="warning",
            detail=f"Revoked secure share link ({share.token_prefix}...) for '{doc_name}'.",
            document_id=share.document_id,
            document_name=doc_name,
        )

    return _to_share_out(db, share, doc)


def get_public_share_info_service(db: Session, raw_token: str) -> SharePublicInfoOut:
    cleaned = (raw_token or "").strip()
    if not cleaned:
        raise ShareAccessError(404, "Invalid share link.")

    token_hash = compute_sha256_bytes(cleaned.encode("utf-8"))
    share = db.query(ShareLinkRecord).filter(ShareLinkRecord.token_hash == token_hash).first()
    if not share:
        raise ShareAccessError(404, "Share link not found or invalid.")

    doc = db.query(DocumentRecord).filter(DocumentRecord.id == share.document_id).first()
    if not doc:
        raise ShareAccessError(404, "Shared document is no longer available.")

    ver_out = get_document_verification(db, share.document_id, variant=share.artifact_variant)
    verified_protected = bool(ver_out and ver_out.status == "Verified")
    status = _compute_share_status(share)
    remaining = 0 if status != "Active" else max(0, share.max_accesses - share.access_count)
    artifact_format = _artifact_format_for_share(db, share, doc)

    return SharePublicInfoOut(
        artifact_variant=share.artifact_variant,
        artifact_format=artifact_format,
        document_name=doc.original_filename,
        status=status,
        password_protected=bool(share.password_protected),
        expires_at=_as_utc(share.expires_at),
        max_accesses=share.max_accesses,
        access_count=share.access_count,
        remaining_accesses=remaining,
        verified_protected=verified_protected,
    )


def access_shared_document_service(
    db: Session,
    settings: Settings,
    raw_token: str,
    password: str | None = None,
    client_ip: str = "unknown",
) -> tuple[Path, str, str]:
    cleaned = (raw_token or "").strip()
    if not cleaned:
        raise ShareAccessError(404, "Invalid share link.")

    token_hash = compute_sha256_bytes(cleaned.encode("utf-8"))

    with _SHARE_ACCESS_LOCK:
        db.expire_all()
        share = db.query(ShareLinkRecord).filter(ShareLinkRecord.token_hash == token_hash).first()
        if not share:
            raise ShareAccessError(404, "Invalid or unknown share link.")

        doc = db.query(DocumentRecord).filter(DocumentRecord.id == share.document_id).first()
        doc_name = doc.original_filename if doc else None

        if share.revoked:
            record_audit_event(
                db,
                action="SHARE_ACCESS_DENIED",
                severity="warning",
                detail=f"Blocked access via revoked share link ({share.token_prefix}...).",
                document_id=share.document_id,
                document_name=doc_name,
            )
            raise ShareAccessError(403, "This share link has been revoked.")

        now = datetime.now(timezone.utc)
        if now >= _as_utc(share.expires_at):
            record_audit_event(
                db,
                action="SHARE_ACCESS_DENIED",
                severity="warning",
                detail=f"Blocked access via expired share link ({share.token_prefix}...).",
                document_id=share.document_id,
                document_name=doc_name,
            )
            raise ShareAccessError(410, "This share link has expired.")

        if share.access_count >= share.max_accesses:
            record_audit_event(
                db,
                action="SHARE_ACCESS_DENIED",
                severity="warning",
                detail=f"Blocked access: share link ({share.token_prefix}...) reached access limit.",
                document_id=share.document_id,
                document_name=doc_name,
            )
            raise ShareAccessError(403, "This share link has reached its maximum access limit.")

        if share.password_protected:
            retry_after = _check_password_rate_limit(token_hash, client_ip)
            if retry_after is not None:
                record_audit_event(
                    db,
                    action="SHARE_RATE_LIMITED",
                    severity="warning",
                    detail=(
                        f"Rate-limited repeated failed password attempts on share link "
                        f"({share.token_prefix}...)."
                    ),
                    document_id=share.document_id,
                    document_name=doc_name,
                )
                raise ShareAccessError(
                    429,
                    f"Too many failed password attempts. Try again in {retry_after} seconds.",
                    headers={"Retry-After": str(retry_after)},
                )
            if not password or not share.password_hash or not verify_share_password(password, share.password_hash):
                _record_failed_password_attempt(token_hash, client_ip)
                record_audit_event(
                    db,
                    action="SHARE_ACCESS_DENIED",
                    severity="warning",
                    detail=f"Blocked access to share link ({share.token_prefix}...): invalid password.",
                    document_id=share.document_id,
                    document_name=doc_name,
                )
                raise ShareAccessError(401, "Invalid or missing password for this secure share link.")
            _clear_failed_password_attempts(token_hash, client_ip)

        # Enforce live independent verification + integrity check before consuming access
        try:
            record, target, safe_name, media_type = _resolve_verified_artifact(
                db, settings, share.document_id, share.artifact_variant
            )
        except ShareAccessError as exc:
            record_audit_event(
                db,
                action="SHARE_ACCESS_DENIED",
                severity="warning",
                detail=f"Blocked access via share link ({share.token_prefix}...): {exc.detail}",
                document_id=share.document_id,
                document_name=doc_name,
            )
            raise

        updated = (
            db.query(ShareLinkRecord)
            .filter(
                ShareLinkRecord.id == share.id,
                ShareLinkRecord.revoked == 0,
                ShareLinkRecord.access_count < ShareLinkRecord.max_accesses,
            )
            .update(
                {
                    ShareLinkRecord.access_count: ShareLinkRecord.access_count + 1,
                    ShareLinkRecord.last_accessed_at: now,
                },
                synchronize_session=False,
            )
        )
        db.commit()

        if updated != 1:
            record_audit_event(
                db,
                action="SHARE_ACCESS_DENIED",
                severity="warning",
                detail=f"Blocked concurrent access: share link ({share.token_prefix}...) reached access limit.",
                document_id=share.document_id,
                document_name=doc_name,
            )
            raise ShareAccessError(403, "This share link has reached its maximum access limit.")

        record_audit_event(
            db,
            action="SHARE_LINK_ACCESSED",
            severity="info",
            detail=(
                f"Authorized protected download via share link ({share.token_prefix}...) "
                f"[{share.artifact_variant}]."
            ),
            document_id=record.id,
            document_name=record.original_filename,
        )
        return target, safe_name, media_type
