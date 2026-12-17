import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  Download,
  Loader2,
  MapPin,
  ShieldCheck,
  Timer,
  XCircle,
} from 'lucide-react';
import { useZGuard } from '../context/ZGuardContext';
import { GlassCard } from '../components/ui/GlassCard';
import { StatusBadge } from '../components/ui/StatusBadge';
import { EmptyState } from '../components/ui/EmptyState';
import { formatTimestamp } from '../utils/format';
import type { ResidualIssue, VerificationReport } from '../types/zguard';

function resolveStatusLabel(report: VerificationReport | null): string {
  if (!report || report.status === 'Verification Pending') return 'Verification Pending';
  if (report.status === 'Verified') return 'Verified';
  if (report.status === 'Review Required' || (report.residual_issues?.length ?? 0) > 0) {
    return 'Review Required';
  }
  return 'Verification Failed';
}

const VERIFICATION_STAGE_NAMES = [
  'Integrity Check',
  'Document Extraction',
  'OCR Inspection',
  'Sensitive Information Scan',
  'Hidden Content Inspection',
  'Final Verification',
];

function formatDurationMs(ms?: number | null): string {
  if (ms === null || ms === undefined) return '—';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(2)} s`;
}

export const VerificationSection: React.FC = () => {
  const {
    activeDocument,
    setActiveSection,
    backendState,
    runIndependentVerification,
    downloadProtectedFile,
    navigateToDetectionReview,
  } = useZGuard();

  const [elapsedMs, setElapsedMs] = useState(0);
  const isVerifyingNow = Boolean(activeDocument?.isVerifying);

  useEffect(() => {
    if (!isVerifyingNow) {
      setElapsedMs(0);
      return;
    }
    const startedAt = Date.now();
    setElapsedMs(0);
    const id = window.setInterval(() => {
      setElapsedMs(Date.now() - startedAt);
    }, 100);
    return () => window.clearInterval(id);
  }, [isVerifyingNow]);

  if (!activeDocument) {
    return (
      <EmptyState
        icon={ShieldCheck}
        title="No active document for Verification"
        description="Select or upload a document first. Independent Verification inspects redaction integrity, residual PII, metadata layers, and text-recovery resistance."
        actionLabel="Go to Documents"
        onAction={() => setActiveSection('documents')}
      />
    );
  }

  const report = activeDocument.verificationReport ?? null;
  const translatedReport = activeDocument.translatedVerificationReport ?? null;
  const checks = report ? report.checks : activeDocument.verificationChecks;
  const isVerified = report?.status === 'Verified';
  const isFailed = report?.status === 'Failed' || report?.status === 'Review Required';
  const statusLabel = resolveStatusLabel(report);
  const translatedStatusLabel = resolveStatusLabel(translatedReport);
  const residualIssues: ResidualIssue[] = [
    ...(report?.residual_issues ?? []),
    ...(translatedReport?.residual_issues ?? []),
  ];

  return (
    <div className="space-y-6">
      {/* Overall Verification Banner */}
      <GlassCard accent={isVerified ? 'cyan' : 'none'} className="p-5">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div
              className={`flex h-11 w-11 items-center justify-center rounded-xl border ${
                isVerified
                  ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-400'
                  : isFailed
                    ? 'border-rose-500/40 bg-rose-500/15 text-rose-400'
                    : 'border-amber-500/30 bg-amber-500/15 text-amber-300'
              }`}
            >
              {isVerified ? (
                <CheckCircle2 className="h-6 w-6" />
              ) : isFailed ? (
                <XCircle className="h-6 w-6" />
              ) : (
                <AlertTriangle className="h-6 w-6" />
              )}
            </div>
            <div>
              <h2 className="text-base font-semibold text-white">
                {isVerified
                  ? 'Verified — All Independent Security Checks Passed'
                  : statusLabel === 'Review Required'
                    ? 'Review Required — Residual Sensitive Information Detected'
                    : isFailed
                      ? 'Verification Failed — Protected Artifact Blocked'
                      : 'Verification Pending — Run Independent Inspection'}
              </h2>
              <p className="text-xs text-slate-400">
                {report
                  ? `Last verified at ${formatTimestamp(report.verified_at)}`
                  : 'Z-Guard never marks a document as Verified without independent backend test evidence.'}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge
              label={statusLabel}
              tone={
                isVerified
                  ? 'emerald'
                  : statusLabel === 'Review Required'
                    ? 'amber'
                    : isFailed
                      ? 'rose'
                      : 'amber'
              }
            />
            <button
              type="button"
              disabled={
                backendState !== 'connected' ||
                !activeDocument.redaction ||
                activeDocument.isVerifying
              }
              onClick={() => void runIndependentVerification(activeDocument.id)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/20 px-4 py-2 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/30 disabled:cursor-not-allowed disabled:opacity-50"
            >
                {activeDocument.isVerifying ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    Verifying ({formatDurationMs(elapsedMs)})
                  </>
                ) : (
                  'Run Independent Verification'
                )}
            </button>
            <button
              type="button"
              disabled={!report?.download_allowed}
              onClick={() => downloadProtectedFile(activeDocument.id)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3.5 py-2 text-xs font-medium text-slate-200 transition hover:border-cyan-500/40 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Download className="h-3.5 w-3.5" />
              Download Redacted Original Document ({activeDocument.extension.toUpperCase()})
            </button>
          </div>
        </div>

        {activeDocument.verificationError && (
          <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
            {activeDocument.verificationError}
          </div>
        )}

        {report && report.failure_reasons.length > 0 && (
          <div className="mt-4 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3.5 text-xs text-rose-200">
            <div className="font-semibold text-rose-100">Failure Reasons:</div>
            <ul className="mt-1 list-disc space-y-0.5 pl-4">
              {report.failure_reasons.map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          </div>
        )}

        {report && (
          <div className="mt-4 grid grid-cols-1 gap-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3 text-xs sm:grid-cols-2">
            <div>
              <span className="text-slate-400">Original Document Integrity: </span>
              <span className="font-medium text-slate-200">
                Unmodified ({activeDocument.extension.toUpperCase()})
              </span>
            </div>
            <div>
              <span className="text-slate-400">Redacted Original Document: </span>
              <span className="font-medium text-cyan-300">
                {report.protected_sha256
                  ? `Generated (${activeDocument.extension.toUpperCase()})`
                  : 'Unavailable'}
              </span>
            </div>
          </div>
        )}

        {(activeDocument.isVerifying ||
          (report?.stage_timings && report.stage_timings.length > 0)) && (
          <div className="mt-4 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5 text-xs">
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 font-semibold text-slate-200">
                <Timer className="h-3.5 w-3.5 text-cyan-400" />
                Verification Pipeline Stages
              </div>
              <span className="font-mono text-[11px] text-cyan-300">
                {activeDocument.isVerifying
                  ? `Elapsed: ${formatDurationMs(elapsedMs)}`
                  : report?.total_duration_ms !== null && report?.total_duration_ms !== undefined
                    ? `Total Duration: ${formatDurationMs(report.total_duration_ms)}`
                    : null}
              </span>
            </div>

            {activeDocument.isVerifying ? (
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                {VERIFICATION_STAGE_NAMES.map((stageName) => (
                  <div
                    key={stageName}
                    className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-[11px] text-slate-300"
                  >
                    <Loader2 className="h-3 w-3 shrink-0 animate-spin text-cyan-400" />
                    <span className="truncate">{stageName}</span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {report?.stage_timings?.map((st) => (
                  <div
                    key={st.id}
                    className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-[11px]"
                  >
                    <div className="flex items-center gap-1.5 truncate">
                      {st.status === 'failed' ? (
                        <XCircle className="h-3 w-3 shrink-0 text-rose-400" />
                      ) : (
                        <CheckCircle2
                          className={`h-3 w-3 shrink-0 ${
                            st.status === 'skipped' ? 'text-slate-400' : 'text-emerald-400'
                          }`}
                        />
                      )}
                      <span className="truncate text-slate-200">{st.name}</span>
                    </div>
                    <span className="shrink-0 font-mono text-cyan-300">
                      {formatDurationMs(st.duration_ms)}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {(activeDocument.translatedRedaction || translatedReport) && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-violet-500/30 bg-violet-500/5 px-3.5 py-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold text-violet-200">
                Translated &amp; Redacted Document (PDF)
              </span>
              <StatusBadge
                label={translatedStatusLabel}
                tone={
                  translatedStatusLabel === 'Verified'
                    ? 'emerald'
                    : translatedStatusLabel === 'Review Required'
                      ? 'amber'
                      : translatedStatusLabel === 'Verification Failed'
                        ? 'rose'
                        : 'amber'
                }
              />
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={backendState !== 'connected' || activeDocument.isVerifying}
                onClick={() => void runIndependentVerification(activeDocument.id, 'translated')}
                className="rounded-lg border border-violet-500/40 bg-violet-500/15 px-3 py-1.5 text-xs font-medium text-violet-100 hover:bg-violet-500/25 disabled:opacity-50"
              >
                Verify Translated Document (PDF)
              </button>
              <button
                type="button"
                disabled={!translatedReport?.download_allowed}
                onClick={() => downloadProtectedFile(activeDocument.id, 'translated')}
                className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/40 bg-slate-900 px-3 py-1.5 text-xs font-medium text-violet-200 disabled:opacity-50"
              >
                <Download className="h-3.5 w-3.5" />
                Download Translated &amp; Redacted Document (PDF)
              </button>
            </div>
          </div>
        )}
      </GlassCard>

      {/* Clickable Residual Sensitive Information Findings */}
      {residualIssues.length > 0 && (
        <GlassCard className="border-amber-500/35 p-5">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-white">
                Residual Sensitive Information Found ({residualIssues.length})
              </h3>
              <p className="text-xs text-slate-400">
                Select any issue below to open the corresponding item directly in the Human Review Queue.
              </p>
            </div>
            <StatusBadge label="Requires Human Review" tone="amber" />
          </div>

          <div className="space-y-2.5">
            {residualIssues.map((issue) => (
              <div
                key={issue.id}
                onClick={() =>
                  navigateToDetectionReview(
                    activeDocument.id,
                    issue.detection_id ?? null,
                    issue.page_number
                  )
                }
                className="flex cursor-pointer flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/30 bg-slate-950/70 p-3.5 text-xs transition hover:border-cyan-400/50 hover:bg-slate-900/90"
              >
                <div className="space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-white">{issue.category_label}</span>
                    <StatusBadge label={`Page ${issue.page_number}`} tone="cyan" />
                    <StatusBadge
                      label={
                        issue.artifact_variant === 'translated'
                          ? 'Translated PDF'
                          : `Original (${activeDocument.extension.toUpperCase()})`
                      }
                      tone="violet"
                    />
                    <StatusBadge label={issue.status} tone="amber" />
                  </div>
                  <div className="flex flex-wrap items-center gap-3 text-slate-300">
                    <span>
                      Detected value:{' '}
                      <span className="font-mono text-amber-200">{issue.value_preview}</span>
                    </span>
                    <span className="inline-flex items-center gap-1 text-slate-400">
                      <MapPin className="h-3 w-3 text-cyan-400" />
                      {issue.bbox ? `Highlighted region (${issue.location})` : issue.location}
                    </span>
                  </div>
                  <p className="text-[11px] text-rose-200">{issue.reason}</p>
                </div>

                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    navigateToDetectionReview(
                      activeDocument.id,
                      issue.detection_id ?? null,
                      issue.page_number
                    );
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/25"
                >
                  Review in Human Review Queue
                  <ArrowRight className="h-3.5 w-3.5" />
                </button>
              </div>
            ))}
          </div>
        </GlassCard>
      )}

      {/* Individual Verification Checks */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {checks.map((check) => (
          <GlassCard key={check.id} hover className="p-5">
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-start gap-3">
                <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-slate-700 bg-slate-900 text-slate-400">
                  {check.status === 'passed' ? (
                    <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                  ) : check.status === 'failed' ? (
                    <XCircle className="h-4 w-4 text-rose-400" />
                  ) : (
                    <Clock className="h-4 w-4 text-slate-400" />
                  )}
                </div>
                <div>
                  <h3 className="text-sm font-semibold text-white">{check.name}</h3>
                  <p className="mt-1 text-xs text-slate-400">{check.description}</p>
                </div>
              </div>
              <StatusBadge
                label={
                  check.status === 'passed'
                    ? 'Passed'
                    : check.status === 'failed'
                      ? 'Failed'
                      : 'Pending'
                }
                tone={
                  check.status === 'passed'
                    ? 'emerald'
                    : check.status === 'failed'
                      ? 'rose'
                      : 'slate'
                }
              />
            </div>
            <div className="mt-4 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs">
              <span className="font-medium text-slate-400">Evidence: </span>
              <span className="font-mono text-slate-300">
                {check.evidence ?? 'No verification evidence recorded yet.'}
              </span>
              {check.failure_reason && (
                <div className="mt-1.5 text-rose-300">{check.failure_reason}</div>
              )}
            </div>
          </GlassCard>
        ))}
      </div>
    </div>
  );
};
