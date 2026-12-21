import type {
  AuditEvent,
  BackendHealthDetails,
  DetectionReviewStatus,
  DocumentExtraction,
  ExtractOptions,
  RedactionResult,
  RiskLevel,
  SensitivityCategory,
  ShareLink,
  ShareLinkCreateInput,
  ShareLinkCreateResponse,
  SharePublicInfo,
  SummaryResult,
  TranslationResult,
  VerificationReport,
  WorkspaceReport,
} from '../types/zguard';

export type ApiHealthResponse = Omit<BackendHealthDetails, 'checkedAt'>;

export interface ApiDetectionOut {
  id: string;
  document_id: string;
  category: SensitivityCategory;
  label: string;
  value_preview: string;
  page_number: number;
  start_offset: number;
  end_offset: number;
  location: string;
  confidence: number;
  risk_level: RiskLevel;
  detection_method: string;
  needs_review: boolean;
  status: DetectionReviewStatus;
  edited_replacement?: string | null;
  rejection_reason?: string | null;
  manual_bbox?: number[] | null;
  visual_bbox?: number[] | null;
  has_visual_bbox?: boolean;
}

export interface ApiScanResponse {
  document_id: string;
  total_detections: number;
  needs_review_count: number;
  detections: ApiDetectionOut[];
}

export interface ApiDocumentOut {
  id: string;
  name: string;
  extension: string;
  mime_type: string;
  size: number;
  sha256: string;
  stage: string;
  uploaded_at: string;
}

export interface ApiUploadResponse {
  status: string;
  duplicate: boolean;
  message: string;
  document: ApiDocumentOut;
}

export interface ApiAuditLogOut {
  id: string;
  timestamp: string;
  action: string;
  severity: AuditEvent['severity'];
  document_id?: string | null;
  document_name?: string | null;
  detail: string;
}

export class ZGuardApiError extends Error {
  status: number;
  constructor(message: string, status = 0) {
    super(message);
    this.name = 'ZGuardApiError';
    this.status = status;
  }
}

