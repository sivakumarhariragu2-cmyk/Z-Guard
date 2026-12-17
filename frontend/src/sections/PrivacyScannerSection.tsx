import React, { useState } from 'react';
import {
  AlertTriangle,
  Check,
  Edit3,
  FileSearch,
  Loader2,
  RefreshCw,
  ScanSearch,
  ShieldAlert,
  Sparkles,
  X,
} from 'lucide-react';
import { useZGuard } from '../context/ZGuardContext';
import { GlassCard } from '../components/ui/GlassCard';
import { StatusBadge } from '../components/ui/StatusBadge';
import { EmptyState } from '../components/ui/EmptyState';
import { CloudOcrConsentControl } from '../components/ui/CloudOcrConsentControl';
import type { SensitivityCategory } from '../types/zguard';

const DETECTION_CATEGORIES: {
  id: SensitivityCategory;
  group: string;
  label: string;
}[] = [
  { id: 'aadhaar', group: 'Government IDs', label: 'Aadhaar Number' },
  { id: 'pan', group: 'Government IDs', label: 'PAN Card' },
  { id: 'passport', group: 'Government IDs', label: 'Passport Number' },
  { id: 'driving_licence', group: 'Government IDs', label: 'Driving Licence' },
  { id: 'ifsc', group: 'Financial', label: 'IFSC Codes' },
  { id: 'person_name', group: 'Personal', label: 'Person Names' },
  { id: 'phone', group: 'Personal', label: 'Phone Numbers' },
  { id: 'email', group: 'Personal', label: 'Email Addresses' },
  { id: 'address', group: 'Personal', label: 'Physical Addresses' },
  { id: 'bank_account', group: 'Financial', label: 'Bank Accounts' },
  { id: 'card', group: 'Financial', label: 'Payment Cards' },
  { id: 'credential', group: 'Secrets & Auth', label: 'Passwords, API Keys & Tokens' },
  { id: 'business_confidential', group: 'Enterprise', label: 'Business Confidential Info' },
];

