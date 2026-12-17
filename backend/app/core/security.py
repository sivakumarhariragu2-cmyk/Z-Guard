import hashlib
import re
import uuid
from pathlib import Path

from fastapi import HTTPException, status


def compute_sha256_bytes(data: bytes) -> str:
    """Compute SHA-256 hex digest for raw file bytes."""
    return hashlib.sha256(data).hexdigest()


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
