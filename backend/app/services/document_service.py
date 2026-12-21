from dataclasses import asdict
from datetime import datetime, timezone
import json
import uuid
from pathlib import Path
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import (
    build_safe_storage_path,
    compute_sha256_bytes,
    sanitize_filename,
    validate_file_extension,
)
from app.models.document import (
    AuditLogRecord,
    DetectionRecord,
    DocumentRecord,
    ExtractionRecord,
    RedactionRecord,
    ShareLinkRecord,
    TranslatedArtifactRecord,
    VerificationRecord,
)
from app.schemas.document import (
    DetectionOut,
    DocumentOut,
    ExtractedPageOut,
    ExtractionOut,
    RedactionOut,
    ResidualIssueOut,
    ScanResponse,
    SummaryOut,
    TranslatedPageOut,
    TranslationOut,
    VerificationCheckOut,
    VerificationOut,
    VerificationStageOut,
)
from app.services.extraction.extractors import ExtractionError, extract_document
from app.services.extraction.language import detect_scripts
from app.services.ocr.sarvam_provider import SarvamDocumentAiProvider
from app.services.ocr.visual_lines import remap_corrected_ocr_lines
from app.services.protection.masking import MaskedPage, build_protected_pages
from app.services.protection.redactor import (
    RedactionError,
    _norm_alnum,
    redact_document_universal,
    render_translated_protected_pdf,
)
from app.services.protection.summarizer import summarize_protected_pages
from app.services.protection.translator import (
    AutoProtectedTranslationProvider,
    TranslationNotConfiguredError,
    UnsupportedLanguageError,
)
from app.services.reporting.reports import render_report_pdf
from app.services.scanner.detector import scan_page_text
from app.services.verification.verifier import (
    ResidualIssueDetail,
    verify_protected_document,
)


def to_document_out(record: DocumentRecord) -> DocumentOut:
    return DocumentOut(
        id=record.id,
        name=record.original_filename,
        extension=record.extension,
        mime_type=record.mime_type,
        size=record.size_bytes,
        sha256=record.sha256,
        stage=record.stage,
        uploaded_at=record.uploaded_at,
    )


def record_audit_event(
    db: Session,
    action: str,
    severity: str,
    detail: str,
    document_id: str | None = None,
    document_name: str | None = None,
) -> AuditLogRecord:
    evt = AuditLogRecord(
        id=f"evt-{uuid.uuid4().hex[:12]}",
        action=action,
        severity=severity,
        document_id=document_id,
        document_name=document_name,
        detail=detail,
    )
    db.add(evt)
    db.commit()
    db.refresh(evt)
    return evt


