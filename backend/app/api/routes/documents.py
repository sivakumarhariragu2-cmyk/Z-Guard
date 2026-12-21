from pathlib import Path
from typing import List
from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.models.document import AuditLogRecord, DocumentRecord
from app.schemas.document import (
    AuditLogOut,
    DetectionOut,
    DetectionReviewRequest,
    DocumentOut,
    ExtractRequest,
    ExtractionOut,
    RedactRequest,
    RedactionOut,
    ScanRequest,
    ScanResponse,
    SummarizeRequest,
    SummaryOut,
    TranslateRequest,
    TranslationOut,
    UpdateExtractedPageRequest,
    UploadResponse,
    VerificationOut,
)
from app.services.document_service import (
    clear_all_documents,
    delete_document_by_id,
    get_document_extraction,
    get_document_page_preview,
    get_document_scan,
    get_document_verification,
    get_redacted_file_for_download,
    ingest_document,
    redact_document_service,
    review_detection,
    run_document_extraction,
    run_document_scan,
    summarize_document_service,
    to_document_out,
    translate_document_service,
    update_extracted_page_service,
    verify_document_service,
)
from app.services.extraction.extractors import ExtractionError
from app.services.protection.redactor import RedactionError
from app.services.protection.translator import (
    TranslationNotConfiguredError,
    TranslationServiceError,
    UnsupportedLanguageError,
)
from app.services.reporting.reports import (
    build_document_report,
    build_workspace_report,
    render_report_pdf,
)

router = APIRouter(tags=["Documents & Audit"])


