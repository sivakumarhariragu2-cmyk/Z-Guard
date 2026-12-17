import React, { useState } from 'react';
import { Download, FileBarChart2, FileText, History, RefreshCw } from 'lucide-react';
import { useZGuard } from '../context/ZGuardContext';
import { GlassCard } from '../components/ui/GlassCard';
import { StatusBadge } from '../components/ui/StatusBadge';
import { createZGuardApi } from '../services/api';
import { formatBytes, formatTimestamp, shortHash } from '../utils/format';

type ReportTab = 'processing' | 'privacy' | 'redaction' | 'verification';

export const ReportsAuditSection: React.FC = () => {
  const {
    documents,
    activeDocument,
    auditLogs,
    workspaceReport,
    refreshWorkspaceData,
    backendState,
    settings,
    recordAuditEvent,
  } = useZGuard();
  const [activeTab, setActiveTab] = useState<ReportTab>('processing');

  const handleExportJson = () => {
    const payload = workspaceReport ?? {
      generatedAt: new Date().toISOString(),
      platform: 'Z-Guard Enterprise',
      documents: documents.map((d) => ({
        id: d.id,
        name: d.name,
        size: d.size,
        sha256: d.sha256,
        stage: d.stage,
        uploadedAt: d.uploadedAt,
        detectionsCount: d.detections.length,
      })),
      auditLogs,
    };

    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `zguard-audit-report-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);

    recordAuditEvent('REPORT_EXPORTED', 'success', 'Exported workspace JSON audit report.');
  };

  const handleExportPdf = (docId?: string) => {
    if (backendState !== 'connected') return;
    const api = createZGuardApi(settings.apiBaseUrl);
    const url = docId ? api.getDocumentReportPdfUrl(docId) : api.getWorkspaceReportPdfUrl();
    window.open(url, '_blank', 'noopener,noreferrer');
  };

  const reportDocs = workspaceReport?.documents ?? [];

  return (
    <div className="space-y-6">
      {/* Report Type Selector & Export */}
      <GlassCard className="p-5">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex flex-wrap gap-2">
            {(
              [
                { id: 'processing', label: 'Document Processing' },
                { id: 'privacy', label: 'Privacy Risk' },
                { id: 'redaction', label: 'Redaction' },
                { id: 'verification', label: 'Verification' },
              ] as { id: ReportTab; label: string }[]
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`rounded-lg border px-3.5 py-2 text-xs font-medium transition ${
                  activeTab === tab.id
                    ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                    : 'border-slate-800 bg-slate-900/60 text-slate-400 hover:text-slate-200'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {backendState === 'connected' && (
              <button
                type="button"
                onClick={() => void refreshWorkspaceData()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs font-medium text-slate-200 hover:border-cyan-500/40"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Refresh
              </button>
            )}
            <button
              type="button"
              onClick={handleExportJson}
              className="inline-flex items-center gap-2 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3.5 py-2 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/25"
            >
              <Download className="h-3.5 w-3.5" />
              Export JSON
            </button>
            <button
              type="button"
              disabled={backendState !== 'connected'}
              onClick={() => handleExportPdf()}
              className="inline-flex items-center gap-2 rounded-lg border border-violet-500/40 bg-violet-500/15 px-3.5 py-2 text-xs font-semibold text-violet-100 transition hover:bg-violet-500/25 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <FileText className="h-3.5 w-3.5" />
              Export Workspace PDF
            </button>
            {activeDocument && backendState === 'connected' && (
              <button
                type="button"
                onClick={() => handleExportPdf(activeDocument.id)}
                className="inline-flex items-center gap-2 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3.5 py-2 text-xs font-semibold text-emerald-100 transition hover:bg-emerald-500/25"
              >
                <FileText className="h-3.5 w-3.5" />
                Active Doc PDF
              </button>
            )}
          </div>
        </div>
      </GlassCard>

      {/* Processing History Table */}
      <GlassCard className="p-5">
        <div className="mb-4 flex items-center gap-2">
          <FileBarChart2 className="h-4 w-4 text-cyan-400" />
          <h2 className="text-sm font-semibold text-white">
            {activeTab === 'processing' && 'Document Processing Report'}
            {activeTab === 'privacy' && 'Privacy Risk Report'}
            {activeTab === 'redaction' && 'Redaction Report'}
            {activeTab === 'verification' && 'Verification Report'}
          </h2>
        </div>

        {reportDocs.length === 0 && documents.length === 0 ? (
          <p className="rounded-xl border border-dashed border-slate-800 bg-slate-900/30 p-8 text-center text-xs text-slate-400">
            No documents in workspace yet. Reports will populate from real ingested documents.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-slate-400">
                  <th className="pb-2.5 font-medium">Document</th>
                  <th className="pb-2.5 font-medium">Size</th>
                  <th className="pb-2.5 font-medium">Document Digest</th>
                  <th className="pb-2.5 font-medium">Extraction</th>
                  <th className="pb-2.5 font-medium">Detections</th>
                  <th className="pb-2.5 font-medium">Redaction</th>
                  <th className="pb-2.5 font-medium">Verification</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {reportDocs.length > 0
                  ? reportDocs.map((item) => (
                      <tr key={item.document.id} className="text-slate-200">
                        <td className="py-3 font-medium text-white">{item.document.name}</td>
                        <td className="py-3 text-slate-400">{formatBytes(item.document.size)}</td>
                        <td className="py-3 font-mono text-[11px] text-cyan-300">
                          {shortHash(item.document.sha256, 10)}
                        </td>
                        <td className="py-3">
                          {item.extraction.completed ? (
                            <StatusBadge
                              label={`${item.extraction.method} (${item.extraction.total_pages}p)`}
                              tone={item.extraction.needs_review ? 'amber' : 'cyan'}
                            />
                          ) : (
                            <StatusBadge label="Pending" tone="slate" />
                          )}
                        </td>
                        <td className="py-3">{item.privacy_scan.total_detections}</td>
                        <td className="py-3">
                          {item.redaction.completed ? (
                            <StatusBadge
                              label={`${item.redaction.redacted_regions_count} regions`}
                              tone="violet"
                            />
                          ) : (
                            <StatusBadge label="Not Redacted" tone="slate" />
                          )}
                        </td>
                        <td className="py-3">
                          <StatusBadge
                            label={item.verification.status}
                            tone={
                              item.verification.status === 'Verified'
                                ? 'emerald'
                                : item.verification.status === 'Failed'
                                  ? 'rose'
                                  : 'amber'
                            }
                          />
                        </td>
                      </tr>
                    ))
                  : documents.map((doc) => (
                      <tr key={doc.id} className="text-slate-200">
                        <td className="py-3 font-medium text-white">{doc.name}</td>
                        <td className="py-3 text-slate-400">{formatBytes(doc.size)}</td>
                        <td className="py-3 font-mono text-[11px] text-cyan-300">
                          {shortHash(doc.sha256, 10)}
                        </td>
                        <td className="py-3">
                          <StatusBadge label={doc.stage.replace('_', ' ')} tone="cyan" />
                        </td>
                        <td className="py-3">{doc.detections.length}</td>
                        <td className="py-3">{doc.redaction ? 'Redacted' : 'Pending'}</td>
                        <td className="py-3">
                          <StatusBadge
                            label={doc.verificationReport?.status ?? 'Verification Pending'}
                            tone={
                              doc.verificationReport?.status === 'Verified'
                                ? 'emerald'
                                : doc.verificationReport?.status === 'Failed'
                                  ? 'rose'
                                  : 'amber'
                            }
                          />
                        </td>
                      </tr>
                    ))}
              </tbody>
            </table>
          </div>
        )}
      </GlassCard>

      {/* Audit Logs */}
      <GlassCard className="p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <History className="h-4 w-4 text-violet-400" />
            <h2 className="text-sm font-semibold text-white">
              Audit Logs ({auditLogs.length})
            </h2>
          </div>
          <span className="text-[11px] text-slate-400">
            Operational audit trail (raw sensitive values excluded)
          </span>
        </div>
        <div className="max-h-80 space-y-2 overflow-y-auto pr-1">
          {auditLogs.map((evt) => (
            <div
              key={evt.id}
              className="flex flex-wrap items-start justify-between gap-2 rounded-lg border border-slate-800/90 bg-slate-900/50 p-3 text-xs"
            >
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-[10px] text-slate-500">{evt.id}</span>
                  <span className="font-mono text-[11px] font-semibold text-cyan-300">
                    {evt.action}
                  </span>
                  <StatusBadge
                    label={evt.severity}
                    tone={
                      evt.severity === 'success'
                        ? 'emerald'
                        : evt.severity === 'warning'
                          ? 'amber'
                          : evt.severity === 'error'
                            ? 'rose'
                            : 'slate'
                    }
                  />
                  {evt.documentName && (
                    <span className="text-[11px] text-slate-400">• {evt.documentName}</span>
                  )}
                </div>
                <p className="text-slate-300">{evt.detail}</p>
              </div>
              <span className="font-mono text-[11px] text-slate-500">
                {formatTimestamp(evt.timestamp)}
              </span>
            </div>
          ))}
        </div>
      </GlassCard>
    </div>
  );
};
