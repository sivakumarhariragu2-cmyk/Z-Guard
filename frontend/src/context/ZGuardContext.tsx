import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type {
  AppSettings,
  AuditEvent,
  BackendConnectionState,
  BackendHealthDetails,
  DetectionReviewStatus,
  DuplicateMatchState,
  ExtractOptions,
  NavSectionId,
  ShareLink,
  ShareLinkCreateInput,
  ShareLinkCreateResponse,
  VerificationCheck,
  WorkspaceReport,
  ZGuardDocument,
} from '../types/zguard';
import {
  computeFileSha256,
  getFileExtension,
  isImageFile,
  isTextReadableFile,
  readTextPreview,
} from '../utils/crypto';
import { createZGuardApi } from '../services/api';
import type { CloudOcrSelectionState } from '../components/ui/CloudOcrConsentControl';

interface ZGuardContextValue {
  activeSection: NavSectionId;
  setActiveSection: (section: NavSectionId) => void;
  documents: ZGuardDocument[];
  activeDocumentId: string | null;
  activeDocument: ZGuardDocument | null;
  selectDocument: (id: string | null) => void;
  duplicateAlert: DuplicateMatchState | null;
  dismissDuplicate: () => void;
  isUploading: boolean;
  uploadError: string | null;
  uploadSuccessMessage: string | null;
  clearUploadMessages: () => void;
  uploadFiles: (files: FileList | File[]) => Promise<void>;
  cloudOcrOptions: CloudOcrSelectionState;
  setCloudOcrOptions: React.Dispatch<React.SetStateAction<CloudOcrSelectionState>>;
  runExtraction: (documentId: string, options?: ExtractOptions) => Promise<void>;
  updateExtractedPageText: (
    documentId: string,
    pageNumber: number,
    text?: string,
    confirmReviewed?: boolean
  ) => Promise<void>;
  runPrivacyScan: (
    documentId: string,
    categories?: string[],
    minConfidence?: number
  ) => Promise<void>;
  runTranslation: (
    documentId: string,
    targetLanguage: string,
    maskBeforeProcessing?: boolean
  ) => Promise<void>;
  runSummarization: (documentId: string, maskBeforeProcessing?: boolean) => Promise<void>;
  runPermanentRedaction: (
    documentId: string,
    stripMetadata?: boolean,
    variant?: 'original' | 'translated'
  ) => Promise<void>;
  runIndependentVerification: (
    documentId: string,
    variant?: 'original' | 'translated'
  ) => Promise<void>;
  downloadOriginalFile: (documentId: string) => void;
  downloadProtectedFile: (
    documentId: string,
    variant?: 'original' | 'translated'
  ) => void;
  deleteDocument: (id: string) => void;
  clearWorkspace: () => void;
  updateDetectionStatus: (
    docId: string,
    detectionId: string,
    status: DetectionReviewStatus,
    editedReplacement?: string,
    rejectionReason?: string,
    manualBbox?: number[] | null
  ) => Promise<void>;
  saveManualDetectionRegion: (
    docId: string,
    detectionId: string,
    manualBbox: number[]
  ) => Promise<void>;
  highlightedDetectionId: string | null;
  highlightedPageNumber: number | null;
  setHighlightedDetectionId: (id: string | null) => void;
  navigateToDetectionReview: (
    documentId: string,
    detectionId?: string | null,
    pageNumber?: number | null
  ) => void;
  regenerateAndVerifyProtection: (documentId: string) => Promise<void>;
  auditLogs: AuditEvent[];
  shareLinks: ShareLink[];
  refreshShareLinks: (documentId?: string) => Promise<void>;
  createShareLink: (input: ShareLinkCreateInput) => Promise<ShareLinkCreateResponse>;
  revokeShareLink: (shareId: string) => Promise<void>;
  workspaceReport: WorkspaceReport | null;
  refreshWorkspaceData: () => Promise<void>;
  recordAuditEvent: (
    action: string,
    severity: AuditEvent['severity'],
    detail: string,
    doc?: Pick<ZGuardDocument, 'id' | 'name'>
  ) => void;
  backendState: BackendConnectionState;
  backendHealthDetails: BackendHealthDetails | null;
  checkBackendHealth: () => Promise<void>;
  settings: AppSettings;
  updateSettings: (partial: Partial<AppSettings>) => void;
  isSettingsOpen: boolean;
  setIsSettingsOpen: (open: boolean) => void;
  settingsTab: 'general' | 'diagnostics';
  setSettingsTab: (tab: 'general' | 'diagnostics') => void;
}

const DEFAULT_API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL ??
  (import.meta.env.DEV || import.meta.env.MODE === 'test' ? 'http://127.0.0.1:8000' : '');

const DEFAULT_SETTINGS: AppSettings = {
  apiBaseUrl: DEFAULT_API_BASE_URL,
  autoComputeSha256: true,
  strictVerificationGate: true,
  defaultMaskingToken: '[REDACTED]',
  preferredLanguage: 'en',
};

