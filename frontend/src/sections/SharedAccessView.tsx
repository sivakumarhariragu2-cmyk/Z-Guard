import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  Clock,
  Download,
  Lock,
  Shield,
  ShieldCheck,
} from 'lucide-react';
import { createZGuardApi } from '../services/api';
import { useZGuard } from '../context/ZGuardContext';
import { StatusBadge } from '../components/ui/StatusBadge';
import { formatTimestamp } from '../utils/format';
import type { SharePublicInfo, ShareStatus } from '../types/zguard';

interface SharedAccessViewProps {
  token: string;
  onExitShareView?: () => void;
}

function statusTone(status: ShareStatus): 'emerald' | 'amber' | 'violet' | 'rose' {
  switch (status) {
    case 'Active':
      return 'emerald';
    case 'Expired':
      return 'amber';
    case 'Access Limit Reached':
      return 'violet';
    case 'Revoked':
      return 'rose';
  }
}

export const SharedAccessView: React.FC<SharedAccessViewProps> = ({
  token,
  onExitShareView,
}) => {
  const { settings } = useZGuard();
  const [info, setInfo] = useState<SharePublicInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [password, setPassword] = useState('');
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [downloadSuccess, setDownloadSuccess] = useState<string | null>(null);
  const [unlockedImage, setUnlockedImage] = useState<{ url: string; filename: string } | null>(null);

  useEffect(() => {
    return () => {
      if (unlockedImage?.url) {
        URL.revokeObjectURL(unlockedImage.url);
      }
    };
  }, [unlockedImage]);

  const loadShareInfo = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const api = createZGuardApi(settings.apiBaseUrl);
      const data = await api.getPublicShareInfo(token);
      setInfo(data);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Unable to validate share link.');
      setInfo(null);
    } finally {
      setLoading(false);
    }
  }, [settings.apiBaseUrl, token]);

  useEffect(() => {
    void loadShareInfo();
  }, [loadShareInfo]);

  const handleDownload = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      if (!info) return;
      setDownloadError(null);
      setDownloadSuccess(null);

      if (info.password_protected && !password.trim()) {
        setDownloadError('Password is required to access this document.');
        return;
      }

      setDownloading(true);
      try {
        const api = createZGuardApi(settings.apiBaseUrl);
        const { blob, filename, mimeType } = await api.downloadSharedDocument(
          token,
          info.password_protected ? password : undefined
        );
        const url = URL.createObjectURL(blob);
        const isImage =
          mimeType.startsWith('image/') ||
          ['png', 'jpg', 'jpeg'].includes(info.artifact_format.toLowerCase());
        setPassword('');

        if (isImage) {
          setUnlockedImage((prev) => {
            if (prev?.url) URL.revokeObjectURL(prev.url);
            return { url, filename };
          });
          setDownloadSuccess(`Unlocked verified protected image: ${filename}`);
        } else {
          const a = document.createElement('a');
          a.href = url;
          a.download = filename;
          document.body.appendChild(a);
          a.click();
          a.remove();
          URL.revokeObjectURL(url);
          setDownloadSuccess(`Downloaded verified protected file: ${filename}`);
        }
        await loadShareInfo();
      } catch (err) {
        setDownloadError(err instanceof Error ? err.message : 'Protected document download denied.');
        await loadShareInfo();
      } finally {
        setDownloading(false);
      }
    },
    [info, password, settings.apiBaseUrl, token, loadShareInfo]
  );

  const canDownload = Boolean(info && info.status === 'Active' && info.verified_protected);

  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-[#060913] px-4 py-10 text-slate-100">
      <div className="w-full max-w-lg rounded-2xl border border-slate-800/80 bg-slate-900/75 p-6 shadow-2xl backdrop-blur-md">
        <div className="mb-5 flex items-center justify-between border-b border-slate-800/80 pb-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl border border-cyan-500/40 bg-cyan-500/10 text-cyan-300">
              <Shield className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-base font-semibold tracking-tight text-white">
                Z-Guard Secure Share
              </h1>
              <p className="text-xs text-slate-400">
                Verified Redacted Document Delivery
              </p>
            </div>
          </div>
          {onExitShareView && (
            <button
              type="button"
              onClick={onExitShareView}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950/70 px-2.5 py-1.5 text-xs text-slate-300 hover:border-cyan-500/40 hover:text-cyan-200"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Workspace
            </button>
          )}
        </div>

        {loading ? (
          <div className="py-10 text-center text-sm text-slate-400">
            Validating secure share token...
          </div>
        ) : loadError || !info ? (
          <div className="space-y-3 rounded-xl border border-rose-500/35 bg-rose-500/10 p-4 text-sm text-rose-200">
            <div className="flex items-center gap-2 font-semibold">
              <AlertTriangle className="h-4 w-4 text-rose-400" />
              Share Link Unavailable
            </div>
            <p className="text-xs text-rose-200/90">
              {loadError ?? 'This share link is invalid or no longer available.'}
            </p>
          </div>
        ) : (
          <form onSubmit={(e) => void handleDownload(e)} className="space-y-5">
            <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-4 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-sm font-semibold text-slate-100">
                  {info.document_name}
                </span>
                <StatusBadge
                  label={info.status}
                  tone={statusTone(info.status)}
                  pulse={info.status === 'Active'}
                />
              </div>

              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
                <span className="rounded border border-slate-800 bg-slate-900 px-2 py-0.5 uppercase text-slate-300">
                  {info.artifact_variant} • {info.artifact_format}
                </span>
                {info.verified_protected ? (
                  <span className="inline-flex items-center gap-1 text-emerald-300">
                    <ShieldCheck className="h-3.5 w-3.5" />
                    Independently Verified Protected
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 text-rose-300">
                    <AlertTriangle className="h-3.5 w-3.5" />
                    Verification Gate Blocked
                  </span>
                )}
              </div>

              <div className="grid grid-cols-2 gap-2 pt-1 text-xs text-slate-400">
                <div>
                  Remaining accesses:{' '}
                  <strong className="text-slate-200">
                    {info.remaining_accesses} / {info.max_accesses}
                  </strong>
                </div>
                <div className="inline-flex items-center gap-1">
                  <Clock className="h-3 w-3" />
                  <span>Expires {formatTimestamp(info.expires_at)}</span>
                </div>
              </div>
            </div>

            {info.status !== 'Active' && (
              <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-3.5 text-xs text-amber-200">
                {info.status === 'Expired' && 'This secure share link has expired.'}
                {info.status === 'Revoked' && 'This secure share link has been revoked by the owner.'}
                {info.status === 'Access Limit Reached' &&
                  'This secure share link has reached its maximum allowed downloads.'}
              </div>
            )}

            {canDownload && info.password_protected && (
              <div>
                <label
                  htmlFor="recipient-share-password"
                  className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-slate-300"
                >
                  <Lock className="h-3.5 w-3.5 text-violet-300" />
                  Share Password Required
                </label>
                <input
                  id="recipient-share-password"
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Enter access password"
                  className="w-full rounded-lg border border-slate-700/80 bg-slate-950/90 px-3 py-2 text-sm text-slate-100 outline-none focus:border-cyan-500/60"
                />
              </div>
            )}

            {downloadError && (
              <div className="rounded-lg border border-rose-500/35 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
                {downloadError}
              </div>
            )}

            {downloadSuccess && (
              <div className="rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-200">
                {downloadSuccess}
              </div>
            )}

            {unlockedImage && (
              <div className="space-y-3 rounded-xl border border-emerald-500/35 bg-slate-950/80 p-3">
                <div className="flex items-center justify-between gap-2 text-xs text-emerald-200">
                  <span className="font-semibold">Verified Protected Image Preview</span>
                  <a
                    href={unlockedImage.url}
                    download={unlockedImage.filename}
                    className="inline-flex items-center gap-1 rounded-lg border border-emerald-400/40 bg-emerald-500/20 px-2.5 py-1 text-[11px] font-semibold text-emerald-100 hover:bg-emerald-500/30"
                  >
                    <Download className="h-3 w-3" />
                    Download Image
                  </a>
                </div>
                <img
                  src={unlockedImage.url}
                  alt="Verified Protected Shared Image"
                  className="max-h-72 w-full rounded-lg border border-slate-800 object-contain bg-slate-900"
                />
              </div>
            )}

            <button
              type="submit"
              disabled={!canDownload || downloading}
              className="inline-flex w-full items-center justify-center gap-2 rounded-xl border border-cyan-500/40 bg-cyan-500/20 px-4 py-2.5 text-sm font-semibold text-cyan-100 transition hover:bg-cyan-500/30 disabled:cursor-not-allowed disabled:opacity-45"
            >
              <Download className="h-4 w-4" />
              {downloading
                ? 'Verifying & Unlocking...'
                : ['png', 'jpg', 'jpeg'].includes(info.artifact_format.toLowerCase())
                  ? 'Unlock & View Protected Image'
                  : 'Download Protected Document'}
            </button>
          </form>
        )}
      </div>
    </div>
  );
};