@router.post("/documents/upload", response_model=UploadResponse)
async def upload_document(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UploadResponse:
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file must include a filename.",
        )

    raw_bytes = await file.read()
    try:
        record, is_duplicate = ingest_document(
            db=db,
            settings=settings,
            filename=file.filename,
            content_type=file.content_type,
            raw_bytes=raw_bytes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if is_duplicate:
        return UploadResponse(
            status="duplicate",
            duplicate=True,
            message="Duplicate Document Detected",
            document=to_document_out(record),
        )

    return UploadResponse(
        status="ingested",
        duplicate=False,
        message="Document uploaded and SHA-256 verified.",
        document=to_document_out(record),
    )


@router.get("/documents", response_model=List[DocumentOut])
def list_documents(db: Session = Depends(get_db)) -> List[DocumentOut]:
    records = db.query(DocumentRecord).order_by(DocumentRecord.uploaded_at.desc()).all()
    return [to_document_out(r) for r in records]


@router.get("/documents/{document_id}", response_model=DocumentOut)
def get_document(document_id: str, db: Session = Depends(get_db)) -> DocumentOut:
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    return to_document_out(record)


@router.get("/documents/{document_id}/file")
def download_document_file(document_id: str, db: Session = Depends(get_db)) -> FileResponse:
    record = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    path = Path(record.storage_path)
    if not path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored file missing.")
    from app.services.document_service import record_audit_event

    record_audit_event(
        db,
        action="ORIGINAL_FILE_DOWNLOADED",
        severity="warning",
        detail=f"Downloaded unmodified original file '{record.original_filename}'.",
        document_id=record.id,
        document_name=record.original_filename,
    )
    return FileResponse(path=path, filename=record.original_filename, media_type=record.mime_type)


@router.delete("/documents/{document_id}")
def delete_document(document_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    deleted = delete_document_by_id(db, document_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    return {"status": "deleted", "id": document_id}


@router.delete("/documents")
def clear_workspace(db: Session = Depends(get_db)) -> dict[str, int | str]:
    removed_count = clear_all_documents(db)
    return {"status": "cleared", "removed": removed_count}


@router.post("/documents/{document_id}/extract", response_model=ExtractionOut)
def extract_document_route(
    document_id: str,
    body: ExtractRequest | None = None,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ExtractionOut:
    req = body or ExtractRequest()
    try:
        return run_document_extraction(
            db,
            document_id,
            use_cloud_ocr=req.use_cloud_ocr,
            cloud_consent=req.cloud_consent,
            content_type=req.content_type,
            language=req.language,
            force=req.force,
            settings=settings,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ExtractionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc


@router.patch(
    "/documents/{document_id}/extraction/pages/{page_number}",
    response_model=ExtractionOut,
)
def update_extracted_page_route(
    document_id: str,
    page_number: int,
    body: UpdateExtractedPageRequest,
    db: Session = Depends(get_db),
) -> ExtractionOut:
    try:
        return update_extracted_page_service(
            db=db,
            document_id=document_id,
            page_number=page_number,
            text=body.text,
            confirm_reviewed=body.confirm_reviewed,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/documents/{document_id}/extraction", response_model=ExtractionOut)
def get_extraction_route(document_id: str, db: Session = Depends(get_db)) -> ExtractionOut:
    ext = get_document_extraction(db, document_id)
    if not ext:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Extraction has not been run for this document yet.",
        )
    return ext


@router.post("/documents/{document_id}/scan", response_model=ScanResponse)
def scan_document_route(
    document_id: str,
    body: ScanRequest | None = None,
    db: Session = Depends(get_db),
) -> ScanResponse:
    req = body or ScanRequest()
    try:
        return run_document_scan(
            db=db,
            document_id=document_id,
            categories=req.categories,
            min_confidence=req.min_confidence,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/documents/{document_id}/scan", response_model=ScanResponse)
def get_scan_route(document_id: str, db: Session = Depends(get_db)) -> ScanResponse:
    res = get_document_scan(db, document_id)
    if res is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    return res


@router.patch(
    "/documents/{document_id}/detections/{detection_id}", response_model=DetectionOut
)
def review_detection_route(
    document_id: str,
    detection_id: str,
    body: DetectionReviewRequest,
    db: Session = Depends(get_db),
) -> DetectionOut:
    try:
        return review_detection(
            db=db,
            document_id=document_id,
            detection_id=detection_id,
            status_value=body.status,
            edited_replacement=body.edited_replacement,
            rejection_reason=body.rejection_reason,
            needs_review=body.needs_review,
            manual_bbox=body.manual_bbox,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/documents/{document_id}/translate", response_model=TranslationOut)
def translate_document_route(
    document_id: str,
    body: TranslateRequest | None = None,
    db: Session = Depends(get_db),
) -> TranslationOut:
    req = body or TranslateRequest()
    try:
        return translate_document_service(
            db=db,
            document_id=document_id,
            target_language=req.target_language,
            mask_before_processing=req.mask_before_processing,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TranslationNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
    except TranslationServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except (UnsupportedLanguageError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/documents/{document_id}/summarize", response_model=SummaryOut)
def summarize_document_route(
    document_id: str,
    body: SummarizeRequest | None = None,
    db: Session = Depends(get_db),
) -> SummaryOut:
    req = body or SummarizeRequest()
    try:
        return summarize_document_service(
            db=db,
            document_id=document_id,
            mask_before_processing=req.mask_before_processing,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/documents/{document_id}/redact", response_model=RedactionOut)
def redact_document_route(
    document_id: str,
    body: RedactRequest | None = None,
    variant: str = "original",
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedactionOut:
    req = body or RedactRequest()
    try:
        return redact_document_service(
            db=db,
            settings=settings,
            document_id=document_id,
            strip_metadata=req.strip_metadata,
            variant=variant,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RedactionError as exc:
        from app.services.document_service import record_audit_event

        record_audit_event(
            db,
            action="REDACTION_FAILED",
            severity="error",
            detail=f"Redaction failed for document '{document_id}': {exc}",
            document_id=document_id,
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/documents/{document_id}/redacted/download")
def download_redacted_route(
    document_id: str,
    variant: str = "original",
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    try:
        path, filename, media_type = get_redacted_file_for_download(
            db, settings, document_id, variant=variant
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return FileResponse(path=path, filename=filename, media_type=media_type)


@router.get("/documents/{document_id}/pages/{page_number}/preview")
def get_document_page_preview_route(
    document_id: str,
    page_number: int = 1,
    db: Session = Depends(get_db),
) -> Response:
    try:
        png_bytes = get_document_page_preview(db, document_id, page_number)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/documents/{document_id}/verify", response_model=VerificationOut)
def verify_document_route(
    document_id: str,
    variant: str = "original",
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> VerificationOut:
    try:
        return verify_document_service(db, document_id, variant=variant, settings=settings)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/documents/{document_id}/verification", response_model=VerificationOut)
def get_verification_route(
    document_id: str,
    variant: str = "original",
    db: Session = Depends(get_db),
) -> VerificationOut:
    try:
        ver = get_document_verification(db, document_id, variant=variant)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if ver is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Verification has not been run for this document yet.",
        )
    return ver


@router.get("/reports/workspace")
def get_workspace_report_route(db: Session = Depends(get_db)):
    return build_workspace_report(db)


@router.get("/reports/workspace/pdf")
def get_workspace_report_pdf_route(db: Session = Depends(get_db)) -> Response:
    report = build_workspace_report(db)
    s = report["summary"]
    lines = [
        f"Generated At: {report['generated_at']}",
        f"Total Documents: {s['total_documents']} | Processed: {s['documents_processed']}",
        f"Awaiting Review: {s['documents_awaiting_review']} | Total Detections: {s['total_detections']}",
        f"Redacted: {s['redacted_documents']} | Verified: {s['verified_documents']} | Failed Verifications: {s['failed_verifications']}",
        f"Duplicate Detections: {s['duplicate_detections']}",
        "-" * 72,
    ]
    for d in report["documents"]:
        doc_info = d["document"]
        lines.append(
            f"{doc_info['name']} [{doc_info['stage']}] | SHA256: {doc_info['sha256'][:16]}..."
        )
        lines.append(
            f"  Detections: {d['privacy_scan']['total_detections']} | Redacted: {d['redaction']['completed']} | Verification: {d['verification']['status']}"
        )
    pdf_bytes = render_report_pdf("Z-Guard Workspace Compliance & Audit Report", lines)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="zguard-workspace-report.pdf"'},
    )


@router.get("/reports/documents/{document_id}")
def get_document_report_route(document_id: str, db: Session = Depends(get_db)):
    try:
        return build_document_report(db, document_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/reports/documents/{document_id}/pdf")
def get_document_report_pdf_route(document_id: str, db: Session = Depends(get_db)) -> Response:
    try:
        r = build_document_report(db, document_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    doc_info = r["document"]
    lines = [
        f"Generated At: {r['generated_at']}",
        f"Document: {doc_info['name']} ({doc_info['size']} bytes) | Stage: {doc_info['stage']}",
        f"Original SHA-256: {doc_info['sha256']}",
        f"Extraction: {r['extraction']['method']} | Pages: {r['extraction']['total_pages']} | Needs Review: {r['extraction']['needs_review']}",
        f"Privacy Scan: {r['privacy_scan']['total_detections']} detections | Review: {r['privacy_scan']['review_counts']}",
        f"Redaction: completed={r['redaction']['completed']} | Regions: {r['redaction']['redacted_regions_count']} | Metadata Stripped: {r['redaction']['metadata_stripped']}",
        f"Verification: {r['verification']['status']} | Protected SHA-256: {r['verification']['protected_sha256'] or 'N/A'}",
    ]
    if r["verification"]["failure_reasons"]:
        lines.append("Failure Reasons: " + "; ".join(r["verification"]["failure_reasons"]))
    lines.append("-" * 72)
    lines.append("Audit Events:")
    for evt in r["audit_events"][:25]:
        lines.append(f"  [{evt['timestamp']}] {evt['action']} ({evt['severity']}): {evt['detail']}")

    pdf_bytes = render_report_pdf(f"Z-Guard Document Report — {doc_info['name']}", lines)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="zguard-report-{document_id}.pdf"'
        },
    )


@router.get("/audit", response_model=List[AuditLogOut])
def list_audit_logs(db: Session = Depends(get_db)) -> List[AuditLogOut]:
    logs = db.query(AuditLogRecord).order_by(AuditLogRecord.timestamp.desc()).limit(200).all()
    return [AuditLogOut.model_validate(log) for log in logs]
