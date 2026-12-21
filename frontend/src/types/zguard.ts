export type NavSectionId =
  | 'dashboard'
  | 'documents'
  | 'scanner'
  | 'protection'
  | 'verification'
  | 'sharing'
  | 'reports';

export type WorkflowStage =
  | 'uploaded'
  | 'duplicate_checked'
  | 'extracted'
  | 'scanned'
  | 'reviewed'
  | 'transformed'
  | 'redacted'
  | 'verified'
  | 'reported';

export type SensitivityCategory =
  | 'aadhaar'
  | 'pan'
  | 'passport'
  | 'driving_licence'
  | 'person_name'
  | 'phone'
  | 'email'
  | 'address'
  | 'bank_account'
  | 'card'
  | 'ifsc'
  | 'credential'
  | 'business_confidential';

export type RiskLevel = 'critical' | 'high' | 'medium' | 'low';

export type DetectionReviewStatus = 'pending' | 'approved' | 'rejected' | 'edited';

export interface DetectionItem {
  id: string;
  category: SensitivityCategory;
  label: string;
  valuePreview: string;
  confidence: number;
  riskLevel: RiskLevel;
  status: DetectionReviewStatus;
  editedReplacement?: string;
  rejectionReason?: string;
  location: string;
  pageNumber?: number;
  detectionMethod?: string;
  needsReview?: boolean;
  manualBbox?: number[] | null;
  visualBbox?: number[] | null;
  hasVisualBbox?: boolean;
}

export type VerificationStatus = 'not_run' | 'passed' | 'failed' | 'awaiting_backend';

export interface VerificationCheck {
  id: string;
  name: string;
  description: string;
  status: VerificationStatus;
  evidence: string | null;
  failure_reason?: string | null;
}

export interface ResidualIssue {
  id: string;
  detection_id?: string | null;
  page_number: number;
  category: string;
  category_label: string;
  value_preview: string;
  location: string;
  bbox?: number[] | null;
  reason: string;
  status: string;
  artifact_variant: string;
}

export interface VerificationStage {
  id: string;
  name: string;
  status: 'completed' | 'failed' | 'skipped' | string;
  duration_ms: number;
  detail: string;
}

export interface VerificationReport {
  id: string;
  document_id: string;
  status: 'Verified' | 'Failed' | 'Review Required' | 'Verification Pending';
  original_sha256: string;
  protected_sha256: string | null;
  checks: VerificationCheck[];
  failure_reasons: string[];
  residual_issues?: ResidualIssue[];
  stage_timings?: VerificationStage[];
  total_duration_ms?: number | null;
  download_allowed: boolean;
  verified_at: string;
}

export interface ExtractedPage {
  page_number: number;
  source: 'digital' | 'ocr' | 'hybrid';
  text: string;
  engine: string;
  confidence: number | null;
  needs_review: boolean;
  scripts: string[];
  preprocessing_steps: string[];
  warnings: string[];
  has_missing_bbox?: boolean;
  ocr_reviewed?: boolean;
  original_text?: string | null;
}

export interface ExtractOptions {
  useCloudOcr?: boolean;
  cloudConsent?: boolean;
  contentType?: 'printed' | 'handwritten' | 'mixed';
  language?: string;
  force?: boolean;
}

export interface DocumentExtraction {
  document_id: string;
  method: 'digital' | 'ocr' | 'hybrid';
  total_pages: number;
  full_text: string;
  pages: ExtractedPage[];
  scripts_detected: string[];
  needs_review: boolean;
  warnings: string[];
  provider_used?: string;
  fallback_used?: boolean;
  fallback_reason?: string | null;
  reused_cached?: boolean;
  extraction_duration_ms?: number | null;
  extracted_at: string;
}

export interface TranslationResult {
  document_id: string;
  provider: string;
  source_scripts: string[];
  target_language: string;
  target_language_name: string;
  full_translated_text: string;
  placeholders_preserved: number;
  limitation_note: string | null;
}

export interface SummaryResult {
  document_id: string;
  short_summary: string;
  detailed_summary: string;
  important_points: string[];
  key_dates_and_entities: string[];
  confidentiality_warnings: string[];
  placeholders_preserved: number;
}

export interface RedactionResult {
  id: string;
  document_id: string;
  output_filename: string;
  redacted_regions_count: number;
  pages_redacted: number[];
  metadata_stripped: boolean;
  verified: boolean;
  verification_status: string;
  created_at: string;
}

