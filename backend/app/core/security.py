import hashlib
import hmac
import re
import secrets
import uuid
from pathlib import Path

from fastapi import HTTPException, status


def compute_sha256_bytes(data: bytes) -> str:
    """Compute SHA-256 hex digest for raw file bytes."""
    return hashlib.sha256(data).hexdigest()


def generate_share_token() -> tuple[str, str, str]:
    """
    Generate a cryptographically random 256-bit share token and its SHA-256 hash.
    Returns (raw_token, token_hash, token_prefix).
    """
    raw_token = secrets.token_urlsafe(32)
    token_hash = compute_sha256_bytes(raw_token.encode("utf-8"))
    return raw_token, token_hash, raw_token[:8]


def hash_share_password(password: str) -> str:
    """Hash a share-link password using salted memory-hard scrypt (never stores plaintext)."""
    salt = secrets.token_bytes(16)
    n, r, p = 16384, 8, 1
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${dk.hex()}"


def verify_share_password(password: str, stored_hash: str) -> bool:
    """Verify a candidate password against a stored scrypt hash in constant time."""
    if not password or not stored_hash:
        return False
    try:
        algo, n_s, r_s, p_s, salt_hex, dk_hex = stored_hash.split("$")
        if algo != "scrypt":
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=32,
        )
        return hmac.compare_digest(derived, bytes.fromhex(dk_hex))
    except Exception:
        return False


def sanitize_filename(filename: str) -> str:
    """Strip directory components and unsafe characters from user-provided filename."""
    base = Path(filename).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._")
    return cleaned or f"document_{uuid.uuid4().hex[:8]}"


def validate_file_extension(filename: str, allowed_extensions: set[str]) -> str:
    """Validate and return lowercase file extension without leading dot."""
    suffix = Path(filename).suffix.lower().lstrip(".")
    if not suffix or suffix not in allowed_extensions:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '.{suffix or 'unknown'}'. Allowed: {', '.join(sorted(allowed_extensions))}",
        )
    return suffix


def build_safe_storage_path(storage_root: Path, document_id: str, extension: str) -> Path:
    """Generate a path-traversal-safe storage path outside any public directory."""
    safe_name = f"{document_id}.{extension}"
    target = (storage_root / safe_name).resolve()
    if storage_root.resolve() not in target.parents:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid storage path detected.",
        )
    return target