export const PrivacyScannerSection: React.FC = () => {
  const {
    activeDocument,
    setActiveSection,
    backendState,
    backendHealthDetails,
    cloudOcrOptions,
    setCloudOcrOptions,
    runExtraction,
    updateExtractedPageText,
    runPrivacyScan,
    updateDetectionStatus,
    settings,
  } = useZGuard();

  const [selectedCategories, setSelectedCategories] = useState<Set<SensitivityCategory>>(
    () => new Set(DETECTION_CATEGORIES.map((c) => c.id))
  );
  const [selectedPageIdx, setSelectedPageIdx] = useState(0);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editValue, setEditValue] = useState('');
  const [isEditingOcrText, setIsEditingOcrText] = useState(false);
  const [ocrDraftText, setOcrDraftText] = useState('');
  const [showOriginalOcr, setShowOriginalOcr] = useState(false);

  if (!activeDocument) {
    return (
      <EmptyState
        icon={ScanSearch}
        title="No active document for Privacy Scanner"
        description="Upload or select a document in the Documents section to extract text and run sensitive information detection."
        actionLabel="Go to Documents"
        onAction={() => setActiveSection('documents')}
      />
    );
  }

  const extraction = activeDocument.extraction ?? null;
  const safePageIdx =
    extraction && selectedPageIdx < extraction.pages.length ? selectedPageIdx : 0;
  const currentPage = extraction ? extraction.pages[safePageIdx] : null;

  const toggleCategory = (id: SensitivityCategory) => {
    setSelectedCategories((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-3">
        {/* Left: Extraction & Scan Controls */}
        <div className="space-y-6">
          <GlassCard className="p-5">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-white">Extraction & Scan Controls</h2>
              {extraction ? (
                <StatusBadge
                  label={`${extraction.method.toUpperCase()} • ${extraction.total_pages}p`}
                  tone={extraction.needs_review ? 'amber' : 'emerald'}
                />
              ) : (
                <StatusBadge
                  label={backendState === 'connected' ? 'Ready to Extract' : 'Service Offline'}
                  tone={backendState === 'connected' ? 'cyan' : 'amber'}
                />
              )}
            </div>

            <p className="mt-2 text-xs leading-relaxed text-slate-400">
              {activeDocument.extractionNote}
            </p>

            {activeDocument.extractionError && (
              <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
                {activeDocument.extractionError}
              </div>
            )}

            {activeDocument.scanError && (
              <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
                {activeDocument.scanError}
              </div>
            )}

            <div className="mt-4 space-y-2.5">
              <CloudOcrConsentControl
                useCloudOcr={cloudOcrOptions.useCloudOcr}
                cloudConsent={cloudOcrOptions.cloudConsent}
                contentType={cloudOcrOptions.contentType}
                sarvamConfigured={backendHealthDetails?.sarvam_configured}
                retentionNotice={backendHealthDetails?.sarvam_retention_notice}
                onChange={setCloudOcrOptions}
              />

              <button
                type="button"
                onClick={() =>
                  void runExtraction(activeDocument.id, {
                    useCloudOcr: cloudOcrOptions.useCloudOcr,
                    cloudConsent: cloudOcrOptions.cloudConsent,
                    contentType: cloudOcrOptions.contentType,
                    language: 'en-IN',
                    force: Boolean(extraction),
                  })
                }
                disabled={
                  activeDocument.isExtracting ||
                  (cloudOcrOptions.useCloudOcr && !cloudOcrOptions.cloudConsent)
                }
                className="flex w-full items-center justify-center gap-2 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-4 py-2 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/25 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {activeDocument.isExtracting ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    {cloudOcrOptions.useCloudOcr
                      ? 'Sending & Parsing with Cloud OCR...'
                      : 'Running Local Extraction & OCR...'}
                  </>
                ) : activeDocument.extractionError ? (
                  <>
                    <RefreshCw className="h-4 w-4" />
                    Retry Extraction
                  </>
                ) : (
                  <>
                    <Sparkles className="h-4 w-4" />
                    {extraction ? 'Re-run Extraction & OCR' : '1. Extract Text & OCR'}
                  </>
                )}
              </button>

              <button
                type="button"
                disabled={!extraction || activeDocument.isScanning}
                onClick={() =>
                  void runPrivacyScan(
                    activeDocument.id,
                    Array.from(selectedCategories),
                    0
                  )
                }
                className="flex w-full items-center justify-center gap-2 rounded-lg border border-violet-500/40 bg-violet-500/20 px-4 py-2 text-xs font-semibold text-violet-100 transition hover:bg-violet-500/30 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {activeDocument.isScanning ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Scanning Extracted Text...
                  </>
                ) : (
                  <>
                    <ShieldAlert className="h-4 w-4" />
                    2. Run Privacy Scan
                  </>
                )}
              </button>
            </div>
          </GlassCard>

          <GlassCard className="p-5">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-sm font-semibold text-white">
                Detection Categories ({selectedCategories.size}/{DETECTION_CATEGORIES.length})
              </h2>
            </div>
            <div className="max-h-72 space-y-2 overflow-y-auto pr-1">
              {DETECTION_CATEGORIES.map((cat) => {
                const checked = selectedCategories.has(cat.id);
                return (
                  <label
                    key={cat.id}
                    className="flex cursor-pointer items-center justify-between rounded-lg border border-slate-800/80 bg-slate-900/50 px-3 py-2 text-xs transition hover:border-slate-700"
                  >
                    <div>
                      <span className="font-medium text-slate-200">{cat.label}</span>
                      <span className="ml-2 text-[10px] text-slate-500">{cat.group}</span>
                    </div>
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleCategory(cat.id)}
                      className="h-3.5 w-3.5 accent-cyan-400"
                    />
                  </label>
                );
              })}
            </div>
          </GlassCard>
        </div>

        {/* Right: Extracted Text + Real Detections */}
        <div className="space-y-6 xl:col-span-2">
          <GlassCard className="relative overflow-hidden p-5">
            {(activeDocument.isExtracting || activeDocument.isScanning) && (
              <div className="pointer-events-none absolute inset-x-0 top-0 z-10 h-20 bg-gradient-to-b from-cyan-400/25 via-cyan-400/10 to-transparent animate-scan-sweep" />
            )}
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <FileSearch className="h-4 w-4 text-cyan-400" />
                <h2 className="text-sm font-semibold text-white">Extracted Document Content</h2>
              </div>

              {extraction && extraction.pages.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  {extraction.pages.map((p, idx) => (
                    <button
                      key={p.page_number}
                      type="button"
                      onClick={() => setSelectedPageIdx(idx)}
                      className={`rounded-md border px-2.5 py-1 text-[11px] font-medium transition ${
                        idx === safePageIdx
                          ? 'border-cyan-400/60 bg-cyan-500/20 text-cyan-200'
                          : p.needs_review
                            ? 'border-amber-500/40 bg-amber-500/10 text-amber-200'
                            : 'border-slate-800 bg-slate-900 text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      Page {p.page_number}
                    </button>
                  ))}
                </div>
              )}
            </div>

            {extraction?.fallback_used && (
              <div className="mb-3 flex items-start gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 p-3 text-xs text-amber-200">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
                <div>
                  <span className="font-semibold">Local Processing Fallback Used: </span>
                  <span>
                    {extraction.fallback_reason ||
                      'Cloud OCR could not complete extraction; Local Processing was used instead.'}
                  </span>
                </div>
              </div>
            )}

            {currentPage ? (
              <div className="space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <StatusBadge
                      label={
                        currentPage.source === 'digital'
                          ? 'Digital Extraction'
                          : currentPage.engine === 'sarvam_document_ai'
                            ? 'Cloud OCR (Sarvam AI)'
                            : currentPage.source === 'ocr'
                              ? 'Local OCR Extraction'
                              : 'Hybrid (Digital + OCR)'
                      }
                      tone={currentPage.source === 'digital' ? 'cyan' : 'violet'}
                    />
                    {currentPage.ocr_reviewed && (
                      <StatusBadge label="OCR Reviewed" tone="emerald" />
                    )}
                    {currentPage.needs_review && (
                      <StatusBadge label="Needs Manual Review" tone="amber" />
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    {currentPage.original_text && (
                      <button
                        type="button"
                        onClick={() => setShowOriginalOcr((v) => !v)}
                        className="rounded-md border border-slate-700 bg-slate-950/70 px-2.5 py-1 text-[11px] text-slate-300 hover:border-cyan-500/40"
                      >
                        {showOriginalOcr ? 'Hide Original OCR' : 'View Original OCR'}
                      </button>
                    )}
                    {currentPage.needs_review && !isEditingOcrText && (
                      <button
                        type="button"
                        onClick={() =>
                          void updateExtractedPageText(
                            activeDocument.id,
                            currentPage.page_number,
                            undefined,
                            true
                          )
                        }
                        className="rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-medium text-emerald-200 hover:bg-emerald-500/25"
                      >
                        Confirm Text Reviewed
                      </button>
                    )}
                    {!isEditingOcrText && (
                      <button
                        type="button"
                        onClick={() => {
                          setOcrDraftText(currentPage.text);
                          setIsEditingOcrText(true);
                        }}
                        className="inline-flex items-center gap-1 rounded-md border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-1 text-[11px] font-medium text-cyan-200 hover:bg-cyan-500/20"
                      >
                        <Edit3 className="h-3 w-3" />
                        Correct OCR Text
                      </button>
                    )}
                  </div>
                </div>

                {currentPage.needs_review && (
                  <div className="flex items-start gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 p-3 text-xs text-amber-100">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
                    <div className="space-y-1">
                      <p className="font-semibold text-amber-200">
                        Uncertain OCR Extraction — Human Review Required
                      </p>
                      <p className="text-[11px] text-amber-100/90">
                        Privacy Scanner still runs on low-confidence text, but missing detections do
                        not guarantee safety. Correct any OCR errors or confirm this page is
                        accurate before finalizing protection.
                      </p>
                    </div>
                  </div>
                )}

                {currentPage.warnings.length > 0 && (
                  <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
                    <div className="space-y-0.5">
                      {currentPage.warnings.map((w, i) => (
                        <p key={i}>{w}</p>
                      ))}
                    </div>
                  </div>
                )}

                {showOriginalOcr && currentPage.original_text && (
                  <div className="rounded-xl border border-slate-700 bg-slate-900/70 p-3">
                    <div className="mb-1 text-[11px] font-semibold text-slate-400">
                      Original Unedited OCR Output
                    </div>
                    <pre className="max-h-36 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] text-slate-300">
                      {currentPage.original_text}
                    </pre>
                  </div>
                )}

                {isEditingOcrText ? (
                  <div className="space-y-2">
                    <textarea
                      value={ocrDraftText}
                      onChange={(e) => setOcrDraftText(e.target.value)}
                      rows={7}
                      aria-label="Edit extracted OCR text"
                      className="w-full rounded-xl border border-cyan-500/50 bg-slate-950 p-3 font-mono text-xs leading-relaxed text-slate-100 focus:outline-none"
                    />
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={async () => {
                          await updateExtractedPageText(
                            activeDocument.id,
                            currentPage.page_number,
                            ocrDraftText,
                            true
                          );
                          setIsEditingOcrText(false);
                          await runPrivacyScan(
                            activeDocument.id,
                            Array.from(selectedCategories),
                            0
                          );
                        }}
                        className="rounded-lg border border-cyan-500/50 bg-cyan-500/20 px-3 py-1.5 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/30"
                      >
                        Save Correction &amp; Re-scan
                      </button>
                      <button
                        type="button"
                        onClick={() => setIsEditingOcrText(false)}
                        className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <pre className="max-h-60 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-slate-800 bg-slate-950/80 p-4 font-mono text-xs leading-relaxed text-slate-200">
                    {currentPage.text || '[No text extracted from this page]'}
                  </pre>
                )}
              </div>
            ) : (
              <div className="rounded-xl border border-dashed border-slate-800 bg-slate-950/60 p-8 text-center text-xs text-slate-400">
                Run <span className="font-semibold text-cyan-300">1. Extract Text & OCR</span>{' '}
                before scanning for sensitive data.
              </div>
            )}
          </GlassCard>

          {/* Detected Sensitive Information + Inline Review */}
          <GlassCard className="p-5">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-white">
                  Detected Sensitive Information ({activeDocument.detections.length})
                </h2>
                <p className="text-xs text-slate-400">
                  Approve, edit, or reject detections before proceeding to Protection Center
                </p>
              </div>
              <button
                type="button"
                onClick={() => setActiveSection('protection')}
                className="text-xs font-medium text-cyan-300 hover:text-cyan-200"
              >
                Proceed to Protection Center →
              </button>
            </div>

            {activeDocument.detections.length === 0 ? (
              <p className="rounded-xl border border-slate-800 bg-slate-900/40 p-6 text-center text-xs text-slate-400">
                {activeDocument.stage === 'scanned'
                  ? 'Scan completed: 0 sensitive items matched the active rules.'
                  : 'No scan results yet. Extract the document and click Run Privacy Scan.'}
              </p>
            ) : (
              <div className="space-y-2.5">
                {activeDocument.detections.map((det) => (
                  <div
                    key={det.id}
                    className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 text-xs"
                  >
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold text-white">{det.label}</span>
                        <StatusBadge
                          label={det.riskLevel}
                          tone={
                            det.riskLevel === 'critical'
                              ? 'rose'
                              : det.riskLevel === 'high'
                                ? 'amber'
                                : 'cyan'
                          }
                        />
                        {det.needsReview && <StatusBadge label="Needs Review" tone="amber" />}
                        <StatusBadge
                          label={det.status}
                          tone={
                            det.status === 'approved' || det.status === 'edited'
                              ? 'emerald'
                              : det.status === 'rejected'
                                ? 'slate'
                                : 'cyan'
                          }
                        />
                      </div>
                      <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
                        <span className="font-mono text-cyan-200">
                          {det.editedReplacement ?? det.valuePreview}
                        </span>
                        <span>•</span>
                        <span>{det.location}</span>
                      </div>
                    </div>

                    {editingId === det.id ? (
                      <div className="flex items-center gap-2">
                        <input
                          type="text"
                          value={editValue}
                          onChange={(e) => setEditValue(e.target.value)}
                          className="rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                        />
                        <button
                          type="button"
                          onClick={() => {
                            updateDetectionStatus(activeDocument.id, det.id, 'edited', editValue);
                            setEditingId(null);
                          }}
                          className="rounded bg-cyan-500/20 px-2.5 py-1 text-xs text-cyan-200"
                        >
                          Save
                        </button>
                      </div>
                    ) : (
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() =>
                            updateDetectionStatus(activeDocument.id, det.id, 'approved')
                          }
                          className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-1.5 text-emerald-300 hover:bg-emerald-500/20"
                          aria-label="Approve detection"
                        >
                          <Check className="h-3.5 w-3.5" />
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setEditingId(det.id);
                            setEditValue(det.editedReplacement ?? settings.defaultMaskingToken);
                          }}
                          className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 p-1.5 text-cyan-300 hover:bg-cyan-500/20"
                          aria-label="Edit detection"
                        >
                          <Edit3 className="h-3.5 w-3.5" />
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            updateDetectionStatus(activeDocument.id, det.id, 'rejected')
                          }
                          className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-1.5 text-rose-300 hover:bg-rose-500/20"
                          aria-label="Reject false positive"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </GlassCard>
        </div>
      </div>
    </div>
  );
};