export function createZGuardApi(baseUrl: string) {
  const normalizedBase = baseUrl.replace(/\/+$/, '');

  async function request<T>(path: string, init?: RequestInit): Promise<T> {
    const url = `${normalizedBase}${path}`;
    const response = await fetch(url, {
      ...init,
      headers: {
        ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
        ...init?.headers,
      },
    });

    if (!response.ok) {
      let detail = response.statusText;
      try {
        const body = (await response.json()) as { detail?: string };
        if (body.detail) detail = body.detail;
      } catch {
        detail = (await response.text().catch(() => response.statusText)) || response.statusText;
      }
      throw new ZGuardApiError(detail || `HTTP ${response.status}`, response.status);
    }

    return (await response.json()) as T;
  }

  return {
    checkHealth: () => request<ApiHealthResponse>('/api/v1/health'),
    uploadDocument: (file: File) => {
      const formData = new FormData();
      formData.append('file', file);
      return request<ApiUploadResponse>('/api/v1/documents/upload', {
        method: 'POST',
        body: formData,
      });
    },
    listDocuments: () => request<ApiDocumentOut[]>('/api/v1/documents'),
    deleteDocument: (documentId: string) =>
      request<{ status: string; id: string }>(
        `/api/v1/documents/${encodeURIComponent(documentId)}`,
        { method: 'DELETE' }
      ),
    clearWorkspace: () =>
      request<{ status: string; removed: number }>('/api/v1/documents', { method: 'DELETE' }),
    listAuditLogs: () => request<ApiAuditLogOut[]>('/api/v1/audit'),
    extractDocument: (documentId: string, options?: ExtractOptions) =>
      request<DocumentExtraction>(
        `/api/v1/documents/${encodeURIComponent(documentId)}/extract`,
        {
          method: 'POST',
          body: JSON.stringify({
            use_cloud_ocr: Boolean(options?.useCloudOcr),
            cloud_consent: Boolean(options?.cloudConsent),
            content_type: options?.contentType ?? 'mixed',
            language: options?.language ?? 'en-IN',
            force: Boolean(options?.force),
          }),
        }
      ),
    updateExtractedPage: (
      documentId: string,
      pageNumber: number,
      text?: string,
      confirmReviewed = true
    ) =>
      request<DocumentExtraction>(
        `/api/v1/documents/${encodeURIComponent(documentId)}/extraction/pages/${pageNumber}`,
        {
          method: 'PATCH',
          body: JSON.stringify({
            text: text ?? null,
            confirm_reviewed: confirmReviewed,
          }),
        }
      ),
    getExtraction: (documentId: string) =>
      request<DocumentExtraction>(
        `/api/v1/documents/${encodeURIComponent(documentId)}/extraction`
      ),
    scanDocument: (documentId: string, categories?: string[], minConfidence = 0) =>
      request<ApiScanResponse>(`/api/v1/documents/${encodeURIComponent(documentId)}/scan`, {
        method: 'POST',
        body: JSON.stringify({ categories: categories ?? null, min_confidence: minConfidence }),
      }),
    getScanResults: (documentId: string) =>
      request<ApiScanResponse>(`/api/v1/documents/${encodeURIComponent(documentId)}/scan`),
    reviewDetection: (
      documentId: string,
      detectionId: string,
      status: DetectionReviewStatus,
      editedReplacement?: string,
      needsReview?: boolean,
      rejectionReason?: string,
      manualBbox?: number[] | null
    ) =>
      request<ApiDetectionOut>(
        `/api/v1/documents/${encodeURIComponent(documentId)}/detections/${encodeURIComponent(detectionId)}`,
        {
          method: 'PATCH',
          body: JSON.stringify({
            status,
            edited_replacement: editedReplacement ?? null,
            needs_review: needsReview ?? null,
            rejection_reason: rejectionReason ?? null,
            ...(manualBbox ? { manual_bbox: manualBbox } : {}),
          }),
        }
      ),
    getPagePreviewUrl: (documentId: string, pageNumber = 1) =>
      `${normalizedBase}/api/v1/documents/${encodeURIComponent(documentId)}/pages/${pageNumber}/preview`,
    translateDocument: (
      documentId: string,
      targetLanguage: string,
      maskBeforeProcessing = true
    ) =>
      request<TranslationResult>(
        `/api/v1/documents/${encodeURIComponent(documentId)}/translate`,
        {
          method: 'POST',
          body: JSON.stringify({
            target_language: targetLanguage,
            mask_before_processing: maskBeforeProcessing,
          }),
        }
      ),
    summarizeDocument: (documentId: string, maskBeforeProcessing = true) =>
      request<SummaryResult>(
        `/api/v1/documents/${encodeURIComponent(documentId)}/summarize`,
        {
          method: 'POST',
          body: JSON.stringify({ mask_before_processing: maskBeforeProcessing }),
        }
      ),
    redactDocument: (
      documentId: string,
      stripMetadata = true,
      variant: 'original' | 'translated' = 'original'
    ) =>
      request<RedactionResult>(
        `/api/v1/documents/${encodeURIComponent(documentId)}/redact?variant=${variant}`,
        {
          method: 'POST',
          body: JSON.stringify({ strip_metadata: stripMetadata }),
        }
      ),
    getOriginalDownloadUrl: (documentId: string) =>
      `${normalizedBase}/api/v1/documents/${encodeURIComponent(documentId)}/file`,
    getRedactedDownloadUrl: (
      documentId: string,
      variant: 'original' | 'translated' = 'original'
    ) =>
      `${normalizedBase}/api/v1/documents/${encodeURIComponent(documentId)}/redacted/download?variant=${variant}`,
    verifyDocument: (
      documentId: string,
      variant: 'original' | 'translated' = 'original'
    ) =>
      request<VerificationReport>(
        `/api/v1/documents/${encodeURIComponent(documentId)}/verify?variant=${variant}`,
        { method: 'POST' }
      ),
    getVerification: (
      documentId: string,
      variant: 'original' | 'translated' = 'original'
    ) =>
      request<VerificationReport>(
        `/api/v1/documents/${encodeURIComponent(documentId)}/verification?variant=${variant}`
      ),
    getWorkspaceReport: () => request<WorkspaceReport>('/api/v1/reports/workspace'),
    getWorkspaceReportPdfUrl: () => `${normalizedBase}/api/v1/reports/workspace/pdf`,
    getDocumentReportPdfUrl: (documentId: string) =>
      `${normalizedBase}/api/v1/reports/documents/${encodeURIComponent(documentId)}/pdf`,
    createShareLink: (payload: ShareLinkCreateInput) =>
      request<ShareLinkCreateResponse>('/api/v1/shares', {
        method: 'POST',
        body: JSON.stringify(payload),
      }),
    listShareLinks: (documentId?: string) => {
      const qs = documentId ? `?document_id=${encodeURIComponent(documentId)}` : '';
      return request<ShareLink[]>(`/api/v1/shares${qs}`);
    },
    revokeShareLink: (shareId: string) =>
      request<ShareLink>(`/api/v1/shares/${encodeURIComponent(shareId)}/revoke`, {
        method: 'POST',
      }),
    getPublicShareInfo: (token: string) =>
      request<SharePublicInfo>(`/api/v1/shares/access/${encodeURIComponent(token)}`),
    downloadSharedDocument: async (
      token: string,
      password?: string
    ): Promise<{ blob: Blob; filename: string; mimeType: string }> => {
      const response = await fetch(
        `${normalizedBase}/api/v1/shares/access/${encodeURIComponent(token)}`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ password: password ?? null }),
        }
      );
      if (!response.ok) {
        let message = `Request failed (${response.status})`;
        try {
          const payload = (await response.json()) as { detail?: string };
          if (payload.detail) message = payload.detail;
        } catch {
          // ignore
        }
        throw new Error(message);
      }
      const disposition = response.headers.get('content-disposition') ?? '';
      const match = /filename="?([^";]+)"?/i.exec(disposition);
      const filename = match?.[1] ?? 'protected-document';
      const blob = await response.blob();
      const mimeType = response.headers.get('content-type') || blob.type || '';
      return { blob, filename, mimeType };
    },
  };
}
