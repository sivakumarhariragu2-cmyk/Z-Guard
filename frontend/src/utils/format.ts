import type { WorkflowStage } from '../types/zguard';

export function formatBytes(bytes: number): string {
  if (bytes === 0) return '0 B';
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  const value = bytes / Math.pow(k, i);
  return `${value.toFixed(i === 0 ? 0 : 1)} ${sizes[i]}`;
}

export function formatTimestamp(iso: string): string {
  try {
    return new Date(iso).toLocaleString(undefined, {
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  } catch {
    return iso;
  }
}

export function shortHash(hash: string, chars = 12): string {
  if (!hash) return '—';
  return `${hash.slice(0, chars)}…${hash.slice(-6)}`;
}

export const WORKFLOW_STAGES: { id: WorkflowStage; label: string; shortLabel: string }[] = [
  { id: 'uploaded', label: 'Upload', shortLabel: 'Upload' },
  { id: 'duplicate_checked', label: 'Duplicate Check', shortLabel: 'SHA-256' },
  { id: 'extracted', label: 'Extraction & OCR', shortLabel: 'Extract' },
  { id: 'scanned', label: 'Privacy Scan', shortLabel: 'Scan' },
  { id: 'reviewed', label: 'Human Review', shortLabel: 'Review' },
  { id: 'transformed', label: 'Translate / Summary', shortLabel: 'AI Ops' },
  { id: 'redacted', label: 'Redaction', shortLabel: 'Redact' },
  { id: 'verified', label: 'Verification', shortLabel: 'Verify' },
  { id: 'reported', label: 'Report & Audit', shortLabel: 'Report' },
];

export const SUPPORTED_FORMATS = [
  { ext: 'PDF', label: 'PDF Documents', mode: 'Backend OCR / Parser' },
  { ext: 'DOCX', label: 'Word Documents', mode: 'Backend Parser' },
  { ext: 'PNG / JPG', label: 'Scanned Images', mode: 'Backend OCR Engine' },
  { ext: 'TXT / MD', label: 'Plain Text & Markdown', mode: 'Client Preview + Backend Scan' },
  { ext: 'CSV / JSON', label: 'Structured Data', mode: 'Client Preview + Backend Scan' },
];
