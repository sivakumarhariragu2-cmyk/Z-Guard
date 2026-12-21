import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Crop,
  Download,
  Edit3,
  Languages,
  Loader2,
  Lock,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  X,
} from 'lucide-react';
import { useZGuard } from '../context/ZGuardContext';
import { createZGuardApi } from '../services/api';
import { GlassCard } from '../components/ui/GlassCard';
import { ManualRegionModal } from '../components/ui/ManualRegionModal';
import { StatusBadge } from '../components/ui/StatusBadge';
import { EmptyState } from '../components/ui/EmptyState';
import type { DetectionItem } from '../types/zguard';

export const ProtectionCenterSection: React.FC = () => {
  const {
    activeDocument,
    setActiveSection,
    backendState,
    settings,
    highlightedDetectionId,
    highlightedPageNumber,
    setHighlightedDetectionId,
    updateDetectionStatus,
    saveManualDetectionRegion,
    updateExtractedPageText,
    regenerateAndVerifyProtection,
    runTranslation,
    runSummarization,
    runPermanentRedaction,
    runIndependentVerification,
    downloadProtectedFile,
  } = useZGuard();

  const [targetLanguage, setTargetLanguage] = useState(settings.preferredLanguage);
  const [maskBeforeAi, setMaskBeforeAi] = useState(true);
  const [stripMetadata, setStripMetadata] = useState(true);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editValue, setEditValue] = useState('');
  const [rejectingId, setRejectingId] = useState<string | null>(null);
  const [rejectReason, setRejectReason] = useState('');
  const [regionModalDet, setRegionModalDet] = useState<DetectionItem | null>(null);
  const [confirmingOcr, setConfirmingOcr] = useState(false);
  const itemRefs = useRef<Record<string, HTMLDivElement | null>>({});

  useEffect(() => {
    if (!highlightedDetectionId) return;
    const el = itemRefs.current[highlightedDetectionId];
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, [highlightedDetectionId, activeDocument?.detections]);

  if (!activeDocument) {
    return (
      <EmptyState
        icon={ShieldAlert}
        title="No active document in Protection Center"
        description="Select or upload a document first to review detections, translate/summarize protected text, or generate permanently redacted PDFs."
        actionLabel="Go to Documents"
        onAction={() => setActiveSection('documents')}
      />
    );
  }

  const approvedCount = activeDocument.detections.filter(
    (d) => d.status === 'approved' || d.status === 'edited'
  ).length;
  const rejectedCount = activeDocument.detections.filter((d) => d.status === 'rejected').length;
  const pendingCount = activeDocument.detections.filter((d) => d.status === 'pending').length;
  const residualIssuesCount =
    (activeDocument.verificationReport?.residual_issues?.length ?? 0) +
    (activeDocument.translatedVerificationReport?.residual_issues?.length ?? 0);
  const showReviewRequiredBanner =
    pendingCount > 0 || Boolean(highlightedDetectionId) || residualIssuesCount > 0;
  const supportsVisualRegion = ['png', 'jpg', 'jpeg', 'pdf'].includes(
    activeDocument.extension.toLowerCase()
  );
  const isOcrBased = (activeDocument.extraction?.pages ?? []).some(
    (p) => p.source === 'ocr' || p.source === 'hybrid'
  );
  const missingRegionMatch = /\[(det-[a-z0-9]+)\]/i.exec(activeDocument.protectionError ?? '');
  const missingRegionDet = missingRegionMatch
    ? activeDocument.detections.find((d) => d.id === missingRegionMatch[1]) ?? null
    : null;
  const previewApi = createZGuardApi(settings.apiBaseUrl);

  const handleConfirmOcrPages = async () => {
    const pagesToConfirm = (activeDocument.extraction?.pages ?? []).filter(
      (p) => (p.source === 'ocr' || p.source === 'hybrid') && !p.ocr_reviewed
    );
    if (pagesToConfirm.length === 0) return;
    setConfirmingOcr(true);
    try {
      for (const p of pagesToConfirm) {
        await updateExtractedPageText(activeDocument.id, p.page_number, undefined, true);
      }
      if (pendingCount === 0 && approvedCount > 0) {
        await regenerateAndVerifyProtection(activeDocument.id);
      }
    } finally {
      setConfirmingOcr(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* Reviewed Document Overview */}
      <GlassCard className="p-5">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <h2 className="text-sm font-semibold text-white">Reviewed Document Overview</h2>
            <p className="text-xs text-slate-400">
              Only approved or edited detections are permanently redacted. Rejected false positives
              are preserved.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge label={`${approvedCount} Approved`} tone="emerald" />
            <StatusBadge label={`${pendingCount} Pending`} tone={pendingCount > 0 ? 'amber' : 'slate'} />
            <StatusBadge label={`${rejectedCount} Rejected`} tone="slate" />
          </div>
        </div>

        {activeDocument.extraction?.needs_review && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 p-3 text-xs text-amber-200">
            <div className="flex items-start gap-2">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
              <span>
                Uncertain or low-confidence OCR extraction has not been confirmed yet. Review or
                correct the OCR text before final verification.
              </span>
            </div>
            <button
              type="button"
              disabled={confirmingOcr || backendState !== 'connected'}
              onClick={() => void handleConfirmOcrPages()}
              className="rounded-lg border border-amber-400/40 bg-amber-500/20 px-3 py-1.5 text-xs font-semibold text-amber-100 hover:bg-amber-500/30 disabled:opacity-50"
            >
              {confirmingOcr ? 'Confirming...' : 'Confirm OCR Text Reviewed'}
            </button>
          </div>
        )}

        {pendingCount > 0 && (
          <div className="mt-3 flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
            <span>
              {pendingCount} detection(s) still require human review. Pending items are masked
              before translation/summarization when protection is enabled, but are excluded from
              permanent PDF redaction until approved.
            </span>
          </div>
        )}

        {activeDocument.protectionError && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
            <span>{activeDocument.protectionError}</span>
            {missingRegionDet && supportsVisualRegion && (
              <button
                type="button"
                onClick={() => setRegionModalDet(missingRegionDet)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-400/40 bg-cyan-500/20 px-3 py-1 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/30"
              >
                <Crop className="h-3.5 w-3.5" />
                Select Missing Region
              </button>
            )}
          </div>
        )}
      </GlassCard>

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-3">
        {/* Left/Center: Human Review Queue + Translation/Summary Results */}
        <div className="space-y-6 xl:col-span-2">
          <GlassCard className="p-5">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-white">
                Human Review Queue ({activeDocument.detections.length})
              </h2>
              <div className="flex flex-wrap items-center gap-3">
                {(activeDocument.redaction || activeDocument.translatedRedaction) &&
                  pendingCount === 0 && (
                    <button
                      type="button"
                      disabled={
                        backendState !== 'connected' ||
                        activeDocument.isProtecting ||
                        activeDocument.isVerifying
                      }
                      onClick={() => void regenerateAndVerifyProtection(activeDocument.id)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1 text-xs font-medium text-cyan-100 hover:bg-cyan-500/25 disabled:opacity-50"
                    >
                      <RefreshCw
                        className={`h-3 w-3 ${
                          activeDocument.isProtecting || activeDocument.isVerifying
                            ? 'animate-spin'
                            : ''
                        }`}
                      />
                      Apply Protection &amp; Re-Verify
                    </button>
                  )}
                <button
                  type="button"
                  onClick={() => setActiveSection('scanner')}
                  className="text-xs font-medium text-cyan-300 hover:text-cyan-200"
                >
                  ← Back to Privacy Scanner
                </button>
              </div>
            </div>

            {showReviewRequiredBanner && (
              <div className="mb-4 rounded-xl border border-amber-500/40 bg-amber-500/10 p-3.5 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-semibold text-amber-200">
                    Potential Sensitive Information Found
                  </div>
                  {highlightedPageNumber && (
                    <StatusBadge
                      label={`Highlighted Region • Page ${highlightedPageNumber}`}
                      tone="cyan"
                    />
                  )}
                </div>
                <p className="mt-1 text-amber-100/90">
                  Z-Guard detected possible sensitive information that requires your review before
                  protection can continue.
                </p>
              </div>
            )}

            {(activeDocument.isProtecting || activeDocument.isVerifying) && (
              <div className="mb-3 flex items-center gap-2 rounded-lg border border-cyan-500/35 bg-cyan-500/10 p-2.5 text-xs text-cyan-100">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-300" />
                <span>
                  Updating permanent redaction, refreshing protected outputs, and running independent verification...
                </span>
              </div>
            )}

            {activeDocument.detections.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/40 p-8 text-center">
                <p className="text-sm font-medium text-slate-200">
                  No detections awaiting human review
                </p>
                <p className="mt-1 text-xs text-slate-400">
                  Run Extraction &amp; Privacy Scan on{' '}
                  <span className="text-cyan-300">{activeDocument.name}</span> first.
                </p>
              </div>
            ) : (
              <div className="max-h-96 space-y-2.5 overflow-y-auto pr-1">
                {activeDocument.detections.map((det) => {
                  const isHighlighted = highlightedDetectionId === det.id;
                  return (
                    <div
                      key={det.id}
                      ref={(el) => {
                        itemRefs.current[det.id] = el;
                      }}
                      className={`rounded-xl border p-3.5 text-xs transition ${
                        isHighlighted
                          ? 'border-cyan-400 bg-cyan-500/10 ring-1 ring-cyan-400/50'
                          : 'border-slate-800 bg-slate-900/60'
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-semibold text-white">{det.label}</span>
                            <StatusBadge
                              label={det.status}
                              tone={
                                det.status === 'approved' || det.status === 'edited'
                                  ? 'emerald'
                                  : det.status === 'rejected'
                                    ? 'slate'
                                    : 'amber'
                              }
                            />
                            {isHighlighted && (
                              <StatusBadge label="Selected from Verification" tone="cyan" />
                            )}
                            {supportsVisualRegion &&
                              isOcrBased &&
                              det.status !== 'rejected' &&
                              !det.hasVisualBbox && (
                                <StatusBadge label="Manual Region Needed" tone="amber" />
                              )}
                            {det.manualBbox && (
                              <StatusBadge label="Manual Region Set" tone="cyan" />
                            )}
                            <span className="text-[11px] text-slate-400">
                              {det.pageNumber ? `Page ${det.pageNumber} • ${det.location}` : det.location}
                            </span>
                          </div>
                          <div className="font-mono text-cyan-200">
                            {det.status === 'edited' && det.editedReplacement
                              ? `Replacement: ${det.editedReplacement}`
                              : det.editedReplacement ?? det.valuePreview}
                          </div>
                          {det.status === 'rejected' && det.rejectionReason && (
                            <div className="text-[11px] text-slate-400">
                              Rejection reason: {det.rejectionReason}
                            </div>
                          )}
                        </div>

                        {editingId === det.id ? (
                          <div className="flex flex-wrap items-center gap-2">
                            <input
                              type="text"
                              placeholder="Enter visible replacement text"
                              aria-label="Visible replacement text"
                              value={editValue}
                              onChange={(e) => setEditValue(e.target.value)}
                              className="rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                            />
                            <button
                              type="button"
                              onClick={() => {
                                void updateDetectionStatus(
                                  activeDocument.id,
                                  det.id,
                                  'edited',
                                  editValue
                                );
                                setEditingId(null);
                                if (isHighlighted) setHighlightedDetectionId(null);
                              }}
                              className="rounded bg-cyan-500/20 px-2.5 py-1 text-xs font-medium text-cyan-200"
                            >
                              Save
                            </button>
                            <button
                              type="button"
                              onClick={() => setEditingId(null)}
                              className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300"
                            >
                              Cancel
                            </button>
                          </div>
                        ) : rejectingId === det.id ? (
                          <div className="flex flex-wrap items-center gap-2">
                            <input
                              type="text"
                              placeholder="Reason (e.g. False positive)"
                              value={rejectReason}
                              onChange={(e) => setRejectReason(e.target.value)}
                              className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-white"
                            />
                            <button
                              type="button"
                              onClick={() => {
                                void updateDetectionStatus(
                                  activeDocument.id,
                                  det.id,
                                  'rejected',
                                  undefined,
                                  rejectReason || 'Confirmed not sensitive information'
                                );
                                setRejectingId(null);
                                setRejectReason('');
                                if (isHighlighted) setHighlightedDetectionId(null);
                              }}
                              className="rounded border border-rose-500/40 bg-rose-500/20 px-2.5 py-1 text-xs font-medium text-rose-100"
                            >
                              Confirm Reject
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setRejectingId(null);
                                setRejectReason('');
                              }}
                              className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300"
                            >
                              Cancel
                            </button>
                          </div>
                        ) : (
                          <div className="flex items-center gap-1.5">
                            <button
                              type="button"
                              onClick={() => {
                                void updateDetectionStatus(activeDocument.id, det.id, 'approved');
                                if (isHighlighted) setHighlightedDetectionId(null);
                              }}
                              className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2 py-1.5 text-emerald-300 hover:bg-emerald-500/20"
                              aria-label="Approve detection"
                            >
                              <Check className="h-3.5 w-3.5" />
                              <span>Approve</span>
                            </button>
                            {supportsVisualRegion && (
                              <button
                                type="button"
                                onClick={() => setRegionModalDet(det)}
                                className="inline-flex items-center gap-1 rounded-lg border border-violet-500/30 bg-violet-500/10 px-2 py-1.5 text-violet-200 hover:bg-violet-500/20"
                                aria-label="Select manual redaction region"
                              >
                                <Crop className="h-3.5 w-3.5" />
                                <span>Select Region</span>
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => {
                                setRejectingId(null);
                                setEditingId(det.id);
                                setEditValue(det.editedReplacement ?? settings.defaultMaskingToken);
                              }}
                              className="inline-flex items-center gap-1 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2 py-1.5 text-cyan-300 hover:bg-cyan-500/20"
                              aria-label="Edit replacement"
                            >
                              <Edit3 className="h-3.5 w-3.5" />
                              <span>Edit</span>
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setEditingId(null);
                                setRejectingId(det.id);
                                setRejectReason(det.rejectionReason ?? '');
                              }}
                              className="inline-flex items-center gap-1 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2 py-1.5 text-rose-300 hover:bg-rose-500/20"
                              aria-label="Reject detection"
                            >
                              <X className="h-3.5 w-3.5" />
                              <span>Reject</span>
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </GlassCard>

          {/* Translation Output */}
          {activeDocument.translation && (
            <GlassCard className="p-5">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-white">
                  Protected Translation ({activeDocument.translation.target_language_name})
                </h3>
                <StatusBadge
                  label={`${activeDocument.translation.placeholders_preserved} placeholders preserved`}
                  tone="cyan"
                />
              </div>
              {activeDocument.translation.limitation_note &&
                !activeDocument.translation.limitation_note.startsWith(
                  'Private Offline Translation'
                ) && (
                  <p className="mb-3 rounded-lg border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-200">
                    {activeDocument.translation.limitation_note}
                  </p>
                )}
              <pre className="max-h-56 overflow-auto whitespace-pre-wrap rounded-xl border border-slate-800 bg-slate-950/80 p-3.5 font-mono text-xs text-slate-200">
                {activeDocument.translation.full_translated_text}
              </pre>
            </GlassCard>
          )}

          {/* Summary Output */}
          {activeDocument.summary && (
            <GlassCard className="p-5">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-white">Protected Document Summary</h3>
                <StatusBadge
                  label={`${activeDocument.summary.placeholders_preserved} placeholders preserved`}
                  tone="violet"
                />
              </div>
              <div className="space-y-3 text-xs">
                {activeDocument.summary.confidentiality_warnings.length > 0 && (
                  <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-amber-200">
                    {activeDocument.summary.confidentiality_warnings.map((w, idx) => (
                      <p key={idx}>{w}</p>
                    ))}
                  </div>
                )}
                <div>
                  <div className="font-semibold text-cyan-300">Short Summary</div>
                  <p className="mt-1 text-slate-200">{activeDocument.summary.short_summary}</p>
                </div>
                {activeDocument.summary.important_points.length > 0 && (
                  <div>
                    <div className="font-semibold text-cyan-300">Important Points</div>
                    <ul className="mt-1 list-disc space-y-1 pl-4 text-slate-300">
                      {activeDocument.summary.important_points.map((pt, idx) => (
                        <li key={idx}>{pt}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {activeDocument.summary.key_dates_and_entities.length > 0 && (
                  <div>
                    <div className="font-semibold text-cyan-300">Key Dates & Entities</div>
                    <div className="mt-1 flex flex-wrap gap-1.5">
                      {activeDocument.summary.key_dates_and_entities.map((item, idx) => (
                        <StatusBadge key={idx} label={item} tone="slate" />
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </GlassCard>
          )}
        </div>

        {/* Right: AI Controls & Permanent Redaction */}
        <div className="space-y-6">
          <GlassCard className="p-5">
            <div className="mb-2 flex items-center gap-2">
              <Languages className="h-4 w-4 text-violet-400" />
              <h2 className="text-sm font-semibold text-white">Private Offline Translation</h2>
            </div>
            <p className="mb-3 text-[11px] leading-relaxed text-slate-400">
              Translate your document locally without sending its contents to an external
              translation service.
            </p>

            <div className="space-y-3 text-xs">
              <div>
                <label className="block text-slate-400">Target Language</label>
                <select
                  value={targetLanguage}
                  onChange={(e) => setTargetLanguage(e.target.value)}
                  className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100 focus:border-cyan-400 focus:outline-none"
                >
                  <option value="en">English (en)</option>
                  <option value="ta">Tamil (ta)</option>
                </select>
              </div>

              <label className="flex cursor-pointer items-center justify-between rounded-lg border border-slate-800 bg-slate-900/60 p-3">
                <div>
                  <div className="font-medium text-slate-200">Mask PII before processing</div>
                  <div className="text-[11px] text-slate-400">
                    Masks sensitive information locally before translation or summarization
                  </div>
                </div>
                <input
                  type="checkbox"
                  checked={maskBeforeAi}
                  onChange={(e) => setMaskBeforeAi(e.target.checked)}
                  className="h-4 w-4 accent-cyan-400"
                />
              </label>

              <div className="grid grid-cols-2 gap-2 pt-1">
                <button
                  type="button"
                  disabled={
                    backendState !== 'connected' ||
                    !activeDocument.extraction ||
                    activeDocument.isProtecting
                  }
                  onClick={() =>
                    void runTranslation(activeDocument.id, targetLanguage, maskBeforeAi)
                  }
                  className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-violet-500/40 bg-violet-500/15 px-3 py-2 text-xs font-medium text-violet-100 transition hover:bg-violet-500/25 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Languages className="h-3.5 w-3.5" />
                  Translate
                </button>
                <button
                  type="button"
                  disabled={
                    backendState !== 'connected' ||
                    !activeDocument.extraction ||
                    activeDocument.isProtecting
                  }
                  onClick={() => void runSummarization(activeDocument.id, maskBeforeAi)}
                  className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-2 text-xs font-medium text-cyan-100 transition hover:bg-cyan-500/25 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  Summarize
                </button>
              </div>
            </div>
          </GlassCard>

          <GlassCard accent="cyan" className="p-5">
            <div className="mb-3 flex items-center gap-2">
              <Lock className="h-4 w-4 text-cyan-400" />
              <h2 className="text-sm font-semibold text-white">
                Permanent Redaction & Protected Downloads
              </h2>
            </div>

            <label className="mt-2 flex cursor-pointer items-center justify-between rounded-lg border border-slate-800 bg-slate-900/60 p-3 text-xs">
              <span className="font-medium text-slate-200">Strip document metadata</span>
              <input
                type="checkbox"
                checked={stripMetadata}
                onChange={(e) => setStripMetadata(e.target.checked)}
                className="h-4 w-4 accent-cyan-400"
              />
            </label>

            {/* Protected Download Option 1: Redacted Original-Language Document */}
            <div className="mt-4 space-y-3 border-t border-slate-800 pt-4">
              <div className="rounded-xl border border-cyan-500/30 bg-cyan-500/5 p-3.5">
                <div className="mb-1.5 flex items-center justify-between gap-2 text-xs">
                  <span className="font-semibold text-cyan-200">
                    1. Redacted Original Document ({activeDocument.extension.toUpperCase()})
                  </span>
                  <StatusBadge
                    label={
                      activeDocument.verificationReport?.status ??
                      activeDocument.redaction?.verification_status ??
                      'Not Redacted'
                    }
                    tone={
                      activeDocument.verificationReport?.status === 'Verified'
                        ? 'emerald'
                        : activeDocument.verificationReport?.status === 'Failed'
                          ? 'rose'
                          : 'amber'
                    }
                  />
                </div>
                <p className="mb-2.5 text-[11px] text-slate-300">
                  {activeDocument.redaction
                    ? `Redacted Original Document (${activeDocument.extension.toUpperCase()}) • ${activeDocument.redaction.redacted_regions_count} region(s) protected`
                    : `Generates a permanently redacted ${activeDocument.extension.toUpperCase()} document.`}
                </p>
                {activeDocument.verificationReport?.status === 'Failed' &&
                  activeDocument.verificationReport.failure_reasons.length > 0 && (
                    <p className="mb-2 text-[11px] text-rose-300">
                      {activeDocument.verificationReport.failure_reasons[0]}
                    </p>
                  )}
                <div className="space-y-2">
                  <button
                    type="button"
                    disabled={
                      backendState !== 'connected' ||
                      approvedCount === 0 ||
                      activeDocument.isProtecting
                    }
                    onClick={() =>
                      void runPermanentRedaction(activeDocument.id, stripMetadata, 'original')
                    }
                    className="flex w-full items-center justify-center gap-2 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-2 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/25 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {activeDocument.isProtecting ? (
                      <>
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        Generating Protected {activeDocument.extension.toUpperCase()}...
                      </>
                    ) : (
                      `Apply Permanent Redaction (${activeDocument.extension.toUpperCase()})`
                    )}
                  </button>
                  <button
                    type="button"
                    disabled={!activeDocument.verificationReport?.download_allowed}
                    onClick={() => downloadProtectedFile(activeDocument.id, 'original')}
                    className="flex w-full items-center justify-center gap-2 rounded-lg border border-cyan-500/40 bg-cyan-500/20 px-3.5 py-2 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/30 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <Download className="h-3.5 w-3.5" />
                    {activeDocument.verificationReport?.download_allowed
                      ? `Download Redacted Original Document (${activeDocument.extension.toUpperCase()})`
                      : 'Locked Until Verification Passes'}
                  </button>
                </div>
              </div>

              {/* Protected Download Option 2: Translated & Redacted Document (only when translation exists) */}
              {activeDocument.translation && (
                <div className="rounded-xl border border-violet-500/30 bg-violet-500/5 p-3.5">
                  <div className="mb-1.5 flex items-center justify-between gap-2 text-xs">
                    <span className="font-semibold text-violet-200">
                      2. Translated &amp; Redacted Document (PDF —{' '}
                      {activeDocument.translation.target_language_name})
                    </span>
                    <StatusBadge
                      label={
                        activeDocument.translatedVerificationReport?.status ??
                        activeDocument.translatedRedaction?.verification_status ??
                        'Not Generated'
                      }
                      tone={
                        activeDocument.translatedVerificationReport?.status === 'Verified'
                          ? 'emerald'
                          : activeDocument.translatedVerificationReport?.status === 'Failed'
                            ? 'rose'
                            : 'amber'
                      }
                    />
                  </div>
                  <p className="mb-2.5 text-[11px] text-slate-300">
                    {activeDocument.translatedRedaction
                      ? 'Translated & Redacted Document (PDF) ready for independent verification.'
                      : 'Generate and independently verify a translated protected PDF.'}
                  </p>
                  {activeDocument.translatedVerificationReport?.status === 'Failed' &&
                    activeDocument.translatedVerificationReport.failure_reasons.length > 0 && (
                      <p className="mb-2 text-[11px] text-rose-300">
                        {activeDocument.translatedVerificationReport.failure_reasons[0]}
                      </p>
                    )}
                  <div className="space-y-2">
                    <button
                      type="button"
                      disabled={backendState !== 'connected' || activeDocument.isProtecting}
                      onClick={() =>
                        void runPermanentRedaction(activeDocument.id, stripMetadata, 'translated')
                      }
                      className="flex w-full items-center justify-center gap-2 rounded-lg border border-violet-500/40 bg-violet-500/15 px-3 py-2 text-xs font-semibold text-violet-100 transition hover:bg-violet-500/25 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      Generate Translated &amp; Redacted Document (PDF)
                    </button>
                    {activeDocument.translatedRedaction && (
                      <button
                        type="button"
                        disabled={backendState !== 'connected' || activeDocument.isVerifying}
                        onClick={() =>
                          void runIndependentVerification(activeDocument.id, 'translated')
                        }
                        className="flex w-full items-center justify-center gap-2 rounded-lg border border-violet-500/40 bg-slate-900/70 px-3 py-2 text-xs font-medium text-violet-200 transition hover:bg-violet-500/20 disabled:opacity-50"
                      >
                        {activeDocument.isVerifying
                          ? 'Verifying Translated PDF...'
                          : 'Verify Translated Document (PDF)'}
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={!activeDocument.translatedVerificationReport?.download_allowed}
                      onClick={() => downloadProtectedFile(activeDocument.id, 'translated')}
                      className="flex w-full items-center justify-center gap-2 rounded-lg border border-violet-500/40 bg-violet-500/20 px-3.5 py-2 text-xs font-semibold text-violet-100 transition hover:bg-violet-500/30 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <Download className="h-3.5 w-3.5" />
                      {activeDocument.translatedVerificationReport?.download_allowed
                        ? `Download Translated & Redacted Document (PDF)`
                        : 'Locked Until Translated Verification Passes'}
                    </button>
                  </div>
                </div>
              )}
            </div>
          </GlassCard>
        </div>
      </div>
      {regionModalDet && (
        <ManualRegionModal
          detection={regionModalDet}
          previewUrl={
            ['png', 'jpg', 'jpeg'].includes(activeDocument.extension.toLowerCase()) &&
            activeDocument.objectUrl
              ? activeDocument.objectUrl
              : previewApi.getPagePreviewUrl(
                  activeDocument.id,
                  regionModalDet.pageNumber || 1
                )
          }
          onSave={async (coords) => {
            await saveManualDetectionRegion(activeDocument.id, regionModalDet.id, coords);
            if (highlightedDetectionId === regionModalDet.id) {
              setHighlightedDetectionId(null);
            }
          }}
          onClose={() => setRegionModalDet(null)}
        />
      )}
    </div>
  );
};
