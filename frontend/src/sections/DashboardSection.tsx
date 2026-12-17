import React from 'react';
import {
  FileCheck2,
  FileText,
  Lock,
  ScanSearch,
  ShieldAlert,
  ShieldCheck,
  Upload,
} from 'lucide-react';
import { useZGuard } from '../context/ZGuardContext';
import { GlassCard } from '../components/ui/GlassCard';
import { StatusBadge } from '../components/ui/StatusBadge';
import { EmptyState } from '../components/ui/EmptyState';
import { formatBytes, formatTimestamp, shortHash } from '../utils/format';

export const DashboardSection: React.FC = () => {
  const {
    documents,
    backendState,
    workspaceReport,
    settings,
    setActiveSection,
    selectDocument,
  } = useZGuard();

  const summary = workspaceReport?.summary;
  const totalDocs = summary ? summary.total_documents : documents.length;
  const processedCount = summary
    ? summary.documents_processed
    : documents.filter((doc) => doc.stage !== 'uploaded').length;
  const awaitingReview = summary
    ? summary.documents_awaiting_review
    : documents.filter((doc) => doc.detections.some((d) => d.status === 'pending')).length;
  const totalDetections = summary
    ? summary.total_detections
    : documents.reduce((acc, doc) => acc + doc.detections.length, 0);
  const redactedDocs = summary
    ? summary.redacted_documents
    : documents.filter((doc) => Boolean(doc.redaction)).length;
  const verifiedRedactions = summary
    ? summary.verified_documents
    : documents.filter((doc) => doc.verificationReport?.status === 'Verified').length;
  const failedVerifications = summary
    ? summary.failed_verifications
    : documents.filter((doc) => doc.verificationReport?.status === 'Failed').length;

  return (
    <div className="space-y-6">
      {/* KPI Grid — Real workspace & backend metrics only */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <GlassCard hover accent="cyan" className="p-5">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
              Documents Processed
            </span>
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-cyan-500/15 text-cyan-300">
              <FileText className="h-4 w-4" />
            </div>
          </div>
          <div className="mt-3 flex items-baseline gap-2">
            <span className="text-3xl font-bold text-white">{processedCount}</span>
            <span className="text-xs text-slate-400">/ {totalDocs} total</span>
          </div>
          <p className="mt-2 text-xs text-slate-400">
            {totalDocs === 0
              ? 'No documents ingested yet'
              : `${awaitingReview} awaiting human review`}
          </p>
        </GlassCard>

        <GlassCard hover className="p-5">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
              Sensitive Items Detected
            </span>
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-violet-500/15 text-violet-300">
              <ScanSearch className="h-4 w-4" />
            </div>
          </div>
          <div className="mt-3 flex items-baseline gap-2">
            <span className="text-3xl font-bold text-white">{totalDetections}</span>
            <StatusBadge
              label={backendState === 'connected' ? 'Scanner Ready' : 'Offline'}
              tone={backendState === 'connected' ? 'cyan' : 'slate'}
            />
          </div>
          <p className="mt-2 text-xs text-slate-400">
            {awaitingReview > 0
              ? `${awaitingReview} document(s) pending review`
              : 'Persisted Privacy Scanner findings'}
          </p>
        </GlassCard>

        <GlassCard hover className="p-5">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
              Redacted & Verified
            </span>
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-300">
              <ShieldCheck className="h-4 w-4" />
            </div>
          </div>
          <div className="mt-3 flex items-baseline gap-2">
            <span className="text-3xl font-bold text-white">{verifiedRedactions}</span>
            <span className="text-xs text-slate-400">/ {redactedDocs} redacted</span>
          </div>
          <p className="mt-2 text-xs text-slate-400">
            {failedVerifications > 0
              ? `${failedVerifications} failed verification attempt(s)`
              : 'Requires passing independent checks'}
          </p>
        </GlassCard>

        <GlassCard hover accent="violet" className="p-5">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
              Privacy Risk Overview
            </span>
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-amber-500/15 text-amber-300">
              <ShieldAlert className="h-4 w-4" />
            </div>
          </div>
          <div className="mt-3 flex items-center gap-2">
            <span className="text-xl font-bold text-white">
              {totalDocs === 0
                ? 'Unassessed'
                : totalDetections > 0
                  ? `${totalDetections} Flagged`
                  : 'Clear'}
            </span>
          </div>
          <p className="mt-2 text-xs text-slate-400">
            {failedVerifications > 0
              ? `${failedVerifications} verification failure(s) require attention`
              : 'Derived from persisted scan & verification records'}
          </p>
        </GlassCard>
      </div>

      {/* Main Content Split: Recent Documents + Document Protection Status (no duplicated audit logs) */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <GlassCard className="p-5 lg:col-span-2">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h2 className="text-sm font-semibold text-white">Workspace Documents</h2>
              <p className="text-xs text-slate-400">
                Select a document to continue its privacy protection workflow
              </p>
            </div>
            <button
              type="button"
              onClick={() => setActiveSection('documents')}
              className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-medium text-cyan-200 transition hover:bg-cyan-500/25"
            >
              <Upload className="h-3.5 w-3.5" />
              Upload Document
            </button>
          </div>

          {documents.length === 0 ? (
            <EmptyState
              icon={FileCheck2}
              title="No documents in workspace"
              description="Upload a document in the Documents section to compute its fingerprint, extract content, and begin privacy protection."
              actionLabel="Go to Documents"
              onAction={() => setActiveSection('documents')}
            />
          ) : (
            <div className="space-y-2.5">
              {documents.slice(0, 6).map((doc) => (
                <div
                  key={doc.id}
                  onClick={() => {
                    selectDocument(doc.id);
                    setActiveSection('scanner');
                  }}
                  className="flex cursor-pointer items-center justify-between gap-4 rounded-xl border border-slate-800/90 bg-slate-900/50 p-3.5 transition hover:border-cyan-500/40 hover:bg-slate-900/80"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-sm font-medium text-white">{doc.name}</span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                        {doc.extension}
                      </span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-400">
                      <span>{formatBytes(doc.size)}</span>
                      <span>•</span>
                      <span className="font-mono text-[11px]">{shortHash(doc.sha256, 8)}</span>
                      <span>•</span>
                      <span>{formatTimestamp(doc.uploadedAt)}</span>
                    </div>
                  </div>
                  <StatusBadge label={doc.stage.replace('_', ' ')} tone="cyan" />
                </div>
              ))}
            </div>
          )}
        </GlassCard>

        <GlassCard className="p-5">
          <div className="mb-3 flex items-center gap-2">
            <Lock className="h-4 w-4 text-cyan-400" />
            <h2 className="text-sm font-semibold text-white">Document Protection Status</h2>
          </div>
          <div className="space-y-3 text-xs">
            <div className="flex items-center justify-between border-b border-slate-800/80 pb-2">
              <span className="text-slate-400">Duplicate Protection</span>
              <StatusBadge
                label={
                  backendState === 'connected'
                    ? 'Active'
                    : settings.autoComputeSha256
                      ? 'Available'
                      : 'Disabled'
                }
                tone={
                  backendState === 'connected'
                    ? 'emerald'
                    : settings.autoComputeSha256
                      ? 'cyan'
                      : 'amber'
                }
              />
            </div>
            <div className="flex items-center justify-between border-b border-slate-800/80 pb-2">
              <span className="text-slate-400">Secure Document Processing</span>
              <StatusBadge
                label={backendState === 'connected' ? 'Active' : 'Not Connected'}
                tone={backendState === 'connected' ? 'emerald' : 'amber'}
              />
            </div>
            <div className="flex items-center justify-between border-b border-slate-800/80 pb-2">
              <span className="text-slate-400">Privacy Scanning</span>
              <StatusBadge
                label={backendState === 'connected' ? 'Active' : 'Not Connected'}
                tone={backendState === 'connected' ? 'emerald' : 'amber'}
              />
            </div>
            <div className="flex items-center justify-between border-b border-slate-800/80 pb-2">
              <span className="text-slate-400">Redaction Verification</span>
              <StatusBadge
                label={
                  failedVerifications > 0
                    ? 'Verification Failed'
                    : verifiedRedactions > 0
                      ? 'Active'
                      : 'Verification Pending'
                }
                tone={
                  failedVerifications > 0
                    ? 'rose'
                    : verifiedRedactions > 0
                      ? 'emerald'
                      : 'amber'
                }
              />
            </div>
            <div className="flex items-center justify-between">
              <span className="text-slate-400">Processing Service Status</span>
              <StatusBadge
                label={
                  backendState === 'connected'
                    ? 'Connected'
                    : backendState === 'checking'
                      ? 'Checking'
                      : 'Not Connected'
                }
                tone={
                  backendState === 'connected'
                    ? 'emerald'
                    : backendState === 'checking'
                      ? 'cyan'
                      : 'amber'
                }
              />
            </div>
          </div>
        </GlassCard>
      </div>
    </div>
  );
};