function createInitialVerificationChecks(): VerificationCheck[] {
  return [
    {
      id: 'chk-integrity',
      name: 'Redaction Integrity Verification',
      description: 'Verifies permanent pixel/glyph removal in output artifact.',
      status: 'awaiting_backend',
      evidence: null,
    },
    {
      id: 'chk-residual',
      name: 'Residual Sensitive-Data Scan',
      description: 'Re-scans redacted document to confirm zero leftover PII/secrets.',
      status: 'awaiting_backend',
      evidence: null,
    },
    {
      id: 'chk-metadata',
      name: 'Metadata & Hidden Layer Inspection',
      description: 'Inspects EXIF, author tags, revision history, and annotations.',
      status: 'awaiting_backend',
      evidence: null,
    },
    {
      id: 'chk-recovery',
      name: 'Recovery & Text-Extraction Check',
      description: 'Tests whether masked text can be recovered via copy/OCR.',
      status: 'awaiting_backend',
      evidence: null,
    },
  ];
}

const ZGuardContext = createContext<ZGuardContextValue | null>(null);

export const ZGuardProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [activeSection, setActiveSection] = useState<NavSectionId>('dashboard');
  const [documents, setDocuments] = useState<ZGuardDocument[]>([]);
  const [activeDocumentId, setActiveDocumentId] = useState<string | null>(null);
  const [highlightedDetectionId, setHighlightedDetectionId] = useState<string | null>(null);
  const [highlightedPageNumber, setHighlightedPageNumber] = useState<number | null>(null);
  const [duplicateAlert, setDuplicateAlert] = useState<DuplicateMatchState | null>(null);
  const [isUploading, setIsUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [uploadSuccessMessage, setUploadSuccessMessage] = useState<string | null>(null);
  const [auditLogs, setAuditLogs] = useState<AuditEvent[]>([
    {
      id: 'evt-init',
      timestamp: new Date().toISOString(),
      action: 'WORKSPACE_INITIALIZED',
      severity: 'info',
      detail: 'Z-Guard workspace initialized. Ready for local document ingestion and SHA-256 verification.',
    },
  ]);
  const [backendState, setBackendState] = useState<BackendConnectionState>('not_configured');
  const [backendHealthDetails, setBackendHealthDetails] = useState<BackendHealthDetails | null>(
    null
  );
  const [shareLinks, setShareLinks] = useState<ShareLink[]>([]);
  const [workspaceReport, setWorkspaceReport] = useState<WorkspaceReport | null>(null);
  const [settings, setSettings] = useState<AppSettings>(DEFAULT_SETTINGS);
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const [settingsTab, setSettingsTab] = useState<'general' | 'diagnostics'>('general');
  const [cloudOcrOptions, setCloudOcrOptions] = useState<CloudOcrSelectionState>({
    useCloudOcr: false,
    cloudConsent: false,
    contentType: 'mixed',
  });

  const recordAuditEvent = useCallback(
    (
      action: string,
      severity: AuditEvent['severity'],
      detail: string,
      doc?: Pick<ZGuardDocument, 'id' | 'name'>
    ) => {
      setAuditLogs((prev) => [
        {
          id: `evt-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
          timestamp: new Date().toISOString(),
          action,
          severity,
          detail,
          documentId: doc?.id,
          documentName: doc?.name,
        },
        ...prev,
      ]);
    },
    []
  );

  const activeDocument = useMemo(
    () => documents.find((d) => d.id === activeDocumentId) ?? null,
    [documents, activeDocumentId]
  );

  const clearUploadMessages = useCallback(() => {
    setUploadError(null);
    setUploadSuccessMessage(null);
  }, []);

  const dismissDuplicate = useCallback(() => {
    setDuplicateAlert(null);
  }, []);

  const refreshWorkspaceData = useCallback(async () => {
    try {
      const api = createZGuardApi(settings.apiBaseUrl);
      const [docsOut, logsOut, reportOut, sharesOut] = await Promise.all([
        api.listDocuments(),
        api.listAuditLogs(),
        api.getWorkspaceReport(),
        api.listShareLinks().catch(() => [] as ShareLink[]),
      ]);

      setShareLinks(sharesOut);
      setWorkspaceReport(reportOut);
      setAuditLogs(
        logsOut.map((l) => ({
          id: l.id,
          timestamp: l.timestamp,
          action: l.action,
          severity: l.severity,
          documentId: l.document_id ?? undefined,
          documentName: l.document_name ?? undefined,
          detail: l.detail,
        }))
      );

      setDocuments((prev) =>
        docsOut.map((d) => {
          const existing = prev.find((p) => p.id === d.id);
          return (
            existing ?? {
              id: d.id,
              name: d.name,
              size: d.size,
              mimeType: d.mime_type,
              extension: d.extension,
              sha256: d.sha256,
              uploadedAt: d.uploaded_at,
              stage: d.stage as ZGuardDocument['stage'],
              textPreview: null,
              objectUrl: null,
              extractionNote: 'Ready for text extraction and privacy analysis.',
              detections: [],
              verificationChecks: createInitialVerificationChecks(),
              backendSynced: true,
            }
          );
        })
      );
      if (docsOut.length > 0 && !activeDocumentId) {
        setActiveDocumentId(docsOut[0].id);
      }

      // Hydrate active document's persisted extraction, scan, and verification on refresh
      const targetId = activeDocumentId ?? docsOut[0]?.id;
      if (targetId) {
        const [extRes, scanRes, verRes, trVerRes] = await Promise.all([
          api.getExtraction(targetId).catch(() => null),
          api.getScanResults(targetId).catch(() => null),
          api.getVerification(targetId).catch(() => null),
          api.getVerification(targetId, 'translated').catch(() => null),
        ]);
        setDocuments((prev) =>
          prev.map((doc) => {
            if (doc.id !== targetId) return doc;
            return {
              ...doc,
              extraction: extRes ?? doc.extraction,
              textPreview: extRes?.full_text ?? doc.textPreview,
              detections: scanRes
                ? scanRes.detections.map((det) => ({
                    id: det.id,
                    category: det.category,
                    label: det.label,
                    valuePreview: det.value_preview,
                    confidence: det.confidence,
                    riskLevel: det.risk_level,
                    status: det.status,
                    editedReplacement: det.edited_replacement ?? undefined,
                    rejectionReason: det.rejection_reason ?? undefined,
                    location: det.location,
                    pageNumber: det.page_number,
                    detectionMethod: det.detection_method,
                    needsReview: det.needs_review,
                    manualBbox: det.manual_bbox ?? null,
                    visualBbox: det.visual_bbox ?? null,
                    hasVisualBbox: Boolean(det.has_visual_bbox),
                  }))
                : doc.detections,
              verificationReport: verRes ?? doc.verificationReport,
              verificationChecks: verRes ? verRes.checks : doc.verificationChecks,
              translatedVerificationReport: trVerRes ?? doc.translatedVerificationReport,
            };
          })
        );
      }
    } catch {
      // Ignore if backend is offline
    }
  }, [settings.apiBaseUrl, activeDocumentId]);

  const uploadFiles = useCallback(
    async (fileList: FileList | File[]) => {
      const files = Array.from(fileList);
      if (files.length === 0) return;

      setIsUploading(true);
      setUploadError(null);
      setUploadSuccessMessage(null);
      setDuplicateAlert(null);

      try {
        let addedCount = 0;
        let lastAddedId: string | null = null;
        const currentDocs = [...documents];

        for (const file of files) {
          if (file.size === 0) {
            setUploadError(`"${file.name}" is an empty (0-byte) file and was skipped.`);
            recordAuditEvent('UPLOAD_SKIPPED', 'warning', `Skipped empty file "${file.name}".`);
            continue;
          }

          const sha256 = await computeFileSha256(file);
          const duplicate = currentDocs.find((d) => d.sha256 === sha256);

          if (duplicate) {
            setDuplicateAlert({
              incomingFileName: file.name,
              incomingFileSize: file.size,
              sha256,
              existingDocument: duplicate,
              detectedAt: new Date().toISOString(),
            });
            setActiveDocumentId(duplicate.id);
            recordAuditEvent(
              'DUPLICATE_DETECTED',
              'warning',
              `SHA-256 match for "${file.name}" against existing document "${duplicate.name}".`,
              { id: duplicate.id, name: duplicate.name }
            );
            continue;
          }

          let textPreview: string | null = null;
          let objectUrl: string | null = null;
          let extractionNote = 'Ready for text extraction.';

          if (isTextReadableFile(file)) {
            textPreview = await readTextPreview(file);
            extractionNote = 'Text preview loaded. Run extraction & privacy scan to continue.';
          } else if (isImageFile(file)) {
            objectUrl = URL.createObjectURL(file);
            extractionNote = 'Image preview loaded. Select Local Processing or Cloud OCR to extract text.';
          }

          if (backendState === 'connected') {
            const api = createZGuardApi(settings.apiBaseUrl);
            const res = await api.uploadDocument(file);
            if (res.duplicate) {
              const existingLocal =
                currentDocs.find((d) => d.id === res.document.id) ?? {
                  id: res.document.id,
                  name: res.document.name,
                  size: res.document.size,
                  mimeType: res.document.mime_type,
                  extension: res.document.extension,
                  sha256: res.document.sha256,
                  uploadedAt: res.document.uploaded_at,
                  stage: res.document.stage as ZGuardDocument['stage'],
                  textPreview,
                  objectUrl,
                  extractionNote,
                  detections: [],
                  verificationChecks: createInitialVerificationChecks(),
                  backendSynced: true,
                };
              setDuplicateAlert({
                incomingFileName: file.name,
                incomingFileSize: file.size,
                sha256: res.document.sha256,
                existingDocument: existingLocal,
                detectedAt: new Date().toISOString(),
              });
              setActiveDocumentId(existingLocal.id);
              recordAuditEvent(
                'DUPLICATE_DETECTED',
                'warning',
                `Backend SHA-256 match for "${file.name}" against "${existingLocal.name}".`,
                { id: existingLocal.id, name: existingLocal.name }
              );
              continue;
            }

            const syncedDoc: ZGuardDocument = {
              id: res.document.id,
              name: res.document.name,
              size: res.document.size,
              mimeType: res.document.mime_type,
              extension: res.document.extension,
              sha256: res.document.sha256,
              uploadedAt: res.document.uploaded_at,
              stage: res.document.stage as ZGuardDocument['stage'],
              textPreview,
              objectUrl,
              extractionNote,
              detections: [],
              verificationChecks: createInitialVerificationChecks(),
              backendSynced: true,
            };
            currentDocs.unshift(syncedDoc);
            addedCount += 1;
            lastAddedId = syncedDoc.id;
            recordAuditEvent(
              'DOCUMENT_INGESTED',
              'success',
              `Uploaded "${syncedDoc.name}" (${syncedDoc.size} bytes) to backend.`,
              { id: syncedDoc.id, name: syncedDoc.name }
            );
            continue;
          }

          const newDoc: ZGuardDocument = {
            id: `doc-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
            name: file.name,
            size: file.size,
            mimeType: file.type || 'application/octet-stream',
            extension: getFileExtension(file.name) || 'bin',
            sha256,
            uploadedAt: new Date().toISOString(),
            stage: textPreview ? 'extracted' : 'duplicate_checked',
            textPreview,
            objectUrl,
            extractionNote,
            detections: [],
            verificationChecks: createInitialVerificationChecks(),
            backendSynced: false,
          };

          currentDocs.unshift(newDoc);
          addedCount += 1;
          lastAddedId = newDoc.id;

          recordAuditEvent(
            'DOCUMENT_INGESTED',
            'success',
            `Ingested "${file.name}" (${file.size} bytes) with SHA-256 ${sha256.slice(0, 12)}…`,
            { id: newDoc.id, name: newDoc.name }
          );
        }

        setDocuments(currentDocs);
        if (lastAddedId) {
          setActiveDocumentId(lastAddedId);
        }
        if (addedCount > 0) {
          setUploadSuccessMessage(
            `${addedCount} document${addedCount > 1 ? 's' : ''} ingested and verified for SHA-256 uniqueness.`
          );
        }
        if (backendState === 'connected') {
          void refreshWorkspaceData();
        }
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Failed to process selected file.';
        setUploadError(message);
        recordAuditEvent('UPLOAD_ERROR', 'error', message);
      } finally {
        setIsUploading(false);
      }
    },
    [documents, recordAuditEvent, backendState, settings.apiBaseUrl]
  );

  const runExtraction = useCallback(
    async (documentId: string, options?: ExtractOptions) => {
      if (backendState !== 'connected') {
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? {
                  ...d,
                  extractionError:
                    'Document processing service is not connected. Reconnect the service to extract text.',
                }
              : d
          )
        );
        return;
      }

      if (options?.useCloudOcr && !options?.cloudConsent) {
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? {
                  ...d,
                  extractionError:
                    'Your explicit consent is required before sending this document to Cloud OCR.',
                }
              : d
          )
        );
        return;
      }

      setDocuments((prev) =>
        prev.map((d) =>
          d.id === documentId ? { ...d, isExtracting: true, extractionError: null } : d
        )
      );

      try {
        const api = createZGuardApi(settings.apiBaseUrl);
        const result = await api.extractDocument(documentId, options);
        const providerNote = result.fallback_used
          ? 'Local Processing (cloud service unavailable fallback)'
          : result.provider_used === 'sarvam_document_ai'
            ? 'Sarvam Cloud OCR'
            : result.method === 'digital'
              ? 'Digital Text Extraction'
              : 'Local Processing';
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? {
                  ...d,
                  isExtracting: false,
                  extractionError: null,
                  extraction: result,
                  stage: 'extracted',
                  textPreview: result.full_text || d.textPreview,
                  extractionNote: `Extracted ${result.total_pages} page(s) via ${providerNote}.`,
                }
              : d
          )
        );
        const docName = documents.find((d) => d.id === documentId)?.name;
        recordAuditEvent(
          'DOCUMENT_EXTRACTED',
          result.needs_review || result.fallback_used ? 'warning' : 'success',
          `Extracted ${result.total_pages} page(s) via ${providerNote} (${result.scripts_detected.join(', ')}).`,
          docName ? { id: documentId, name: docName } : undefined
        );
        void refreshWorkspaceData();
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Extraction failed.';
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId ? { ...d, isExtracting: false, extractionError: message } : d
          )
        );
        recordAuditEvent('EXTRACTION_FAILED', 'error', message);
      }
    },
    [backendState, settings.apiBaseUrl, documents, recordAuditEvent, refreshWorkspaceData]
  );

  const updateExtractedPageText = useCallback(
    async (
      documentId: string,
      pageNumber: number,
      text?: string,
      confirmReviewed = true
    ) => {
      if (backendState !== 'connected') {
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? {
                  ...d,
                  extractionError: 'Document processing service is not connected.',
                }
              : d
          )
        );
        return;
      }

      try {
        const api = createZGuardApi(settings.apiBaseUrl);
        const updated = await api.updateExtractedPage(documentId, pageNumber, text, confirmReviewed);
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? {
                  ...d,
                  extraction: updated,
                  textPreview: updated.full_text || d.textPreview,
                  redaction: text !== undefined ? null : d.redaction,
                  translatedRedaction: text !== undefined ? null : d.translatedRedaction,
                  translation: text !== undefined ? null : d.translation,
                  summary: text !== undefined ? null : d.summary,
                  verificationReport:
                    text !== undefined ? null : d.verificationReport,
                  translatedVerificationReport:
                    text !== undefined ? null : d.translatedVerificationReport,
                  verificationChecks:
                    text !== undefined ? createInitialVerificationChecks() : d.verificationChecks,
                }
              : d
          )
        );
        void refreshWorkspaceData();
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Failed to update OCR text.';
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId ? { ...d, extractionError: message } : d
          )
        );
      }
    },
    [backendState, settings.apiBaseUrl, refreshWorkspaceData]
  );

  const runPrivacyScan = useCallback(
    async (documentId: string, categories?: string[], minConfidence = 0) => {
      if (backendState !== 'connected') {
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? {
                  ...d,
                  scanError:
                    'Document processing service is not connected. Reconnect to run Privacy Scanner.',
                }
              : d
          )
        );
        return;
      }

      setDocuments((prev) =>
        prev.map((d) =>
          d.id === documentId ? { ...d, isScanning: true, scanError: null } : d
        )
      );

      try {
        const api = createZGuardApi(settings.apiBaseUrl);
        const res = await api.scanDocument(documentId, categories, minConfidence);
        const mapped = res.detections.map((det) => ({
          id: det.id,
          category: det.category,
          label: det.label,
          valuePreview: det.value_preview,
          confidence: det.confidence,
          riskLevel: det.risk_level,
          status: det.status,
          editedReplacement: det.edited_replacement ?? undefined,
          rejectionReason: det.rejection_reason ?? undefined,
          location: det.location,
          pageNumber: det.page_number,
          detectionMethod: det.detection_method,
          needsReview: det.needs_review,
          manualBbox: det.manual_bbox ?? null,
          visualBbox: det.visual_bbox ?? null,
          hasVisualBbox: Boolean(det.has_visual_bbox),
        }));

        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? {
                  ...d,
                  isScanning: false,
                  scanError: null,
                  stage: 'scanned',
                  detections: mapped,
                }
              : d
          )
        );

        const docName = documents.find((d) => d.id === documentId)?.name;
        recordAuditEvent(
          'PRIVACY_SCAN_COMPLETED',
          res.needs_review_count > 0 ? 'warning' : 'success',
          `Privacy scan found ${res.total_detections} detection(s) (${res.needs_review_count} flagged for review).`,
          docName ? { id: documentId, name: docName } : undefined
        );
        void refreshWorkspaceData();
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Privacy scan failed.';
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId ? { ...d, isScanning: false, scanError: message } : d
          )
        );
        recordAuditEvent('PRIVACY_SCAN_FAILED', 'error', message);
      }
    },
    [backendState, settings.apiBaseUrl, documents, recordAuditEvent]
  );

  const runTranslation = useCallback(
    async (documentId: string, targetLanguage: string, maskBeforeProcessing = true) => {
      if (backendState !== 'connected') return;
      setDocuments((prev) =>
        prev.map((d) =>
          d.id === documentId ? { ...d, isProtecting: true, protectionError: null } : d
        )
      );
      try {
        const api = createZGuardApi(settings.apiBaseUrl);
        const res = await api.translateDocument(documentId, targetLanguage, maskBeforeProcessing);
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? { ...d, isProtecting: false, translation: res, stage: 'transformed' }
              : d
          )
        );
        recordAuditEvent(
          'DOCUMENT_TRANSLATED',
          'info',
          `Translated document to ${res.target_language_name} (${res.placeholders_preserved} placeholder(s) preserved).`
        );
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Translation failed.';
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId ? { ...d, isProtecting: false, protectionError: message } : d
          )
        );
      }
    },
    [backendState, settings.apiBaseUrl, recordAuditEvent]
  );

  const runSummarization = useCallback(
    async (documentId: string, maskBeforeProcessing = true) => {
      if (backendState !== 'connected') return;
      setDocuments((prev) =>
        prev.map((d) =>
          d.id === documentId ? { ...d, isProtecting: true, protectionError: null } : d
        )
      );
      try {
        const api = createZGuardApi(settings.apiBaseUrl);
        const res = await api.summarizeDocument(documentId, maskBeforeProcessing);
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? { ...d, isProtecting: false, summary: res, stage: 'transformed' }
              : d
          )
        );
        recordAuditEvent(
          'DOCUMENT_SUMMARIZED',
          'info',
          `Generated protected summary (${res.placeholders_preserved} placeholder(s) preserved).`
        );
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Summarization failed.';
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId ? { ...d, isProtecting: false, protectionError: message } : d
          )
        );
      }
    },
    [backendState, settings.apiBaseUrl, recordAuditEvent]
  );

  const runPermanentRedaction = useCallback(
    async (
      documentId: string,
      stripMetadata = true,
      variant: 'original' | 'translated' = 'original'
    ) => {
      if (backendState !== 'connected') return;
      setDocuments((prev) =>
        prev.map((d) =>
          d.id === documentId ? { ...d, isProtecting: true, protectionError: null } : d
        )
      );
      try {
        const api = createZGuardApi(settings.apiBaseUrl);
        const res = await api.redactDocument(documentId, stripMetadata, variant);
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? variant === 'translated'
                ? {
                    ...d,
                    isProtecting: false,
                    translatedRedaction: res,
                    translatedVerificationReport: null,
                  }
                : {
                    ...d,
                    isProtecting: false,
                    redaction: res,
                    verificationReport: null,
                    stage: 'redacted',
                  }
              : d
          )
        );
        recordAuditEvent(
          variant === 'translated' ? 'TRANSLATED_DOCUMENT_REDACTED' : 'DOCUMENT_REDACTED',
          'success',
          variant === 'translated'
            ? `Generated Translated & Redacted Document (PDF) (${res.redacted_regions_count} region(s)).`
            : `Generated Redacted Original Document (${res.redacted_regions_count} region(s)).`
        );
        void refreshWorkspaceData();
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Redaction failed.';
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId ? { ...d, isProtecting: false, protectionError: message } : d
          )
        );
        recordAuditEvent('REDACTION_FAILED', 'error', message);
      }
    },
    [backendState, settings.apiBaseUrl, recordAuditEvent, refreshWorkspaceData]
  );

  const runIndependentVerification = useCallback(
    async (documentId: string, variant: 'original' | 'translated' = 'original') => {
      if (backendState !== 'connected') return;
      setDocuments((prev) =>
        prev.map((d) =>
          d.id === documentId ? { ...d, isVerifying: true, verificationError: null } : d
        )
      );
      try {
        const api = createZGuardApi(settings.apiBaseUrl);
        const res = await api.verifyDocument(documentId, variant);
        const scanRes =
          res.residual_issues && res.residual_issues.length > 0
            ? await api.getScanResults(documentId).catch(() => null)
            : null;
        setDocuments((prev) =>
          prev.map((d) => {
            if (d.id !== documentId) return d;
            const updatedDetections = scanRes
              ? scanRes.detections.map((det) => ({
                  id: det.id,
                  category: det.category,
                  label: det.label,
                  valuePreview: det.value_preview,
                  confidence: det.confidence,
                  riskLevel: det.risk_level,
                  status: det.status,
                  editedReplacement: det.edited_replacement ?? undefined,
                  rejectionReason: det.rejection_reason ?? undefined,
                  location: det.location,
                  pageNumber: det.page_number,
                  detectionMethod: det.detection_method,
                  needsReview: det.needs_review,
                }))
              : d.detections;
            if (variant === 'translated') {
              return {
                ...d,
                isVerifying: false,
                verificationError: null,
                detections: updatedDetections,
                translatedVerificationReport: res,
                translatedRedaction: d.translatedRedaction
                  ? {
                      ...d.translatedRedaction,
                      verified: res.status === 'Verified',
                      verification_status: res.status,
                    }
                  : d.translatedRedaction,
              };
            }
            return {
              ...d,
              isVerifying: false,
              verificationError: null,
              detections: updatedDetections,
              verificationReport: res,
              verificationChecks: res.checks,
              stage: res.status === 'Verified' ? 'verified' : d.stage,
              redaction: d.redaction
                ? {
                    ...d.redaction,
                    verified: res.status === 'Verified',
                    verification_status: res.status,
                  }
                : d.redaction,
            };
          })
        );
        recordAuditEvent(
          variant === 'translated'
            ? 'TRANSLATED_VERIFICATION_COMPLETED'
            : 'VERIFICATION_COMPLETED',
          res.status === 'Verified' ? 'success' : 'error',
          `Independent ${variant} verification result: ${res.status}.`
        );
        void refreshWorkspaceData();
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Verification failed.';
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? { ...d, isVerifying: false, verificationError: message }
              : d
          )
        );
        recordAuditEvent('VERIFICATION_FAILED', 'error', message);
      }
    },
    [backendState, settings.apiBaseUrl, recordAuditEvent, refreshWorkspaceData]
  );

  const downloadOriginalFile = useCallback(
    (documentId: string) => {
      const api = createZGuardApi(settings.apiBaseUrl);
      const url = api.getOriginalDownloadUrl(documentId);
      window.open(url, '_blank', 'noopener,noreferrer');
    },
    [settings.apiBaseUrl]
  );

  const downloadProtectedFile = useCallback(
    (documentId: string, variant: 'original' | 'translated' = 'original') => {
      const api = createZGuardApi(settings.apiBaseUrl);
      const url = api.getRedactedDownloadUrl(documentId, variant);
      window.open(url, '_blank', 'noopener,noreferrer');
    },
    [settings.apiBaseUrl]
  );

  const deleteDocument = useCallback(
    (id: string) => {
      if (backendState === 'connected') {
        const api = createZGuardApi(settings.apiBaseUrl);
        void api.deleteDocument(id).catch(() => {});
      }
      setDocuments((prev) => {
        const target = prev.find((d) => d.id === id);
        if (target?.objectUrl) {
          URL.revokeObjectURL(target.objectUrl);
        }
        if (target) {
          recordAuditEvent(
            'DOCUMENT_DELETED',
            'info',
            `Removed "${target.name}" from workspace.`,
            { id: target.id, name: target.name }
          );
        }
        const remaining = prev.filter((d) => d.id !== id);
        if (activeDocumentId === id) {
          setActiveDocumentId(remaining[0]?.id ?? null);
        }
        return remaining;
      });
    },
    [activeDocumentId, recordAuditEvent, backendState, settings.apiBaseUrl]
  );

  const clearWorkspace = useCallback(() => {
    if (backendState === 'connected') {
      const api = createZGuardApi(settings.apiBaseUrl);
      void api.clearWorkspace().catch(() => {});
    }
    documents.forEach((doc) => {
      if (doc.objectUrl) URL.revokeObjectURL(doc.objectUrl);
    });
    setDocuments([]);
    setActiveDocumentId(null);
    setDuplicateAlert(null);
    setShareLinks([]);
    setUploadError(null);
    setUploadSuccessMessage(null);
    recordAuditEvent('WORKSPACE_CLEARED', 'warning', 'All documents cleared from local workspace.');
  }, [documents, recordAuditEvent, backendState, settings.apiBaseUrl]);

  const regenerateAndVerifyProtection = useCallback(
    async (documentId: string, forceHasApproved?: boolean, forceOriginalRedact?: boolean) => {
      if (backendState !== 'connected') return;
      const targetDoc = documents.find((d) => d.id === documentId);
      if (!targetDoc) return;

      const hasApprovedOrEdited =
        forceHasApproved ??
        targetDoc.detections.some((d) => d.status === 'approved' || d.status === 'edited');
      const shouldUpdateOriginal =
        (Boolean(targetDoc.redaction) || Boolean(forceOriginalRedact)) && hasApprovedOrEdited;
      const shouldUpdateTranslated = Boolean(
        targetDoc.translation || targetDoc.translatedRedaction
      );
      if (!shouldUpdateOriginal && !shouldUpdateTranslated) return;

      setDocuments((prev) =>
        prev.map((d) =>
          d.id === documentId
            ? { ...d, isProtecting: true, isVerifying: true, protectionError: null, verificationError: null }
            : d
        )
      );

      try {
        const api = createZGuardApi(settings.apiBaseUrl);
        let latestRedaction = targetDoc.redaction ?? null;
        let latestVerReport = null;
        let latestTranslation = targetDoc.translation ?? null;
        let latestTranslatedRedaction = targetDoc.translatedRedaction ?? null;
        let latestTranslatedVer = null;

        if (shouldUpdateOriginal) {
          latestRedaction = await api.redactDocument(documentId, true, 'original');
          latestVerReport = await api.verifyDocument(documentId, 'original');
        }

        if (shouldUpdateTranslated) {
          const lang = targetDoc.translation?.target_language || settings.preferredLanguage || 'ta';
          latestTranslation = await api.translateDocument(documentId, lang, true);
          if (targetDoc.translatedRedaction) {
            latestTranslatedRedaction = await api.redactDocument(documentId, true, 'translated');
            latestTranslatedVer = await api.verifyDocument(documentId, 'translated');
          }
        }

        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? {
                  ...d,
                  isProtecting: false,
                  isVerifying: false,
                  redaction: latestRedaction
                    ? {
                        ...latestRedaction,
                        verified: latestVerReport?.status === 'Verified',
                        verification_status: latestVerReport?.status ?? 'Verification Pending',
                      }
                    : d.redaction,
                  verificationReport: latestVerReport ?? d.verificationReport,
                  verificationChecks: latestVerReport ? latestVerReport.checks : d.verificationChecks,
                  translation: latestTranslation,
                  translatedRedaction: latestTranslatedRedaction
                    ? {
                        ...latestTranslatedRedaction,
                        verified: latestTranslatedVer?.status === 'Verified',
                        verification_status: latestTranslatedVer?.status ?? 'Verification Pending',
                      }
                    : d.translatedRedaction,
                  translatedVerificationReport: latestTranslatedVer ?? d.translatedVerificationReport,
                  stage:
                    latestVerReport?.status === 'Verified'
                      ? 'verified'
                      : latestRedaction
                        ? 'redacted'
                        : d.stage,
                }
              : d
          )
        );
        void refreshWorkspaceData();
      } catch (err) {
        const message =
          err instanceof Error ? err.message : 'Failed to regenerate protected artifact.';
        setDocuments((prev) =>
          prev.map((d) =>
            d.id === documentId
              ? { ...d, isProtecting: false, isVerifying: false, protectionError: message }
              : d
          )
        );
      }
    },
    [backendState, documents, settings.apiBaseUrl, settings.preferredLanguage, refreshWorkspaceData]
  );

  const navigateToDetectionReview = useCallback(
    (documentId: string, detectionId?: string | null, pageNumber?: number | null) => {
      setActiveDocumentId(documentId);
      setHighlightedDetectionId(detectionId ?? null);
      setHighlightedPageNumber(pageNumber ?? null);
      setActiveSection('protection');
      if (backendState === 'connected') {
        void refreshWorkspaceData();
      }
    },
    [backendState, refreshWorkspaceData]
  );

  const updateDetectionStatus = useCallback(
    async (
      docId: string,
      detectionId: string,
      status: DetectionReviewStatus,
      editedReplacement?: string,
      rejectionReason?: string,
      manualBbox?: number[] | null
    ) => {
      const targetDoc = documents.find((d) => d.id === docId);
      const nextDetections = targetDoc
        ? targetDoc.detections.map((det) =>
            det.id === detectionId
              ? {
                  ...det,
                  status,
                  needsReview: false,
                  editedReplacement: editedReplacement ?? det.editedReplacement,
                  rejectionReason:
                    status === 'rejected'
                      ? (rejectionReason?.trim() || det.rejectionReason)
                      : undefined,
                  ...(manualBbox
                    ? {
                        manualBbox,
                        visualBbox: manualBbox,
                        hasVisualBbox: true,
                      }
                    : {}),
                }
              : det
          )
        : [];
      const remainingPending = nextDetections.filter((d) => d.status === 'pending').length;

      setDocuments((prev) =>
        prev.map((doc) => {
          if (doc.id !== docId) return doc;
          return {
            ...doc,
            stage: doc.stage === 'scanned' || doc.stage === 'verified' ? 'reviewed' : doc.stage,
            verificationReport: null,
            translatedVerificationReport: null,
            detections: doc.detections.map((det) =>
              det.id === detectionId
                ? {
                    ...det,
                    status,
                    needsReview: false,
                    editedReplacement: editedReplacement ?? det.editedReplacement,
                    rejectionReason:
                      status === 'rejected'
                        ? (rejectionReason?.trim() || det.rejectionReason)
                        : undefined,
                    ...(manualBbox
                      ? {
                          manualBbox,
                          visualBbox: manualBbox,
                          hasVisualBbox: true,
                        }
                      : {}),
                  }
                : det
            ),
          };
        })
      );

      if (backendState === 'connected') {
        const api = createZGuardApi(settings.apiBaseUrl);
        try {
          await api.reviewDetection(
            docId,
            detectionId,
            status,
            editedReplacement,
            false,
            rejectionReason,
            manualBbox
          );
          const hasApprovedAfter = nextDetections.some(
            (d) => d.status === 'approved' || d.status === 'edited'
          );
          if (
            targetDoc &&
            status !== 'pending' &&
            remainingPending === 0 &&
            (targetDoc.redaction || targetDoc.translatedRedaction || hasApprovedAfter)
          ) {
            await regenerateAndVerifyProtection(docId, hasApprovedAfter, true);
          } else {
            void refreshWorkspaceData();
          }
        } catch (err) {
          const message = err instanceof Error ? err.message : 'Failed to save review decision.';
          setDocuments((prev) =>
            prev.map((d) => (d.id === docId ? { ...d, protectionError: message } : d))
          );
        }
      }
    },
    [
      backendState,
      documents,
      settings.apiBaseUrl,
      regenerateAndVerifyProtection,
      refreshWorkspaceData,
    ]
  );

  const saveManualDetectionRegion = useCallback(
    async (docId: string, detectionId: string, manualBbox: number[]) => {
      await updateDetectionStatus(docId, detectionId, 'approved', undefined, undefined, manualBbox);
    },
    [updateDetectionStatus]
  );

  useEffect(() => {
    // Probe backend health on startup and hydrate persisted workspace if online
    let cancelled = false;
    const api = createZGuardApi(settings.apiBaseUrl);
    api
      .checkHealth()
      .then((health) => {
        if (cancelled) return;
        setBackendState('connected');
        setBackendHealthDetails({ ...health, checkedAt: new Date().toISOString() });
        void refreshWorkspaceData();
      })
      .catch(() => {
        if (cancelled) return;
        setBackendState('unreachable');
      });
    return () => {
      cancelled = true;
    };
  }, [settings.apiBaseUrl, refreshWorkspaceData]);

  const checkBackendHealth = useCallback(async () => {
    setBackendState('checking');
    try {
      const api = createZGuardApi(settings.apiBaseUrl);
      const health = await api.checkHealth();
      setBackendState('connected');
      setBackendHealthDetails({
        ...health,
        checkedAt: new Date().toISOString(),
      });
      recordAuditEvent(
        'PROCESSING_SERVICE_CONNECTED',
        'success',
        `Connected to Z-Guard processing service v${health.version}.`
      );
    } catch {
      setBackendState('unreachable');
      setBackendHealthDetails(null);
      recordAuditEvent(
        'PROCESSING_SERVICE_UNREACHABLE',
        'warning',
        'Document processing service unreachable. Operating in local preview mode.'
      );
    }
  }, [settings.apiBaseUrl, recordAuditEvent]);

  const updateSettings = useCallback((partial: Partial<AppSettings>) => {
    setSettings((prev) => ({ ...prev, ...partial }));
  }, []);

  const refreshShareLinks = useCallback(
    async (documentId?: string) => {
      if (backendState !== 'connected') return;
      const api = createZGuardApi(settings.apiBaseUrl);
      const links = await api.listShareLinks(documentId);
      setShareLinks(links);
    },
    [backendState, settings.apiBaseUrl]
  );

  const createShareLink = useCallback(
    async (input: ShareLinkCreateInput): Promise<ShareLinkCreateResponse> => {
      const api = createZGuardApi(settings.apiBaseUrl);
      const created = await api.createShareLink(input);
      await refreshWorkspaceData();
      return created;
    },
    [settings.apiBaseUrl, refreshWorkspaceData]
  );

  const revokeShareLink = useCallback(
    async (shareId: string): Promise<void> => {
      const api = createZGuardApi(settings.apiBaseUrl);
      await api.revokeShareLink(shareId);
      await refreshWorkspaceData();
    },
    [settings.apiBaseUrl, refreshWorkspaceData]
  );

  const value: ZGuardContextValue = {
    activeSection,
    setActiveSection,
    documents,
    activeDocumentId,
    activeDocument,
    selectDocument: setActiveDocumentId,
    duplicateAlert,
    dismissDuplicate,
    isUploading,
    uploadError,
    uploadSuccessMessage,
    clearUploadMessages,
    uploadFiles,
    cloudOcrOptions,
    setCloudOcrOptions,
    runExtraction,
    updateExtractedPageText,
    runPrivacyScan,
    runTranslation,
    runSummarization,
    runPermanentRedaction,
    runIndependentVerification,
    downloadOriginalFile,
    downloadProtectedFile,
    deleteDocument,
    clearWorkspace,
    updateDetectionStatus,
    saveManualDetectionRegion,
    highlightedDetectionId,
    highlightedPageNumber,
    setHighlightedDetectionId,
    navigateToDetectionReview,
    regenerateAndVerifyProtection,
    auditLogs,
    shareLinks,
    refreshShareLinks,
    createShareLink,
    revokeShareLink,
    workspaceReport,
    refreshWorkspaceData,
    recordAuditEvent,
    backendState,
    backendHealthDetails,
    checkBackendHealth,
    settings,
    updateSettings,
    isSettingsOpen,
    setIsSettingsOpen,
    settingsTab,
    setSettingsTab,
  };

  return <ZGuardContext.Provider value={value}>{children}</ZGuardContext.Provider>;
};

export function useZGuard(): ZGuardContextValue {
  const ctx = useContext(ZGuardContext);
  if (!ctx) {
    throw new Error('useZGuard must be used within ZGuardProvider');
  }
  return ctx;
}