def ingest_document(
    db: Session,
    settings: Settings,
    filename: str,
    content_type: str | None,
    raw_bytes: bytes,
) -> tuple[DocumentRecord, bool]:
    """
    Validate file, compute SHA-256, check for exact duplicate, and store securely if new.
    Returns (DocumentRecord, is_duplicate).
    """
    if len(raw_bytes) == 0:
        raise ValueError("Empty (0-byte) files are not permitted.")
    if len(raw_bytes) > settings.max_upload_bytes:
        raise ValueError(
            f"File exceeds maximum allowed upload size of {settings.max_upload_mb} MB."
        )

    extension = validate_file_extension(filename, settings.allowed_extension_set)
    safe_name = sanitize_filename(filename)
    sha256 = compute_sha256_bytes(raw_bytes)

    existing = db.query(DocumentRecord).filter(DocumentRecord.sha256 == sha256).first()
    if existing:
        record_audit_event(
            db,
            action="DUPLICATE_DETECTED",
            severity="warning",
            detail=f"Exact SHA-256 match for '{safe_name}' against existing document '{existing.original_filename}'.",
            document_id=existing.id,
            document_name=existing.original_filename,
        )
        return existing, True

    doc_id = f"doc-{uuid.uuid4().hex[:12]}"
    storage_path = build_safe_storage_path(settings.resolved_storage_path, doc_id, extension)
    storage_path.write_bytes(raw_bytes)

    record = DocumentRecord(
        id=doc_id,
        original_filename=safe_name,
        safe_filename=storage_path.name,
        extension=extension,
        mime_type=content_type or "application/octet-stream",
        size_bytes=len(raw_bytes),
        sha256=sha256,
        storage_path=str(storage_path),
        stage="duplicate_checked",
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    record_audit_event(
        db,
        action="DOCUMENT_INGESTED",
        severity="success",
        detail=f"Ingested '{safe_name}' ({len(raw_bytes)} bytes), SHA-256 {sha256[:12]}...",
        document_id=record.id,
        document_name=record.original_filename,
    )
    return record, False


def delete_document_by_id(db: Session, document_id: str) -> bool:
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        return False

    path = Path(record.storage_path)
    if path.exists() and path.is_file():
        path.unlink()

    name = record.original_filename
    red_record = (
        db.query(RedactionRecord).filter(RedactionRecord.document_id == document_id).first()
    )
    if red_record:
        red_path = Path(red_record.output_path)
        if red_path.exists() and red_path.is_file():
            red_path.unlink()
        db.delete(red_record)
    db.query(VerificationRecord).filter(VerificationRecord.document_id == document_id).delete()
    db.query(ShareLinkRecord).filter(ShareLinkRecord.document_id == document_id).delete()
    tr_art = (
        db.query(TranslatedArtifactRecord)
        .filter(TranslatedArtifactRecord.document_id == document_id)
        .first()
    )
    if tr_art:
        if tr_art.output_path and Path(tr_art.output_path).exists():
            Path(tr_art.output_path).unlink()
        db.delete(tr_art)
    db.query(DetectionRecord).filter(DetectionRecord.document_id == document_id).delete()
    db.query(ExtractionRecord).filter(ExtractionRecord.document_id == document_id).delete()
    db.delete(record)
    db.commit()

    record_audit_event(
        db,
        action="DOCUMENT_DELETED",
        severity="info",
        detail=f"Deleted '{name}' and removed stored file.",
        document_id=document_id,
        document_name=name,
    )
    return True


def clear_all_documents(db: Session) -> int:
    records = db.query(DocumentRecord).all()
    count = len(records)
    for record in records:
        path = Path(record.storage_path)
        if path.exists() and path.is_file():
            path.unlink()
        db.delete(record)
    for red in db.query(RedactionRecord).all():
        red_path = Path(red.output_path)
        if red_path.exists() and red_path.is_file():
            red_path.unlink()
        db.delete(red)
    for tr_art in db.query(TranslatedArtifactRecord).all():
        if tr_art.output_path and Path(tr_art.output_path).exists():
            Path(tr_art.output_path).unlink()
        db.delete(tr_art)
    db.query(VerificationRecord).delete()
    db.query(ShareLinkRecord).delete()
    db.query(DetectionRecord).delete()
    db.query(ExtractionRecord).delete()
    db.commit()

    record_audit_event(
        db,
        action="WORKSPACE_CLEARED",
        severity="warning",
        detail=f"Cleared {count} document(s) from backend workspace.",
    )
    return count


def _extraction_record_to_out(
    ext_record: ExtractionRecord, reused_cached: bool = False
) -> ExtractionOut:
    data = json.loads(ext_record.payload_json)
    return ExtractionOut(
        document_id=ext_record.document_id,
        method=data["method"],
        total_pages=data["total_pages"],
        full_text=data["full_text"],
        pages=[ExtractedPageOut(**p) for p in data["pages"]],
        scripts_detected=data["scripts_detected"],
        needs_review=bool(ext_record.needs_review),
        warnings=data["warnings"],
        provider_used=data.get("provider_used", "local"),
        fallback_used=bool(data.get("fallback_used", False)),
        fallback_reason=data.get("fallback_reason"),
        reused_cached=reused_cached,
        extraction_duration_ms=data.get("extraction_duration_ms"),
        extracted_at=ext_record.extracted_at,
    )


def get_document_extraction(db: Session, document_id: str) -> ExtractionOut | None:
    ext_record = (
        db.query(ExtractionRecord).filter(ExtractionRecord.document_id == document_id).first()
    )
    if not ext_record:
        return None
    return _extraction_record_to_out(ext_record)


def run_document_extraction(
    db: Session,
    document_id: str,
    use_cloud_ocr: bool = False,
    cloud_consent: bool = False,
    content_type: str = "mixed",
    language: str = "en-IN",
    force: bool = False,
    settings: Settings | None = None,
    sarvam_provider: SarvamDocumentAiProvider | None = None,
) -> ExtractionOut:
    if use_cloud_ocr and not cloud_consent:
        raise ValueError(
            "Explicit user consent is required before sending documents to Sarvam Cloud OCR."
        )

    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise FileNotFoundError("Document not found.")

    path = Path(record.storage_path)
    if not path.exists():
        raise FileNotFoundError("Stored document file is missing.")

    requested_sig = {
        "use_cloud_ocr": bool(use_cloud_ocr),
        "content_type": content_type,
        "language": language,
    }
    existing = (
        db.query(ExtractionRecord).filter(ExtractionRecord.document_id == record.id).first()
    )
    if existing and not force:
        try:
            existing_data = json.loads(existing.payload_json)
        except ValueError:
            existing_data = {}
        if (
            existing_data.get("extraction_signature") == requested_sig
            and not existing_data.get("fallback_used")
            and str(existing_data.get("full_text", "")).strip()
        ):
            return _extraction_record_to_out(existing, reused_cached=True)

    provider = sarvam_provider or (
        SarvamDocumentAiProvider(settings=settings) if settings is not None else None
    )

    try:
        result = extract_document(
            path=path,
            extension=record.extension,
            document_id=record.id,
            use_cloud_ocr=use_cloud_ocr,
            cloud_consent=cloud_consent,
            content_type=content_type,
            language=language,
            sarvam_provider=provider,
        )
    except ExtractionError as exc:
        record_audit_event(
            db,
            action="EXTRACTION_FAILED",
            severity="error",
            detail=f"Extraction failed for '{record.original_filename}': {exc}",
            document_id=record.id,
            document_name=record.original_filename,
        )
        raise

    payload = {
        "method": result.method,
        "total_pages": result.total_pages,
        "full_text": result.full_text,
        "pages": [asdict(p) for p in result.pages],
        "scripts_detected": result.scripts_detected,
        "warnings": result.warnings,
        "provider_used": result.provider_used,
        "fallback_used": result.fallback_used,
        "fallback_reason": result.fallback_reason,
        "cloud_consent_given": result.cloud_consent_given,
        "extraction_duration_ms": result.extraction_duration_ms,
        "extraction_signature": requested_sig,
    }

    now = datetime.now(timezone.utc)
    if existing:
        existing.method = result.method
        existing.total_pages = result.total_pages
        existing.needs_review = 1 if result.needs_review else 0
        existing.payload_json = json.dumps(payload)
        existing.extracted_at = now
        ext_record = existing
        # Fresh extraction invalidates prior detections, redactions, and verifications
        db.query(VerificationRecord).filter(VerificationRecord.document_id == record.id).delete()
        old_red = (
            db.query(RedactionRecord).filter(RedactionRecord.document_id == record.id).first()
        )
        if old_red:
            if old_red.output_path and Path(old_red.output_path).exists():
                Path(old_red.output_path).unlink()
            db.delete(old_red)
        old_tr = (
            db.query(TranslatedArtifactRecord)
            .filter(TranslatedArtifactRecord.document_id == record.id)
            .first()
        )
        if old_tr:
            if old_tr.output_path and Path(old_tr.output_path).exists():
                Path(old_tr.output_path).unlink()
            db.delete(old_tr)
        db.query(DetectionRecord).filter(DetectionRecord.document_id == record.id).delete()
    else:
        ext_record = ExtractionRecord(
            document_id=record.id,
            method=result.method,
            total_pages=result.total_pages,
            needs_review=1 if result.needs_review else 0,
            payload_json=json.dumps(payload),
            extracted_at=now,
        )
        db.add(ext_record)

    record.stage = "extracted"
    db.commit()
    db.refresh(ext_record)

    fallback_note = f", fallback_used={result.fallback_used}" if use_cloud_ocr else ""
    record_audit_event(
        db,
        action="DOCUMENT_EXTRACTED",
        severity="warning" if (result.needs_review or result.fallback_used) else "success",
        detail=(
            f"Extracted '{record.original_filename}' via {result.method} / {result.provider_used} "
            f"({result.total_pages} page(s), needs_review={result.needs_review}{fallback_note})."
        ),
        document_id=record.id,
        document_name=record.original_filename,
    )
    return _extraction_record_to_out(ext_record)


def update_extracted_page_service(
    db: Session,
    document_id: str,
    page_number: int,
    text: str | None = None,
    confirm_reviewed: bool = True,
) -> ExtractionOut:
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise FileNotFoundError("Document not found.")

    ext_record = (
        db.query(ExtractionRecord).filter(ExtractionRecord.document_id == document_id).first()
    )
    if not ext_record:
        raise ValueError("Document must be extracted before reviewing or editing OCR text.")

    data = json.loads(ext_record.payload_json)
    pages = data.get("pages", [])
    target_page = next((p for p in pages if int(p.get("page_number", 0)) == page_number), None)
    if target_page is None:
        raise FileNotFoundError(f"Page {page_number} not found in extraction results.")

    text_edited = text is not None and text != target_page.get("text")
    has_unmapped = False
    if text is not None:
        if target_page.get("original_text") is None:
            target_page["original_text"] = target_page.get("text", "")
        if target_page.get("original_ocr_lines") is None:
            target_page["original_ocr_lines"] = list(target_page.get("ocr_lines", []))

        target_page["text"] = text
        target_page["scripts"] = detect_scripts(text)

        orig_lines = target_page.get("original_ocr_lines") or target_page.get("ocr_lines") or []
        if target_page.get("source") in {"ocr", "hybrid"} and orig_lines:
            remapped_lines, has_unmapped = remap_corrected_ocr_lines(orig_lines, text)
            target_page["ocr_lines"] = remapped_lines
            target_page["has_missing_bbox"] = bool(
                has_unmapped or any(ln.get("bbox") is None for ln in remapped_lines)
            )
            if has_unmapped:
                warnings = list(target_page.get("warnings") or [])
                msg = (
                    "Corrected text includes line(s) that could not be matched to a visual region; "
                    "verify bounding box coverage before finalizing protection."
                )
                if msg not in warnings:
                    warnings.append(msg)
                target_page["warnings"] = warnings

    target_page["ocr_reviewed"] = bool(confirm_reviewed) and not has_unmapped
    if confirm_reviewed and not has_unmapped:
        target_page["needs_review"] = False
    elif has_unmapped:
        target_page["needs_review"] = True

    if len(pages) > 1 or data.get("method") == "hybrid" or any(p.get("source") == "digital" for p in pages):
        data["full_text"] = "\n\n".join(
            f"--- Page {p.get('page_number')} ---\n{p.get('text', '')}"
            for p in pages
            if str(p.get("text", "")).strip()
        )
    else:
        data["full_text"] = pages[0].get("text", "") if pages else ""

    all_scripts = sorted(
        {s for p in pages for s in p.get("scripts", []) if s != "Unknown"}
    ) or ["Unknown"]
    data["scripts_detected"] = all_scripts

    any_needs_review = any(bool(p.get("needs_review")) for p in pages)
    ext_record.needs_review = 1 if any_needs_review else 0
    ext_record.payload_json = json.dumps(data)

    # Invalidate ALL stale downstream artifacts when OCR text changes so cached outputs cannot be reused
    if text_edited:
        db.query(VerificationRecord).filter(VerificationRecord.document_id == document_id).delete()
        old_red = (
            db.query(RedactionRecord).filter(RedactionRecord.document_id == document_id).first()
        )
        if old_red:
            if old_red.output_path and Path(old_red.output_path).exists():
                Path(old_red.output_path).unlink()
            db.delete(old_red)
        old_tr = (
            db.query(TranslatedArtifactRecord)
            .filter(TranslatedArtifactRecord.document_id == document_id)
            .first()
        )
        if old_tr:
            if old_tr.output_path and Path(old_tr.output_path).exists():
                Path(old_tr.output_path).unlink()
            db.delete(old_tr)

    db.commit()
    db.refresh(ext_record)

    record_audit_event(
        db,
        action="OCR_TEXT_CORRECTED" if text_edited else "OCR_REVIEW_CONFIRMED",
        severity="info",
        detail=(
            f"Operator {'corrected OCR text and confirmed review' if text_edited else 'confirmed OCR review'} "
            f"on page {page_number} of '{record.original_filename}'."
        ),
        document_id=record.id,
        document_name=record.original_filename,
    )
    return _extraction_record_to_out(ext_record)


def _parse_detection_manual_bbox(det: DetectionRecord) -> list[float] | None:
    raw = getattr(det, "manual_bbox_json", None)
    if not raw:
        return None
    try:
        vals = json.loads(raw)
        if isinstance(vals, list) and len(vals) == 4:
            nums = [float(v) for v in vals]
            if nums[2] > nums[0] and nums[3] > nums[1] and nums[0] >= 0 and nums[1] >= 0:
                return nums
    except Exception:
        return None
    return None


def _detection_to_out(
    det: DetectionRecord, ext_pages: list[dict] | None = None
) -> DetectionOut:
    manual_bbox = _parse_detection_manual_bbox(det)
    visual_bbox = manual_bbox
    if visual_bbox is None and ext_pages:
        visual_bbox = _lookup_ocr_bbox(ext_pages, det.page_number, det.raw_value or "")
    return DetectionOut(
        id=det.id,
        document_id=det.document_id,
        category=det.category,
        label=det.label,
        value_preview=det.value_masked,
        page_number=det.page_number,
        start_offset=det.start_offset,
        end_offset=det.end_offset,
        location=det.location,
        confidence=det.confidence,
        risk_level=det.risk_level,
        detection_method=det.detection_method,
        needs_review=bool(det.needs_review),
        status=det.status,
        edited_replacement=det.edited_replacement,
        rejection_reason=det.rejection_reason,
        manual_bbox=manual_bbox,
        visual_bbox=visual_bbox,
        has_visual_bbox=visual_bbox is not None,
    )


def _load_ext_pages(db: Session, document_id: str) -> list[dict]:
    ext_record = (
        db.query(ExtractionRecord).filter(ExtractionRecord.document_id == document_id).first()
    )
    if not ext_record:
        return []
    try:
        return json.loads(ext_record.payload_json).get("pages", [])
    except Exception:
        return []


def get_document_scan(db: Session, document_id: str) -> ScanResponse | None:
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        return None
    detections = (
        db.query(DetectionRecord)
        .filter(DetectionRecord.document_id == document_id)
        .order_by(DetectionRecord.page_number.asc(), DetectionRecord.start_offset.asc())
        .all()
    )
    ext_pages = _load_ext_pages(db, document_id)
    out = [_detection_to_out(d, ext_pages) for d in detections]
    return ScanResponse(
        document_id=document_id,
        total_detections=len(out),
        needs_review_count=sum(1 for d in out if d.needs_review),
        detections=out,
    )


def run_document_scan(
    db: Session,
    document_id: str,
    categories: list[str] | None = None,
    min_confidence: float = 0.0,
) -> ScanResponse:
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise FileNotFoundError("Document not found.")

    ext_record = (
        db.query(ExtractionRecord).filter(ExtractionRecord.document_id == document_id).first()
    )
    if not ext_record:
        raise ValueError("Document must be extracted before running Privacy Scanner.")

    ext_data = json.loads(ext_record.payload_json)
    enabled = set(categories) if categories else None

    # Replace prior scan detections and invalidate downstream artifacts
    db.query(VerificationRecord).filter(VerificationRecord.document_id == document_id).delete()
    old_red = db.query(RedactionRecord).filter(RedactionRecord.document_id == document_id).first()
    if old_red:
        if old_red.output_path and Path(old_red.output_path).exists():
            Path(old_red.output_path).unlink()
        db.delete(old_red)
    tr_art = (
        db.query(TranslatedArtifactRecord)
        .filter(TranslatedArtifactRecord.document_id == document_id)
        .first()
    )
    if tr_art:
        if tr_art.output_path and Path(tr_art.output_path).exists():
            Path(tr_art.output_path).unlink()
        db.delete(tr_art)
    db.query(DetectionRecord).filter(DetectionRecord.document_id == document_id).delete()

    created: list[DetectionRecord] = []
    for page in ext_data.get("pages", []):
        page_text = page.get("text", "")
        page_num = int(page.get("page_number", 1))
        page_matches = scan_page_text(
            text=page_text,
            page_number=page_num,
            enabled_categories=enabled,
            min_confidence=min_confidence,
        )
        for m in page_matches:
            det = DetectionRecord(
                id=f"det-{uuid.uuid4().hex[:12]}",
                document_id=document_id,
                category=m.category,
                label=m.label,
                value_masked=m.value_masked,
                raw_value=m.raw_value,
                page_number=m.page_number,
                start_offset=m.start_offset,
                end_offset=m.end_offset,
                location=m.location,
                confidence=m.confidence,
                risk_level=m.risk_level,
                detection_method=m.detection_method,
                needs_review=1 if m.needs_review else 0,
                status="pending",
            )
            db.add(det)
            created.append(det)

    record.stage = "scanned"
    db.commit()

    ext_pages = ext_data.get("pages", [])
    out = [_detection_to_out(d, ext_pages) for d in created]
    needs_review_count = sum(1 for d in out if d.needs_review)

    # Note: Never log raw sensitive values in audit logs
    record_audit_event(
        db,
        action="PRIVACY_SCAN_COMPLETED",
        severity="warning" if needs_review_count > 0 else "success",
        detail=(
            f"Privacy scan completed for '{record.original_filename}': "
            f"{len(out)} detection(s), {needs_review_count} flagged for manual review."
        ),
        document_id=record.id,
        document_name=record.original_filename,
    )

    return ScanResponse(
        document_id=document_id,
        total_detections=len(out),
        needs_review_count=needs_review_count,
        detections=out,
    )


def review_detection(
    db: Session,
    document_id: str,
    detection_id: str,
    status_value: str,
    edited_replacement: str | None = None,
    rejection_reason: str | None = None,
    needs_review: bool | None = None,
    manual_bbox: list[float] | None = None,
) -> DetectionOut:
    if status_value not in {"pending", "approved", "rejected", "edited"}:
        raise ValueError("Invalid review status.")

    det = (
        db.query(DetectionRecord)
        .filter(DetectionRecord.id == detection_id, DetectionRecord.document_id == document_id)
        .first()
    )
    if not det:
        raise FileNotFoundError("Detection not found.")

    if manual_bbox is not None:
        if len(manual_bbox) != 4:
            raise ValueError("manual_bbox must contain exactly 4 coordinates [x0, y0, x1, y1].")
        coords = [float(v) for v in manual_bbox]
        if coords[0] < 0 or coords[1] < 0 or coords[2] <= coords[0] or coords[3] <= coords[1]:
            raise ValueError("manual_bbox coordinates must satisfy 0 <= x0 < x1 and 0 <= y0 < y1.")
        det.manual_bbox_json = json.dumps(coords)

    det.status = status_value
    if edited_replacement is not None:
        det.edited_replacement = edited_replacement
    if status_value == "rejected":
        if rejection_reason is not None:
            det.rejection_reason = rejection_reason.strip() or None
    else:
        det.rejection_reason = None
    if needs_review is not None:
        det.needs_review = 1 if needs_review else 0
    elif status_value in {"approved", "rejected", "edited"}:
        det.needs_review = 0

    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if record and record.stage == "scanned":
        record.stage = "reviewed"

    # Changing detection review status invalidates prior verification records for both artifacts
    db.query(VerificationRecord).filter(VerificationRecord.document_id == document_id).delete()
    tr_art = (
        db.query(TranslatedArtifactRecord)
        .filter(TranslatedArtifactRecord.document_id == document_id)
        .first()
    )
    if tr_art:
        tr_art.verification_status = "Verification Pending"
        tr_art.checks_json = None
        tr_art.failure_reasons_json = None
        tr_art.residual_issues_json = None
        tr_art.stage_timings_json = None
        tr_art.verified_at = None
    if record and record.stage == "verified":
        record.stage = "reviewed"

    db.commit()
    db.refresh(det)

    record_audit_event(
        db,
        action="DETECTION_REVIEWED",
        severity="info",
        detail=f"Detection {det.id} ({det.category}) marked '{det.status}'.",
        document_id=document_id,
        document_name=record.original_filename if record else None,
    )
    return _detection_to_out(det, _load_ext_pages(db, document_id))


_translation_provider = AutoProtectedTranslationProvider()


def _load_protected_pages(
    db: Session,
    document_id: str,
    mask_before_processing: bool,
    strict_placeholders: bool = False,
    include_rejected: bool = False,
):
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise FileNotFoundError("Document not found.")

    ext_record = (
        db.query(ExtractionRecord).filter(ExtractionRecord.document_id == document_id).first()
    )
    if not ext_record:
        raise ValueError("Document must be extracted before translation or summarization.")

    ext_data = json.loads(ext_record.payload_json)
    detections = (
        db.query(DetectionRecord).filter(DetectionRecord.document_id == document_id).all()
    )

    if mask_before_processing:
        masked_pages, _ = build_protected_pages(
            ext_data.get("pages", []),
            detections,
            include_pending=True,
            strict_placeholders=strict_placeholders,
            include_rejected=include_rejected,
        )
    else:
        # Even when user toggles masking off for local-only mode, approved/edited detections remain masked
        masked_pages, _ = build_protected_pages(
            ext_data.get("pages", []),
            detections,
            include_pending=False,
            strict_placeholders=strict_placeholders,
            include_rejected=include_rejected,
        )
    return record, masked_pages, detections


def _defense_in_depth_mask_external_pages(
    masked_pages: list[MaskedPage],
    detections: list[DetectionRecord],
) -> list[MaskedPage]:
    """
    Ensure zero un-scanned, rejected, or residual PII ever reaches an external translation
    provider, even if /scan was skipped or OCR text was manually edited after scanning.
    """
    hardened: list[MaskedPage] = []
    for mp in masked_pages:
        text = mp.text
        extra_replacements = 0
        matches = sorted(
            scan_page_text(text, page_number=mp.page_number),
            key=lambda m: m.start_offset,
            reverse=True,
        )
        for m in matches:
            token = f"[REDACTED_{m.category.upper()}]"
            if 0 <= m.start_offset < m.end_offset <= len(text):
                text = f"{text[:m.start_offset]}{token}{text[m.end_offset:]}"
                extra_replacements += 1
        hardened.append(
            MaskedPage(
                page_number=mp.page_number,
                text=text,
                replacements_applied=mp.replacements_applied + extra_replacements,
            )
        )
    return hardened


def translate_document_service(
    db: Session,
    document_id: str,
    target_language: str,
    mask_before_processing: bool = True,
) -> TranslationOut:
    # Never send unmasked sensitive values or custom edited values to external fallback providers
    external_active = _translation_provider.uses_external_fallback()
    effective_masking = True if external_active else mask_before_processing
    record, masked_pages, detections = _load_protected_pages(
        db,
        document_id,
        effective_masking,
        strict_placeholders=external_active,
        include_rejected=external_active,
    )
    if external_active:
        masked_pages = _defense_in_depth_mask_external_pages(masked_pages, detections)
    result = _translation_provider.translate_pages(masked_pages, target_language)

    # Persist translated masked text and invalidate any prior translated artifact verification
    existing_tr = (
        db.query(TranslatedArtifactRecord)
        .filter(TranslatedArtifactRecord.document_id == document_id)
        .first()
    )
    if existing_tr:
        if existing_tr.output_path and Path(existing_tr.output_path).exists():
            Path(existing_tr.output_path).unlink()
        existing_tr.target_language = result.target_language
        existing_tr.target_language_name = result.target_language_name
        existing_tr.translated_text = result.full_translated_text
        existing_tr.placeholders_preserved = result.placeholders_preserved
        existing_tr.output_path = None
        existing_tr.output_filename = None
        existing_tr.verification_status = "Verification Pending"
        existing_tr.protected_sha256 = None
        existing_tr.checks_json = None
        existing_tr.failure_reasons_json = None
        existing_tr.residual_issues_json = None
        existing_tr.stage_timings_json = None
        existing_tr.verified_at = None
    else:
        db.add(
            TranslatedArtifactRecord(
                id=f"tr-{uuid.uuid4().hex[:12]}",
                document_id=document_id,
                target_language=result.target_language,
                target_language_name=result.target_language_name,
                translated_text=result.full_translated_text,
                placeholders_preserved=result.placeholders_preserved,
            )
        )
    db.commit()

    record_audit_event(
        db,
        action="DOCUMENT_TRANSLATED",
        severity="info",
        detail=(
            f"Translated '{record.original_filename}' to {result.target_language_name} "
            f"via {result.provider} ({result.placeholders_preserved} placeholder(s) preserved)."
        ),
        document_id=record.id,
        document_name=record.original_filename,
    )

    return TranslationOut(
        document_id=document_id,
        provider=result.provider,
        source_scripts=result.source_scripts,
        target_language=result.target_language,
        target_language_name=result.target_language_name,
        pages=[
            TranslatedPageOut(
                page_number=p.page_number,
                translated_text=p.translated_text,
                placeholders_preserved=p.placeholders_preserved,
            )
            for p in result.pages
        ],
        full_translated_text=result.full_translated_text,
        placeholders_preserved=result.placeholders_preserved,
        limitation_note=result.limitation_note,
    )


def summarize_document_service(
    db: Session,
    document_id: str,
    mask_before_processing: bool = True,
) -> SummaryOut:
    record, masked_pages, detections = _load_protected_pages(
        db, document_id, mask_before_processing
    )
    summary = summarize_protected_pages(masked_pages, detections)

    record_audit_event(
        db,
        action="DOCUMENT_SUMMARIZED",
        severity="info",
        detail=(
            f"Generated summary for '{record.original_filename}' "
            f"({summary.placeholders_preserved} placeholder(s) preserved)."
        ),
        document_id=record.id,
        document_name=record.original_filename,
    )

    return SummaryOut(
        document_id=document_id,
        short_summary=summary.short_summary,
        detailed_summary=summary.detailed_summary,
        important_points=summary.important_points,
        key_dates_and_entities=summary.key_dates_and_entities,
        confidentiality_warnings=summary.confidentiality_warnings,
        placeholders_preserved=summary.placeholders_preserved,
    )


def redact_document_service(
    db: Session,
    settings: Settings,
    document_id: str,
    strip_metadata: bool = True,
    variant: str = "original",
) -> RedactionOut:
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise FileNotFoundError("Document not found.")

    if variant == "translated":
        tr_art = (
            db.query(TranslatedArtifactRecord)
            .filter(TranslatedArtifactRecord.document_id == document_id)
            .first()
        )
        if not tr_art:
            raise RedactionError(
                "Document must be translated before generating a translated protected artifact."
            )

        detections = (
            db.query(DetectionRecord).filter(DetectionRecord.document_id == document_id).all()
        )
        # Ensure zero raw sensitive values from approved/edited/pending detections remain in translated text
        protected_text = tr_art.translated_text
        removed_count = tr_art.placeholders_preserved
        for det in detections:
            if det.status != "rejected" and det.raw_value and det.raw_value in protected_text:
                protected_text = protected_text.replace(
                    det.raw_value, f"[REDACTED_{det.category.upper()}]"
                )
                removed_count += 1

        output_path, output_filename = render_translated_protected_pdf(
            translated_text=protected_text,
            storage_root=settings.resolved_storage_path,
            document_id=record.id,
            strip_metadata=strip_metadata,
            detections=detections,
        )

        import pymupdf

        with pymupdf.open(str(output_path)) as tpdf:
            page_nums = list(range(1, tpdf.page_count + 1))

        if tr_art.output_path and Path(tr_art.output_path).exists():
            Path(tr_art.output_path).unlink()

        tr_art.output_path = str(output_path)
        tr_art.output_filename = output_filename
        tr_art.verification_status = "Verification Pending"
        tr_art.protected_sha256 = None
        tr_art.checks_json = None
        tr_art.failure_reasons_json = None
        tr_art.verified_at = None
        db.commit()
        db.refresh(tr_art)

        record_audit_event(
            db,
            action="TRANSLATED_DOCUMENT_REDACTED",
            severity="success",
            detail=(
                f"Generated Translated & Redacted Document (PDF) for '{record.original_filename}' "
                f"({tr_art.target_language_name}). Verification pending."
            ),
            document_id=record.id,
            document_name=record.original_filename,
        )

        return RedactionOut(
            id=tr_art.id,
            document_id=record.id,
            output_filename=tr_art.output_filename,
            redacted_regions_count=removed_count,
            pages_redacted=page_nums,
            metadata_stripped=strip_metadata,
            verified=False,
            verification_status="Verification Pending",
            created_at=tr_art.created_at,
        )

    detections = (
        db.query(DetectionRecord).filter(DetectionRecord.document_id == document_id).all()
    )
    ext_record = (
        db.query(ExtractionRecord).filter(ExtractionRecord.document_id == document_id).first()
    )
    ext_pages = json.loads(ext_record.payload_json).get("pages", []) if ext_record else []

    result = redact_document_universal(
        source_path=Path(record.storage_path),
        storage_root=settings.resolved_storage_path,
        document_id=record.id,
        extension=record.extension,
        detections=detections,
        extraction_pages=ext_pages,
        strip_metadata=strip_metadata,
    )

    existing = (
        db.query(RedactionRecord).filter(RedactionRecord.document_id == document_id).first()
    )
    if existing:
        old_path = Path(existing.output_path)
        if old_path.exists() and old_path.is_file():
            old_path.unlink()
        existing.output_path = str(result.output_path)
        existing.output_filename = result.output_filename
        existing.redacted_regions_count = result.redacted_regions_count
        existing.pages_redacted_json = json.dumps(result.pages_redacted)
        existing.metadata_stripped = 1 if result.metadata_stripped else 0
        existing.created_at = datetime.now(timezone.utc)
        red_rec = existing
    else:
        red_rec = RedactionRecord(
            id=f"red-{uuid.uuid4().hex[:12]}",
            document_id=document_id,
            output_path=str(result.output_path),
            output_filename=result.output_filename,
            redacted_regions_count=result.redacted_regions_count,
            pages_redacted_json=json.dumps(result.pages_redacted),
            metadata_stripped=1 if result.metadata_stripped else 0,
        )
        db.add(red_rec)

    # Invalidate only original-artifact prior verification when a new original redaction is generated
    db.query(VerificationRecord).filter(VerificationRecord.document_id == document_id).delete()

    record.stage = "redacted"
    db.commit()
    db.refresh(red_rec)

    record_audit_event(
        db,
        action="DOCUMENT_REDACTED",
        severity="success",
        detail=(
            f"Redacted '{record.original_filename}' ({result.redacted_regions_count} region(s) "
            f"across {len(result.pages_redacted)} page(s)). Verification pending."
        ),
        document_id=record.id,
        document_name=record.original_filename,
    )

    return RedactionOut(
        id=red_rec.id,
        document_id=red_rec.document_id,
        output_filename=red_rec.output_filename,
        redacted_regions_count=red_rec.redacted_regions_count,
        pages_redacted=json.loads(red_rec.pages_redacted_json),
        metadata_stripped=bool(red_rec.metadata_stripped),
        verified=False,
        verification_status="Verification Pending",
        created_at=red_rec.created_at,
    )


def get_redacted_file_for_download(
    db: Session, settings: Settings, document_id: str, variant: str = "original"
) -> tuple[Path, str, str]:
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise FileNotFoundError("Document not found.")

    if variant == "translated":
        tr_art = (
            db.query(TranslatedArtifactRecord)
            .filter(TranslatedArtifactRecord.document_id == document_id)
            .first()
        )
        if not tr_art or not tr_art.output_path or not tr_art.output_filename:
            raise FileNotFoundError("No translated protected artifact has been generated.")

        ver_out = get_document_verification(db, document_id, variant="translated")
        if ver_out is None or ver_out.status != "Verified":
            status_label = ver_out.status if ver_out else "Verification Pending"
            raise PermissionError(
                f"Protected download blocked: translated artifact verification status is '{status_label}'."
            )

        target = Path(tr_art.output_path).resolve()
        storage_root = settings.resolved_storage_path.resolve()
        if storage_root not in target.parents or not target.exists():
            raise FileNotFoundError("Translated protected artifact is missing or invalid.")

        record_audit_event(
            db,
            action="PROTECTED_FILE_DOWNLOADED",
            severity="info",
            detail=f"Downloaded verified translated protected artifact '{tr_art.output_filename}'.",
            document_id=record.id,
            document_name=record.original_filename,
        )
        return target, tr_art.output_filename, "application/pdf"

    red_rec = (
        db.query(RedactionRecord).filter(RedactionRecord.document_id == document_id).first()
    )
    if not red_rec:
        raise FileNotFoundError("No redacted artifact has been generated for this document.")

    # Enforce independent verification gate before allowing protected download
    ver_out = get_document_verification(db, document_id, variant="original")
    if ver_out is None or ver_out.status != "Verified":
        status_label = ver_out.status if ver_out else "Verification Pending"
        raise PermissionError(
            f"Protected download blocked: document verification status is '{status_label}'."
        )

    target = Path(red_rec.output_path).resolve()
    storage_root = settings.resolved_storage_path.resolve()
    if storage_root not in target.parents or not target.exists():
        raise FileNotFoundError("Redacted artifact file is missing or invalid.")

    ext = target.suffix.lower().lstrip(".")
    mime_map = {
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
    media_type = mime_map.get(ext, "application/octet-stream")

    record_audit_event(
        db,
        action="PROTECTED_FILE_DOWNLOADED",
        severity="info",
        detail=f"Downloaded verified protected artifact '{red_rec.output_filename}'.",
        document_id=record.id,
        document_name=record.original_filename,
    )
    return target, red_rec.output_filename, media_type


def _lookup_ocr_bbox(ext_pages: list[dict], page_number: int, target_val: str) -> list[float] | None:
    if not target_val or not ext_pages:
        return None
    needle = target_val.strip().lower()
    needle_norm = _norm_alnum(target_val)
    for page in ext_pages:
        if int(page.get("page_number", 1)) != page_number:
            continue
        for line in page.get("ocr_lines", []) or []:
            raw_ltext = str(line.get("text", "") or "")
            ltext = raw_ltext.lower()
            bbox = line.get("bbox")
            if not raw_ltext or not isinstance(bbox, list) or len(bbox) < 4:
                continue
            matched = needle in ltext or (
                needle_norm and len(needle_norm) >= 3 and needle_norm in _norm_alnum(raw_ltext)
            )
            if matched:
                if all(isinstance(v, (int, float)) for v in bbox[:4]):
                    return [float(v) for v in bbox[:4]]
                if all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in bbox):
                    xs = [float(p[0]) for p in bbox]
                    ys = [float(p[1]) for p in bbox]
                    return [min(xs), min(ys), max(xs), max(ys)]
    return None


def get_document_page_preview(db: Session, document_id: str, page_number: int) -> bytes:
    """Render a workspace PNG preview of the source page/image for manual redaction box selection."""
    import io
    from PIL import Image, ImageOps
    import pymupdf

    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise FileNotFoundError("Document not found.")
    source = Path(record.storage_path)
    if not source.exists():
        raise FileNotFoundError("Source document file is missing.")
    ext = record.extension.lower().lstrip(".")
    if ext in {"png", "jpg", "jpeg"}:
        with Image.open(source) as img:
            oriented = ImageOps.exif_transpose(img).convert("RGB")
            buf = io.BytesIO()
            oriented.save(buf, format="PNG")
            return buf.getvalue()
    if ext == "pdf":
        with pymupdf.open(str(source)) as pdf:
            idx = max(0, min(page_number - 1, pdf.page_count - 1))
            if pdf.page_count == 0:
                raise ValueError("PDF contains no pages.")
            pix = pdf.load_page(idx).get_pixmap(dpi=150)
            return pix.tobytes("png")
    raise ValueError(f"Visual preview is not applicable for '.{ext}' files.")


def _resolve_and_serialize_residual_issues(
    db: Session,
    document_id: str,
    detections: list[DetectionRecord],
    ext_pages: list[dict],
    raw_issues: list[ResidualIssueDetail],
    artifact_variant: str,
) -> list[dict]:
    """
    Map every verification residual finding to an existing or newly created DetectionRecord
    without ever storing unmasked sensitive secrets in the serialized residual issue JSON.
    Never creates duplicate pending detections for already-reviewed (approved/edited/rejected) findings.
    """
    serialized: list[dict] = []
    for issue in raw_issues:
        det_id = issue.detection_id
        matched_det: DetectionRecord | None = None
        if det_id:
            matched_det = next((d for d in detections if d.id == det_id), None)
        if matched_det is None and issue.raw_value:
            raw_clean = issue.raw_value.strip()
            raw_norm = _norm_alnum(raw_clean)
            for d in detections:
                d_raw = (d.raw_value or "").strip()
                if d.page_number != issue.page_number or d.category != issue.category:
                    continue
                d_norm = _norm_alnum(d_raw)
                if d_raw == raw_clean or (
                    raw_norm
                    and d_norm
                    and len(raw_norm) >= 4
                    and (raw_norm == d_norm or raw_norm in d_norm or d_norm in raw_norm)
                ):
                    det_id = d.id
                    matched_det = d
                    break
        # Never recreate or re-flag a detection already explicitly marked rejected
        if matched_det is not None and matched_det.status == "rejected":
            continue
        if not det_id and issue.raw_value and (
            matched_det is None or matched_det.status not in {"approved", "edited"}
        ):
            # Create a real pending DetectionRecord so operator can Approve/Reject/Edit from Verification
            page_text = ""
            for p in ext_pages:
                if int(p.get("page_number", 1)) == issue.page_number:
                    page_text = str(p.get("text", ""))
                    break
            start_off = max(0, page_text.find(issue.raw_value)) if page_text else 0
            end_off = start_off + len(issue.raw_value) if page_text and issue.raw_value in page_text else 0
            new_det = DetectionRecord(
                id=f"det-{uuid.uuid4().hex[:12]}",
                document_id=document_id,
                category=issue.category,
                label=issue.category_label,
                value_masked=issue.value_preview,
                raw_value=issue.raw_value,
                page_number=issue.page_number,
                start_offset=start_off,
                end_offset=end_off,
                location=issue.location,
                confidence=0.85,
                risk_level="high",
                detection_method="verification_residual_scan",
                needs_review=1,
                status="pending",
            )
            db.add(new_det)
            detections.append(new_det)
            det_id = new_det.id

        bbox = issue.bbox or _lookup_ocr_bbox(ext_pages, issue.page_number, issue.raw_value)
        serialized.append(
            {
                "id": f"res-{uuid.uuid4().hex[:10]}",
                "detection_id": det_id,
                "page_number": issue.page_number,
                "category": issue.category,
                "category_label": issue.category_label,
                "value_preview": issue.value_preview,
                "location": issue.location,
                "bbox": bbox,
                "reason": issue.reason,
                "status": issue.status,
                "artifact_variant": artifact_variant,
            }
        )
    return serialized


def _parse_stage_timings(raw_json: str | None) -> tuple[list[VerificationStageOut], float | None]:
    if not raw_json:
        return [], None
    try:
        payload = json.loads(raw_json)
        stages = [VerificationStageOut(**s) for s in payload.get("stages", [])]
        total_ms = payload.get("total_duration_ms")
        return stages, (float(total_ms) if total_ms is not None else None)
    except Exception:
        return [], None


def _verification_to_out(ver: VerificationRecord) -> VerificationOut:
    checks = [VerificationCheckOut(**c) for c in json.loads(ver.checks_json)]
    failure_reasons = json.loads(ver.failure_reasons_json)
    residual_raw = json.loads(ver.residual_issues_json or "[]")
    residual_issues = [ResidualIssueOut(**item) for item in residual_raw]
    stages, total_ms = _parse_stage_timings(ver.stage_timings_json)
    return VerificationOut(
        id=ver.id,
        document_id=ver.document_id,
        status=ver.status,
        original_sha256=ver.original_sha256,
        protected_sha256=ver.protected_sha256,
        checks=checks,
        failure_reasons=failure_reasons,
        residual_issues=residual_issues,
        stage_timings=stages,
        total_duration_ms=total_ms,
        download_allowed=(ver.status == "Verified"),
        verified_at=ver.verified_at,
    )


def verify_document_service(
    db: Session,
    document_id: str,
    variant: str = "original",
    settings: Settings | None = None,
) -> VerificationOut:
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise FileNotFoundError("Document not found.")

    ext_record = (
        db.query(ExtractionRecord).filter(ExtractionRecord.document_id == document_id).first()
    )
    ext_data = json.loads(ext_record.payload_json) if ext_record else {}
    ext_pages = ext_data.get("pages", [])

    if variant == "translated":
        tr_art = (
            db.query(TranslatedArtifactRecord)
            .filter(TranslatedArtifactRecord.document_id == document_id)
            .first()
        )
        if not tr_art or not tr_art.output_path:
            raise ValueError(
                "Translated protected artifact must be generated before running verification."
            )

        detections = (
            db.query(DetectionRecord).filter(DetectionRecord.document_id == document_id).all()
        )
        result = verify_protected_document(
            extension="pdf",
            original_path=Path(record.storage_path),
            expected_original_sha256=record.sha256,
            protected_path=Path(tr_art.output_path),
            detections=detections,
            expected_pages_redacted=[1],
            expected_regions_count=tr_art.placeholders_preserved,
            extraction_pages=[],
            is_translated_artifact=True,
        )

        serialized_issues = _resolve_and_serialize_residual_issues(
            db=db,
            document_id=document_id,
            detections=detections,
            ext_pages=ext_pages,
            raw_issues=result.residual_issues,
            artifact_variant="translated",
        )
        timings_payload = {
            "stages": [asdict(s) for s in result.stage_timings],
            "total_duration_ms": result.total_duration_ms,
        }
        now = datetime.now(timezone.utc)
        tr_art.verification_status = result.overall_status
        tr_art.original_sha256 = result.original_sha256
        tr_art.protected_sha256 = result.protected_sha256
        tr_art.checks_json = json.dumps([asdict(c) for c in result.checks])
        tr_art.failure_reasons_json = json.dumps(result.failure_reasons)
        tr_art.residual_issues_json = json.dumps(serialized_issues)
        tr_art.stage_timings_json = json.dumps(timings_payload)
        tr_art.verified_at = now
        db.commit()
        db.refresh(tr_art)

        record_audit_event(
            db,
            action="TRANSLATED_VERIFICATION_COMPLETED",
            severity="success" if result.overall_status == "Verified" else "error",
            detail=f"Independent verification for translated '{record.original_filename}': {result.overall_status}.",
            document_id=record.id,
            document_name=record.original_filename,
        )

        return VerificationOut(
            id=tr_art.id,
            document_id=record.id,
            status=tr_art.verification_status,
            original_sha256=tr_art.original_sha256 or record.sha256,
            protected_sha256=tr_art.protected_sha256,
            checks=[VerificationCheckOut(**c) for c in json.loads(tr_art.checks_json)],
            failure_reasons=json.loads(tr_art.failure_reasons_json),
            residual_issues=[ResidualIssueOut(**item) for item in serialized_issues],
            stage_timings=[VerificationStageOut(**s) for s in timings_payload["stages"]],
            total_duration_ms=result.total_duration_ms,
            download_allowed=(tr_art.verification_status == "Verified"),
            verified_at=tr_art.verified_at,
        )

    red_rec = (
        db.query(RedactionRecord).filter(RedactionRecord.document_id == document_id).first()
    )
    if not red_rec:
        raise ValueError("Document must be redacted before running verification.")

    detections = (
        db.query(DetectionRecord).filter(DetectionRecord.document_id == document_id).all()
    )

    cloud_ocr_fn = None
    if (
        ext_data.get("provider_used") == "sarvam_document_ai"
        and ext_data.get("cloud_consent_given")
        and record.extension.lower().lstrip(".") in {"png", "jpg", "jpeg"}
    ):
        provider = SarvamDocumentAiProvider(settings=settings)
        if provider.is_configured():

            def _verify_image_with_sarvam(protected_img_path: Path) -> tuple[str, str]:
                from PIL import Image, ImageOps

                with Image.open(protected_img_path) as pimg:
                    w, h = ImageOps.exif_transpose(pimg).size
                mime = "image/png" if protected_img_path.suffix.lower() == ".png" else "image/jpeg"
                res = provider.parse_document(
                    file_bytes=protected_img_path.read_bytes(),
                    filename=protected_img_path.name,
                    mime_type=mime,
                    page_dimensions={1: (float(w), float(h))},
                    language="en-IN",
                    content_type=ext_data.get("extraction_signature", {}).get("content_type", "mixed"),
                )
                return "\n".join(p.text for p in res.pages), "sarvam_document_ai"

            cloud_ocr_fn = _verify_image_with_sarvam

    result = verify_protected_document(
        extension=record.extension,
        original_path=Path(record.storage_path),
        expected_original_sha256=record.sha256,
        protected_path=Path(red_rec.output_path),
        detections=detections,
        expected_pages_redacted=json.loads(red_rec.pages_redacted_json),
        expected_regions_count=red_rec.redacted_regions_count,
        extraction_pages=ext_pages,
        cloud_ocr_fn=cloud_ocr_fn,
    )

    serialized_issues = _resolve_and_serialize_residual_issues(
        db=db,
        document_id=document_id,
        detections=detections,
        ext_pages=ext_pages,
        raw_issues=result.residual_issues,
        artifact_variant="original",
    )
    now = datetime.now(timezone.utc)
    checks_json = json.dumps([asdict(c) for c in result.checks])
    reasons_json = json.dumps(result.failure_reasons)
    residual_json = json.dumps(serialized_issues)
    timings_json = json.dumps(
        {
            "stages": [asdict(s) for s in result.stage_timings],
            "total_duration_ms": result.total_duration_ms,
        }
    )

    existing = (
        db.query(VerificationRecord).filter(VerificationRecord.document_id == document_id).first()
    )
    if existing:
        existing.status = result.overall_status
        existing.original_sha256 = result.original_sha256
        existing.protected_sha256 = result.protected_sha256
        existing.checks_json = checks_json
        existing.failure_reasons_json = reasons_json
        existing.residual_issues_json = residual_json
        existing.stage_timings_json = timings_json
        existing.verified_at = now
        ver_rec = existing
    else:
        ver_rec = VerificationRecord(
            id=f"ver-{uuid.uuid4().hex[:12]}",
            document_id=document_id,
            status=result.overall_status,
            original_sha256=result.original_sha256,
            protected_sha256=result.protected_sha256,
            checks_json=checks_json,
            failure_reasons_json=reasons_json,
            residual_issues_json=residual_json,
            stage_timings_json=timings_json,
            verified_at=now,
        )
        db.add(ver_rec)

    record.stage = "verified" if result.overall_status == "Verified" else "redacted"
    db.commit()
    db.refresh(ver_rec)

    record_audit_event(
        db,
        action="VERIFICATION_COMPLETED",
        severity="success" if result.overall_status == "Verified" else "error",
        detail=(
            f"Independent verification for '{record.original_filename}': {result.overall_status}."
            + (f" Failures: {len(result.failure_reasons)}" if result.failure_reasons else "")
        ),
        document_id=record.id,
        document_name=record.original_filename,
    )
    return _verification_to_out(ver_rec)


def get_document_verification(
    db: Session, document_id: str, variant: str = "original"
) -> VerificationOut | None:
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise FileNotFoundError("Document not found.")

    if variant == "translated":
        tr_art = (
            db.query(TranslatedArtifactRecord)
            .filter(TranslatedArtifactRecord.document_id == document_id)
            .first()
        )
        if not tr_art or not tr_art.verified_at:
            return None

        if tr_art.verification_status == "Verified":
            artifact_ok = False
            if tr_art.output_path and Path(tr_art.output_path).exists():
                current_sha = compute_sha256_bytes(Path(tr_art.output_path).read_bytes())
                artifact_ok = current_sha == tr_art.protected_sha256
            if not artifact_ok:
                tr_art.verification_status = "Failed"
                reasons = json.loads(tr_art.failure_reasons_json or "[]")
                reasons.append("Translated protected artifact was modified or removed after verification.")
                tr_art.failure_reasons_json = json.dumps(reasons)
                db.commit()
                db.refresh(tr_art)

        tr_stages, tr_total_ms = _parse_stage_timings(tr_art.stage_timings_json)
        return VerificationOut(
            id=tr_art.id,
            document_id=record.id,
            status=tr_art.verification_status,
            original_sha256=tr_art.original_sha256 or record.sha256,
            protected_sha256=tr_art.protected_sha256,
            checks=[VerificationCheckOut(**c) for c in json.loads(tr_art.checks_json or "[]")],
            failure_reasons=json.loads(tr_art.failure_reasons_json or "[]"),
            residual_issues=[
                ResidualIssueOut(**item)
                for item in json.loads(tr_art.residual_issues_json or "[]")
            ],
            stage_timings=tr_stages,
            total_duration_ms=tr_total_ms,
            download_allowed=(tr_art.verification_status == "Verified"),
            verified_at=tr_art.verified_at,
        )

    ver_rec = (
        db.query(VerificationRecord).filter(VerificationRecord.document_id == document_id).first()
    )
    if not ver_rec:
        return None

    # Integrity guard: if protected artifact was modified or deleted after verification, invalidate
    red_rec = (
        db.query(RedactionRecord).filter(RedactionRecord.document_id == document_id).first()
    )
    if ver_rec.status == "Verified":
        artifact_ok = False
        if red_rec and Path(red_rec.output_path).exists():
            current_sha = compute_sha256_bytes(Path(red_rec.output_path).read_bytes())
            artifact_ok = current_sha == ver_rec.protected_sha256
        if not artifact_ok:
            ver_rec.status = "Failed"
            reasons = json.loads(ver_rec.failure_reasons_json)
            reasons.append("Protected artifact was modified or removed after verification.")
            ver_rec.failure_reasons_json = json.dumps(reasons)
            record.stage = "redacted"
            db.commit()
            db.refresh(ver_rec)

    return _verification_to_out(ver_rec)
