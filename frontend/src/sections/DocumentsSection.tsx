import React, { useRef, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  CopyCheck,
  FileText,
  Loader2,
  Trash2,
  UploadCloud,
  X,
} from 'lucide-react';
import { useZGuard } from '../context/ZGuardContext';
import { GlassCard } from '../components/ui/GlassCard';
import { StatusBadge } from '../components/ui/StatusBadge';
import { EmptyState } from '../components/ui/EmptyState';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';
import { CloudOcrConsentControl } from '../components/ui/CloudOcrConsentControl';
import { SUPPORTED_FORMATS, formatBytes, formatTimestamp, shortHash } from '../utils/format';

export const DocumentsSection: React.FC = () => {
  const {
    documents,
    activeDocument,
    selectDocument,
    uploadFiles,
    isUploading,
    uploadError,
    uploadSuccessMessage,
    clearUploadMessages,
    duplicateAlert,
    dismissDuplicate,
    deleteDocument,
    clearWorkspace,
    cloudOcrOptions,
    setCloudOcrOptions,
    runExtraction,
    backendHealthDetails,
    setActiveSection,
  } = useZGuard();

  const fileInputRef = useRef<HTMLInputElement>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [deleteTargetId, setDeleteTargetId] = useState<string | null>(null);
  const [confirmClearOpen, setConfirmClearOpen] = useState(false);

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
    if (e.dataTransfer.files.length > 0) {
      void uploadFiles(e.dataTransfer.files);
    }
  };

  return (
    <div className="space-y-6">
      {/* Upload Dropzone */}
      <GlassCard accent={isDragging ? 'cyan' : 'none'} className="p-6">
        <div
          onDragOver={(e) => {
            e.preventDefault();
            setIsDragging(true);
          }}
          onDragLeave={() => setIsDragging(false)}
          onDrop={handleDrop}
          className={`relative flex flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 py-10 text-center transition ${
            isDragging
              ? 'border-cyan-400 bg-cyan-500/10'
              : 'border-slate-700/80 bg-slate-900/40 hover:border-cyan-500/50'
          }`}
        >
          <input
            ref={fileInputRef}
            type="file"
            multiple
            className="hidden"
            onChange={(e) => {
              if (e.target.files) {
                void uploadFiles(e.target.files);
                e.target.value = '';
              }
            }}
          />
          <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl border border-cyan-500/30 bg-cyan-500/10 text-cyan-300">
            {isUploading ? (
              <Loader2 className="h-6 w-6 animate-spin" />
            ) : (
              <UploadCloud className="h-6 w-6" />
            )}
          </div>
          <h2 className="text-base font-semibold text-white">
            {isUploading
              ? 'Computing SHA-256 Fingerprint & Ingesting...'
              : 'Drag & Drop Documents Here'}
          </h2>
          <p className="mt-1 max-w-lg text-xs text-slate-400">
            Files are hashed locally using Web Crypto SHA-256 for instant duplicate detection before
            extraction and privacy scanning.
          </p>
          <button
            type="button"
            disabled={isUploading}
            onClick={() => fileInputRef.current?.click()}
            className="mt-4 rounded-lg border border-cyan-500/40 bg-cyan-500/20 px-4 py-2 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/30 disabled:opacity-50"
          >
            Select Files from Computer
          </button>
        </div>

        {/* Supported Formats */}
        <div className="mt-5 grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
          {SUPPORTED_FORMATS.map((fmt) => (
            <div
              key={fmt.ext}
              className="rounded-lg border border-slate-800/90 bg-slate-900/60 px-3 py-2"
            >
              <div className="font-mono text-xs font-semibold text-cyan-300">{fmt.ext}</div>
              <div className="text-[11px] text-slate-300">{fmt.label}</div>
              <div className="text-[10px] text-slate-500">{fmt.mode}</div>
            </div>
          ))}
        </div>
      </GlassCard>

      {/* Feedback States */}
      {uploadError && (
        <div className="flex items-center justify-between gap-3 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>{uploadError}</span>
          </div>
          <button type="button" onClick={clearUploadMessages} aria-label="Dismiss error">
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {uploadSuccessMessage && (
        <div className="flex items-center justify-between gap-3 rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-200">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
            <span>{uploadSuccessMessage}</span>
          </div>
          <button type="button" onClick={clearUploadMessages} aria-label="Dismiss message">
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* Duplicate Document Detected State */}
      {duplicateAlert && (
        <GlassCard accent="violet" className="border-amber-500/40 bg-amber-500/5 p-5">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="flex items-start gap-3">
              <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-amber-500/40 bg-amber-500/15 text-amber-300">
                <CopyCheck className="h-5 w-5" />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <h3 className="text-sm font-semibold text-amber-200">
                    Duplicate Document Detected
                  </h3>
                  <StatusBadge label="SHA-256 Match" tone="amber" />
                </div>
                <p className="mt-1 text-xs text-slate-300">
                  <span className="font-medium text-white">{duplicateAlert.incomingFileName}</span>{' '}
                  ({formatBytes(duplicateAlert.incomingFileSize)}) has the exact same SHA-256
                  digest as existing document{' '}
                  <span className="font-medium text-cyan-300">
                    {duplicateAlert.existingDocument.name}
                  </span>
                  . Duplicate ingestion was prevented.
                </p>
                <p className="mt-1.5 font-mono text-[11px] text-slate-400">
                  SHA-256: {duplicateAlert.sha256}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={dismissDuplicate}
              className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
            >
              Dismiss
            </button>
          </div>
        </GlassCard>
      )}

      {/* Library + Details Split */}
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-5">
        {/* Document Library */}
        <GlassCard className="p-5 xl:col-span-3">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-white">
                Document Library ({documents.length})
              </h2>
              <p className="text-xs text-slate-400">
                Manage ingested documents and workspace storage
              </p>
            </div>
            {documents.length > 0 && (
              <button
                type="button"
                onClick={() => setConfirmClearOpen(true)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300 transition hover:bg-rose-500/20"
              >
                <Trash2 className="h-3.5 w-3.5" />
                Clear Workspace
              </button>
            )}
          </div>

          {documents.length === 0 ? (
            <EmptyState
              icon={FileText}
              title="Document library is empty"
              description="Drop files above or click Select Files to ingest your first document."
            />
          ) : (
            <div className="space-y-2.5">
              {documents.map((doc) => {
                const isSelected = activeDocument?.id === doc.id;
                return (
                  <div
                    key={doc.id}
                    onClick={() => selectDocument(doc.id)}
                    className={`flex cursor-pointer items-center justify-between gap-3 rounded-xl border p-3.5 transition ${
                      isSelected
                        ? 'border-cyan-400/50 bg-cyan-500/10'
                        : 'border-slate-800 bg-slate-900/50 hover:border-slate-700'
                    }`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <span className="truncate text-sm font-medium text-white">{doc.name}</span>
                        <StatusBadge label={doc.stage.replace('_', ' ')} tone="cyan" />
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
                        <span>{formatBytes(doc.size)}</span>
                        <span>•</span>
                        <span className="font-mono">{shortHash(doc.sha256, 10)}</span>
                        <span>•</span>
                        <span>{formatTimestamp(doc.uploadedAt)}</span>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        setDeleteTargetId(doc.id);
                      }}
                      className="rounded-lg p-2 text-slate-400 transition hover:bg-rose-500/15 hover:text-rose-300"
                      aria-label={`Delete ${doc.name}`}
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </GlassCard>

        {/* Document Details & Preview */}
        <GlassCard className="p-5 xl:col-span-2">
          <h2 className="text-sm font-semibold text-white">Document Details & Preview</h2>
          {!activeDocument ? (
            <div className="mt-4">
              <EmptyState
                icon={FileText}
                title="No document selected"
                description="Select a document from the library to inspect its metadata, SHA-256 digest, and preview."
              />
            </div>
          ) : (
            <div className="mt-4 space-y-4">
              <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 text-xs">
                <div className="flex justify-between gap-2">
                  <span className="text-slate-400">Filename</span>
                  <span className="truncate font-medium text-white">{activeDocument.name}</span>
                </div>
                <div className="flex justify-between gap-2">
                  <span className="text-slate-400">MIME / Size</span>
                  <span className="text-slate-200">
                    {activeDocument.mimeType} • {formatBytes(activeDocument.size)}
                  </span>
                </div>
                <div>
                  <span className="text-slate-400">SHA-256 Digest</span>
                  <p className="mt-1 break-all rounded bg-slate-950/80 p-2 font-mono text-[11px] text-cyan-300">
                    {activeDocument.sha256}
                  </p>
                </div>
                <div className="flex justify-between gap-2 pt-1">
                  <span className="text-slate-400">Processing Status</span>
                  <StatusBadge label={activeDocument.stage.replace('_', ' ')} tone="violet" />
                </div>
              </div>

              {/* Extraction Action & Status */}
              <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/50 p-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="font-medium text-slate-200">Text Extraction &amp; OCR</div>
                    <div className="text-[11px] text-slate-400">
                      {activeDocument.extraction
                        ? `${activeDocument.extraction.total_pages} page(s) • ${
                            activeDocument.extraction.fallback_used
                              ? 'Local OCR fallback'
                              : activeDocument.extraction.provider_used === 'sarvam_document_ai'
                                ? 'Sarvam Cloud OCR'
                                : activeDocument.extraction.method.toUpperCase()
                          }`
                        : activeDocument.extractionNote}
                    </div>
                  </div>
                  <button
                    type="button"
                    disabled={
                      activeDocument.isExtracting ||
                      (cloudOcrOptions.useCloudOcr && !cloudOcrOptions.cloudConsent)
                    }
                    onClick={() =>
                      void runExtraction(activeDocument.id, {
                        useCloudOcr: cloudOcrOptions.useCloudOcr,
                        cloudConsent: cloudOcrOptions.cloudConsent,
                        contentType: cloudOcrOptions.contentType,
                        language: 'en-IN',
                        force: Boolean(activeDocument.extraction),
                      })
                    }
                    className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-200 transition hover:bg-cyan-500/25 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {activeDocument.isExtracting ? (
                      <>
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        {cloudOcrOptions.useCloudOcr
                          ? 'Processing Cloud OCR...'
                          : 'Extracting Text...'}
                      </>
                    ) : activeDocument.extractionError ? (
                      'Retry Extraction'
                    ) : activeDocument.extraction ? (
                      'Re-run Extraction'
                    ) : (
                      'Extract Text & OCR'
                    )}
                  </button>
                </div>

                <CloudOcrConsentControl
                  useCloudOcr={cloudOcrOptions.useCloudOcr}
                  cloudConsent={cloudOcrOptions.cloudConsent}
                  contentType={cloudOcrOptions.contentType}
                  sarvamConfigured={backendHealthDetails?.sarvam_configured}
                  retentionNotice={backendHealthDetails?.sarvam_retention_notice}
                  onChange={setCloudOcrOptions}
                />
              </div>

              {activeDocument.extractionError && (
                <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
                  {activeDocument.extractionError}
                </div>
              )}

              {/* Preview Box */}
              <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                <div className="mb-2 flex items-center justify-between text-xs">
                  <span className="font-medium text-slate-300">Content Preview</span>
                  <button
                    type="button"
                    onClick={() => setActiveSection('scanner')}
                    className="font-medium text-cyan-300 hover:text-cyan-200"
                  >
                    Open in Privacy Scanner →
                  </button>
                </div>
                {activeDocument.textPreview ? (
                  <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-slate-300">
                    {activeDocument.textPreview}
                  </pre>
                ) : activeDocument.objectUrl ? (
                  <img
                    src={activeDocument.objectUrl}
                    alt={activeDocument.name}
                    className="max-h-64 w-full rounded-lg object-contain"
                  />
                ) : (
                  <p className="py-6 text-center text-xs text-slate-400">
                    {activeDocument.extractionNote}
                  </p>
                )}
              </div>
            </div>
          )}
        </GlassCard>
      </div>

      {/* Confirmation Dialogs */}
      <ConfirmDialog
        isOpen={deleteTargetId !== null}
        title="Delete Document"
        description="Are you sure you want to remove this document from the Z-Guard workspace? Any unsaved local state for this file will be cleared."
        confirmLabel="Delete Document"
        onConfirm={() => {
          if (deleteTargetId) deleteDocument(deleteTargetId);
          setDeleteTargetId(null);
        }}
        onCancel={() => setDeleteTargetId(null)}
      />

      <ConfirmDialog
        isOpen={confirmClearOpen}
        title="Clear Entire Workspace"
        description={`This will remove all ${documents.length} documents from the current workspace. This action cannot be undone.`}
        confirmLabel="Clear Workspace"
        onConfirm={() => {
          clearWorkspace();
          setConfirmClearOpen(false);
        }}
        onCancel={() => setConfirmClearOpen(false)}
      />
    </div>
  );
};