export interface ZGuardDocument {
  id: string;
  name: string;
  size: number;
  mimeType: string;
  extension: string;
  sha256: string;
  uploadedAt: string;
  stage: WorkflowStage;
  textPreview: string | null;
  objectUrl: string | null;
  extractionNote: string;
  extraction?: DocumentExtraction | null;
  isExtracting?: boolean;
  extractionError?: string | null;
  isScanning?: boolean;
  scanError?: string | null;
  translation?: TranslationResult | null;
  summary?: SummaryResult | null;
  redaction?: RedactionResult | null;
  translatedRedaction?: RedactionResult | null;
  isProtecting?: boolean;
  protectionError?: string | null;
  verificationReport?: VerificationReport | null;
  translatedVerificationReport?: VerificationReport | null;
  isVerifying?: boolean;
  verificationError?: string | null;
  detections: DetectionItem[];
  verificationChecks: VerificationCheck[];
  backendSynced: boolean;
}

export interface DuplicateMatchState {
  incomingFileName: string;
  incomingFileSize: number;
  sha256: string;
  existingDocument: ZGuardDocument;
  detectedAt: string;
}

export interface AuditEvent {
  id: string;
  timestamp: string;
  action: string;
  documentId?: string;
  documentName?: string;
  severity: 'info' | 'success' | 'warning' | 'error';
  detail: string;
}

export type BackendConnectionState = 'not_configured' | 'checking' | 'connected' | 'unreachable';

export interface BackendHealthDetails {
  status: string;
  version: string;
  database: string;
  storage: string;
  engines: {
    pymupdf: boolean;
    python_docx: boolean;
    pillow: boolean;
    rapidocr: boolean;
    easyocr_tamil: boolean;
    trocr_handwritten: boolean;
    tesseract: boolean;
    paddleocr: boolean;
    sarvam_doc_ai?: boolean;
  };
  sarvam_configured?: boolean;
  sarvam_retention_notice?: string;
  checkedAt: string;
}

export interface WorkspaceSummary {
  total_documents: number;
  documents_processed: number;
  documents_awaiting_review: number;
  total_detections: number;
  redacted_documents: number;
  verified_documents: number;
  failed_verifications: number;
  duplicate_detections: number;
}

export interface DocumentReportItem {
  generated_at: string;
  document: {
    id: string;
    name: string;
    extension: string;
    mime_type: string;
    size: number;
    sha256: string;
    stage: string;
    uploaded_at: string;
  };
  extraction: {
    completed: boolean;
    method: string | null;
    total_pages: number;
    needs_review: boolean;
    scripts_detected: string[];
    warnings: string[];
    extracted_at: string | null;
  };
  privacy_scan: {
    total_detections: number;
    category_counts: Record<string, number>;
    review_counts: Record<string, number>;
    needs_review_count: number;
  };
  redaction: {
    completed: boolean;
    output_filename: string | null;
    redacted_regions_count: number;
    pages_redacted: number[];
    metadata_stripped: boolean;
    created_at: string | null;
  };
  verification: {
    status: string;
    original_sha256: string;
    protected_sha256: string | null;
    failure_reasons: string[];
    verified_at: string | null;
  };
}

export interface WorkspaceReport {
  generated_at: string;
  summary: WorkspaceSummary;
  documents: DocumentReportItem[];
}

export interface AppSettings {
  apiBaseUrl: string;
  autoComputeSha256: boolean;
  strictVerificationGate: boolean;
  defaultMaskingToken: string;
  preferredLanguage: string;
}

export type ShareStatus = 'Active' | 'Expired' | 'Access Limit Reached' | 'Revoked';

export interface ShareLink {
  id: string;
  document_id: string;
  document_name: string;
  artifact_variant: 'original' | 'translated';
  artifact_format: string;
  token_prefix: string;
  expires_at: string;
  max_accesses: number;
  access_count: number;
  remaining_accesses: number;
  password_protected: boolean;
  status: ShareStatus;
  created_at: string;
  revoked_at?: string | null;
  last_accessed_at?: string | null;
}

export interface ShareLinkCreateInput {
  document_id: string;
  variant: 'original' | 'translated';
  expires_in_minutes: number;
  max_accesses: number;
  password_protected: boolean;
  password?: string;
}

export interface ShareLinkCreateResponse {
  share: ShareLink;
  access_token: string;
  share_path: string;
}

export interface SharePublicInfo {
  artifact_variant: 'original' | 'translated';
  artifact_format: string;
  document_name: string;
  status: ShareStatus;
  password_protected: boolean;
  expires_at: string;
  max_accesses: number;
  access_count: number;
  remaining_accesses: number;
  verified_protected: boolean;
}
