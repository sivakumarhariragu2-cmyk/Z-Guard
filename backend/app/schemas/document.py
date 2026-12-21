from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field


class EngineAvailability(BaseModel):
    pymupdf: bool
    python_docx: bool
    pillow: bool
    rapidocr: bool
    easyocr_tamil: bool
    trocr_handwritten: bool
    tesseract: bool
    paddleocr: bool
    sarvam_doc_ai: bool = False


class HealthResponse(BaseModel):
    status: str
    version: str
    database: str
    storage: str
    engines: EngineAvailability
    sarvam_configured: bool = False
    sarvam_retention_notice: str = (
        "Sarvam Document AI retains uploaded documents for 45 days by default "
        "(intermediate cache up to 8 days) unless custom enterprise zero-retention is configured."
    )


class DocumentOut(BaseModel):
    id: str
    name: str
    extension: str
    mime_type: str
    size: int
    sha256: str
    stage: str
    uploaded_at: datetime

    model_config = {"from_attributes": True}


class UploadResponse(BaseModel):
    status: str
    duplicate: bool
    message: str
    document: DocumentOut


class AuditLogOut(BaseModel):
    id: str
    timestamp: datetime
    action: str
    severity: str
    document_id: Optional[str] = None
    document_name: Optional[str] = None
    detail: str

    model_config = {"from_attributes": True}


class ExtractedPageOut(BaseModel):
    page_number: int
    source: str
    text: str
    engine: str
    confidence: Optional[float] = None
    needs_review: bool
    scripts: List[str]
    preprocessing_steps: List[str]
    warnings: List[str]
    has_missing_bbox: bool = False
    ocr_reviewed: bool = False
    original_text: Optional[str] = None


class ExtractRequest(BaseModel):
    use_cloud_ocr: bool = False
    cloud_consent: bool = False
    content_type: str = "mixed"
    language: str = "en-IN"
    force: bool = False


class UpdateExtractedPageRequest(BaseModel):
    text: Optional[str] = None
    confirm_reviewed: bool = True


class ExtractionOut(BaseModel):
    document_id: str
    method: str
    total_pages: int
    full_text: str
    pages: List[ExtractedPageOut]
    scripts_detected: List[str]
    needs_review: bool
    warnings: List[str]
    provider_used: str = "local"
    fallback_used: bool = False
    fallback_reason: Optional[str] = None
    reused_cached: bool = False
    extraction_duration_ms: Optional[int] = None
    extracted_at: datetime


class ScanRequest(BaseModel):
    categories: Optional[List[str]] = None
    min_confidence: float = 0.0


class DetectionOut(BaseModel):
    id: str
    document_id: str
    category: str
    label: str
    value_preview: str
    page_number: int
    start_offset: int
    end_offset: int
    location: str
    confidence: float
    risk_level: str
    detection_method: str
    needs_review: bool
    status: str
    edited_replacement: Optional[str] = None
    rejection_reason: Optional[str] = None
    manual_bbox: Optional[List[float]] = None
    visual_bbox: Optional[List[float]] = None
    has_visual_bbox: bool = False


class ScanResponse(BaseModel):
    document_id: str
    total_detections: int
    needs_review_count: int
    detections: List[DetectionOut]


class DetectionReviewRequest(BaseModel):
    status: str  # "pending" | "approved" | "rejected" | "edited"
    edited_replacement: Optional[str] = None
    rejection_reason: Optional[str] = None
    needs_review: Optional[bool] = None
    manual_bbox: Optional[List[float]] = None


class TranslateRequest(BaseModel):
    target_language: str = "en"
    mask_before_processing: bool = True


class TranslatedPageOut(BaseModel):
    page_number: int
    translated_text: str
    placeholders_preserved: int


class TranslationOut(BaseModel):
    document_id: str
    provider: str
    source_scripts: List[str]
    target_language: str
    target_language_name: str
    pages: List[TranslatedPageOut]
    full_translated_text: str
    placeholders_preserved: int
    limitation_note: Optional[str] = None


class SummarizeRequest(BaseModel):
    mask_before_processing: bool = True


class SummaryOut(BaseModel):
    document_id: str
    short_summary: str
    detailed_summary: str
    important_points: List[str]
    key_dates_and_entities: List[str]
    confidentiality_warnings: List[str]
    placeholders_preserved: int


class RedactRequest(BaseModel):
    strip_metadata: bool = True


class RedactionOut(BaseModel):
    id: str
    document_id: str
    output_filename: str
    redacted_regions_count: int
    pages_redacted: List[int]
    metadata_stripped: bool
    verified: bool
    verification_status: str
    created_at: datetime


class VerificationCheckOut(BaseModel):
    id: str
    name: str
    description: str
    status: str  # "passed" | "failed"
    evidence: str
    failure_reason: Optional[str] = None


class ResidualIssueOut(BaseModel):
    id: str
    detection_id: Optional[str] = None
    page_number: int
    category: str
    category_label: str
    value_preview: str
    location: str
    bbox: Optional[List[float]] = None
    reason: str
    status: str = "Requires Human Review"
    artifact_variant: str = "original"


class VerificationStageOut(BaseModel):
    id: str
    name: str
    status: str  # "completed" | "failed" | "skipped"
    duration_ms: float
    detail: str


class VerificationOut(BaseModel):
    id: str
    document_id: str
    status: str  # "Verified" | "Failed" | "Review Required" | "Verification Pending"
    original_sha256: str
    protected_sha256: Optional[str] = None
    checks: List[VerificationCheckOut]
    failure_reasons: List[str]
    residual_issues: List[ResidualIssueOut] = []
    stage_timings: List[VerificationStageOut] = []
    total_duration_ms: Optional[float] = None
    download_allowed: bool
    verified_at: datetime


class ShareLinkCreateRequest(BaseModel):
    document_id: str
    variant: str = "original"  # "original" | "translated"
    expires_in_minutes: int = Field(default=60, ge=1, le=43200)
    max_accesses: int = Field(default=5, ge=1, le=1000)
    password_protected: bool = False
    password: Optional[str] = Field(default=None, min_length=4, max_length=128)


class ShareLinkOut(BaseModel):
    id: str
    document_id: str
    document_name: str
    artifact_variant: str
    artifact_format: str
    token_prefix: str
    expires_at: datetime
    max_accesses: int
    access_count: int
    remaining_accesses: int
    password_protected: bool
    status: str  # "Active" | "Expired" | "Access Limit Reached" | "Revoked"
    created_at: datetime
    revoked_at: Optional[datetime] = None
    last_accessed_at: Optional[datetime] = None


class ShareLinkCreateOut(BaseModel):
    share: ShareLinkOut
    access_token: str
    share_path: str


class SharePublicInfoOut(BaseModel):
    artifact_variant: str
    artifact_format: str
    document_name: str
    status: str  # "Active" | "Expired" | "Access Limit Reached" | "Revoked"
    password_protected: bool
    expires_at: datetime
    max_accesses: int
    access_count: int
    remaining_accesses: int
    verified_protected: bool


class ShareAccessRequest(BaseModel):
    password: Optional[str] = Field(default=None, max_length=128)
