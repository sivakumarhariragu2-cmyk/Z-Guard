from datetime import datetime, timezone
import json
from typing import Any, Dict, List
import pymupdf
from sqlalchemy.orm import Session

from app.models.document import (
    AuditLogRecord,
    DetectionRecord,
    DocumentRecord,
    ExtractionRecord,
    RedactionRecord,
    VerificationRecord,
)


def build_document_report(db: Session, document_id: str) -> Dict[str, Any]:
    doc = db.query(DocumentRecord).filter(DocumentRecord.id == document_id).first()
    if not doc:
        raise FileNotFoundError("Document not found.")

    ext = db.query(ExtractionRecord).filter(ExtractionRecord.document_id == document_id).first()
    dets = (
        db.query(DetectionRecord)
        .filter(DetectionRecord.document_id == document_id)
        .order_by(DetectionRecord.page_number.asc(), DetectionRecord.start_offset.asc())
        .all()
    )
    red = db.query(RedactionRecord).filter(RedactionRecord.document_id == document_id).first()
    ver = db.query(VerificationRecord).filter(VerificationRecord.document_id == document_id).first()
    audits = (
        db.query(AuditLogRecord)
        .filter(AuditLogRecord.document_id == document_id)
        .order_by(AuditLogRecord.timestamp.desc())
        .all()
    )

    ext_payload = json.loads(ext.payload_json) if ext else None
    category_counts: Dict[str, int] = {}
    review_counts: Dict[str, int] = {"pending": 0, "approved": 0, "rejected": 0, "edited": 0}
    for d in dets:
        category_counts[d.category] = category_counts.get(d.category, 0) + 1
        if d.status in review_counts:
            review_counts[d.status] += 1

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "document": {
            "id": doc.id,
            "name": doc.original_filename,
            "extension": doc.extension,
            "mime_type": doc.mime_type,
            "size": doc.size_bytes,
            "sha256": doc.sha256,
            "stage": doc.stage,
            "uploaded_at": doc.uploaded_at.isoformat(),
        },
        "extraction": {
            "completed": ext is not None,
            "method": ext.method if ext else None,
            "total_pages": ext.total_pages if ext else 0,
            "needs_review": bool(ext.needs_review) if ext else False,
            "scripts_detected": ext_payload.get("scripts_detected", []) if ext_payload else [],
            "warnings": ext_payload.get("warnings", []) if ext_payload else [],
            "extracted_at": ext.extracted_at.isoformat() if ext else None,
        },
        "privacy_scan": {
            "total_detections": len(dets),
            "category_counts": category_counts,
            "review_counts": review_counts,
            "needs_review_count": sum(1 for d in dets if d.needs_review),
        },
        "redaction": {
            "completed": red is not None,
            "output_filename": red.output_filename if red else None,
            "redacted_regions_count": red.redacted_regions_count if red else 0,
            "pages_redacted": json.loads(red.pages_redacted_json) if red else [],
            "metadata_stripped": bool(red.metadata_stripped) if red else False,
            "created_at": red.created_at.isoformat() if red else None,
        },
        "verification": {
            "status": ver.status if ver else "Verification Pending",
            "original_sha256": ver.original_sha256 if ver else doc.sha256,
            "protected_sha256": ver.protected_sha256 if ver else None,
            "failure_reasons": json.loads(ver.failure_reasons_json) if ver else [],
            "checks": json.loads(ver.checks_json) if ver else [],
            "verified_at": ver.verified_at.isoformat() if ver else None,
        },
        "audit_events": [
            {
                "id": a.id,
                "timestamp": a.timestamp.isoformat(),
                "action": a.action,
                "severity": a.severity,
                "detail": a.detail,
            }
            for a in audits
        ],
    }


def build_workspace_report(db: Session) -> Dict[str, Any]:
    docs = db.query(DocumentRecord).order_by(DocumentRecord.uploaded_at.desc()).all()
    doc_reports = [build_document_report(db, d.id) for d in docs]

    duplicate_events = (
        db.query(AuditLogRecord).filter(AuditLogRecord.action == "DUPLICATE_DETECTED").count()
    )

    total_docs = len(doc_reports)
    processed_docs = sum(1 for r in doc_reports if r["extraction"]["completed"])
    awaiting_review = sum(
        1
        for r in doc_reports
        if r["extraction"]["needs_review"] or r["privacy_scan"]["review_counts"]["pending"] > 0
    )
    total_detections = sum(r["privacy_scan"]["total_detections"] for r in doc_reports)
    redacted_docs = sum(1 for r in doc_reports if r["redaction"]["completed"])
    verified_docs = sum(
        1 for r in doc_reports if r["verification"]["status"] == "Verified"
    )
    failed_verifications = sum(
        1 for r in doc_reports if r["verification"]["status"] == "Failed"
    )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "total_documents": total_docs,
            "documents_processed": processed_docs,
            "documents_awaiting_review": awaiting_review,
            "total_detections": total_detections,
            "redacted_documents": redacted_docs,
            "verified_documents": verified_docs,
            "failed_verifications": failed_verifications,
            "duplicate_detections": duplicate_events,
        },
        "documents": doc_reports,
    }


def render_report_pdf(title: str, lines: List[str]) -> bytes:
    """Render a clean PDF compliance/audit report without raw sensitive values."""
    pdf = pymupdf.open()
    page = pdf.new_page()
    y = 56
    page.insert_text((50, y), title, fontsize=15)
    y += 26

    for line in lines:
        if y > 780:
            page = pdf.new_page()
            y = 56
        page.insert_text((50, y), line[:105], fontsize=10)
        y += 16

    data = pdf.tobytes()
    pdf.close()
    return data
