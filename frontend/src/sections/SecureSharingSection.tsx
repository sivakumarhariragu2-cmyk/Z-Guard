import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Check,
  Clock,
  Copy,
  KeyRound,
  Link2,
  Lock,
  RefreshCw,
  Share2,
  ShieldCheck,
  Slash,
  Unlock,
} from 'lucide-react';
import { useZGuard } from '../context/ZGuardContext';
import { createZGuardApi } from '../services/api';
import { GlassCard } from '../components/ui/GlassCard';
import { StatusBadge } from '../components/ui/StatusBadge';
import { formatTimestamp } from '../utils/format';
import type { ShareLinkCreateResponse, ShareStatus } from '../types/zguard';

interface EligibleVariantOption {
  documentId: string;
  documentName: string;
  variants: Array<'original' | 'translated'>;
}

const EXPIRY_PRESETS = [
  { label: '15 min', minutes: 15 },
  { label: '1 hour', minutes: 60 },
  { label: '24 hours', minutes: 1440 },
  { label: '7 days', minutes: 10080 },
];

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

export const SecureSharingSection: React.FC = () => {
  const {
    documents,
    activeDocumentId,
    workspaceReport,
    shareLinks,
    createShareLink,
    revokeShareLink,
    refreshShareLinks,
    backendState,
    settings,
    setActiveSection,
  } = useZGuard();

  const [verifiedVariantsByDoc, setVerifiedVariantsByDoc] = useState<
    Record<string, { original: boolean; translated: boolean }>
  >({});
  const [selectedDocId, setSelectedDocId] = useState<string>('');
  const [variant, setVariant] = useState<'original' | 'translated'>('original');
  const [expiresInMinutes, setExpiresInMinutes] = useState<number>(60);
  const [maxAccesses, setMaxAccesses] = useState<number>(5);
  const [passwordProtected, setPasswordProtected] = useState<boolean>(false);
  const [password, setPassword] = useState<string>('');
  const [isCreating, setIsCreating] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [createdResult, setCreatedResult] = useState<ShareLinkCreateResponse | null>(null);
  const [copiedToken, setCopiedToken] = useState(false);
  const [filterBySelectedDoc, setFilterBySelectedDoc] = useState(false);

  // Probe backend verification status for all workspace documents so every eligible artifact shows accurately
  useEffect(() => {
    if (backendState !== 'connected' || documents.length === 0) {
      setVerifiedVariantsByDoc({});
      return;
    }
    let cancelled = false;
    const api = createZGuardApi(settings.apiBaseUrl);

    void Promise.all(
      documents.map(async (doc) => {
        const [origVer, trVer] = await Promise.all([
          api.getVerification(doc.id, 'original').catch(() => null),
          api.getVerification(doc.id, 'translated').catch(() => null),
        ]);
        return {
          id: doc.id,
          original: origVer?.status === 'Verified',
          translated: trVer?.status === 'Verified',
        };
      })
    ).then((results) => {
      if (cancelled) return;
      const map: Record<string, { original: boolean; translated: boolean }> = {};
      for (const item of results) {
        map[item.id] = { original: item.original, translated: item.translated };
      }
      setVerifiedVariantsByDoc(map);
    });

    return () => {
      cancelled = true;
    };
  }, [backendState, documents, settings.apiBaseUrl]);

  const eligibleDocs = useMemo<EligibleVariantOption[]>(() => {
    const reportByDoc = new Map(
      (workspaceReport?.documents ?? []).map((item) => [item.document.id, item])
    );

    const options: EligibleVariantOption[] = [];
    for (const doc of documents) {
      const probed = verifiedVariantsByDoc[doc.id];
      const rep = reportByDoc.get(doc.id);
      const origEligible =
        Boolean(probed?.original) ||
        doc.verificationReport?.status === 'Verified' ||
        Boolean(rep && rep.redaction.completed && rep.verification.status === 'Verified');
      const trEligible =
        Boolean(probed?.translated) ||
        doc.translatedVerificationReport?.status === 'Verified';

      const variants: Array<'original' | 'translated'> = [];
      if (origEligible) variants.push('original');
      if (trEligible) variants.push('translated');
      if (variants.length > 0) {
        options.push({
          documentId: doc.id,
          documentName: doc.name,
          variants,
        });
      }
    }
    return options;
  }, [documents, verifiedVariantsByDoc, workspaceReport]);

  useEffect(() => {
    if (eligibleDocs.length === 0) {
      setSelectedDocId('');
      return;
    }
    const existingSelection = eligibleDocs.find((d) => d.documentId === selectedDocId);
    if (existingSelection) {
      if (!existingSelection.variants.includes(variant)) {
        setVariant(existingSelection.variants[0]);
      }
      return;
    }
    const activeMatch = eligibleDocs.find((d) => d.documentId === activeDocumentId);
    const chosen = activeMatch ?? eligibleDocs[0];
    setSelectedDocId(chosen.documentId);
    setVariant(chosen.variants[0]);
  }, [eligibleDocs, selectedDocId, activeDocumentId, variant]);

  const selectedOption = eligibleDocs.find((d) => d.documentId === selectedDocId) ?? null;

  const generatedFullUrl = useMemo(() => {
    if (!createdResult) return '';
    if (typeof window === 'undefined') return createdResult.share_path;
    return `${window.location.origin}${createdResult.share_path}`;
  }, [createdResult]);

  const handleCreate = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      setErrorMsg(null);
      setCreatedResult(null);

      if (!selectedDocId) {
        setErrorMsg('Select a redacted and independently verified document to share.');
        return;
      }
      if (!Number.isFinite(expiresInMinutes) || expiresInMinutes < 1 || expiresInMinutes > 43200) {
        setErrorMsg('Expiration time must be between 1 and 43,200 minutes (30 days).');
        return;
      }
      if (!Number.isFinite(maxAccesses) || maxAccesses < 1 || maxAccesses > 1000) {
        setErrorMsg('Maximum access count must be between 1 and 1,000.');
        return;
      }
      if (passwordProtected && password.trim().length < 4) {
        setErrorMsg('Enter a password of at least 4 characters, or disable password protection.');
        return;
      }

      setIsCreating(true);
      try {
        const res = await createShareLink({
          document_id: selectedDocId,
          variant,
          expires_in_minutes: Math.floor(expiresInMinutes),
          max_accesses: Math.floor(maxAccesses),
          password_protected: passwordProtected,
          password: passwordProtected ? password : undefined,
        });
        setCreatedResult(res);
        setPassword('');
        setCopiedToken(false);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : 'Unable to create secure share link.');
      } finally {
        setIsCreating(false);
      }
    },
    [
      selectedDocId,
      variant,
      expiresInMinutes,
      maxAccesses,
      passwordProtected,
      password,
      createShareLink,
    ]
  );

  const handleCopyLink = useCallback(async () => {
    if (!generatedFullUrl) return;
    try {
      await navigator.clipboard.writeText(generatedFullUrl);
      setCopiedToken(true);
      window.setTimeout(() => setCopiedToken(false), 2500);
    } catch {
      setCopiedToken(false);
    }
  }, [generatedFullUrl]);

  const handleRevoke = useCallback(
    async (shareId: string) => {
      setRevokingId(shareId);
      setErrorMsg(null);
      try {
        await revokeShareLink(shareId);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : 'Failed to revoke share link.');
      } finally {
        setRevokingId(null);
      }
    },
    [revokeShareLink]
  );

  const visibleLinks = useMemo(() => {
    if (!filterBySelectedDoc || !selectedDocId) return shareLinks;
    return shareLinks.filter((l) => l.document_id === selectedDocId);
  }, [shareLinks, filterBySelectedDoc, selectedDocId]);

  const activeCount = shareLinks.filter((s) => s.status === 'Active').length;

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-xl font-semibold tracking-tight text-slate-100">
            Secure Sharing
          </h2>
          <p className="mt-0.5 text-sm text-slate-400">
            Generate cryptographically unique, time-limited, access-capped links exclusively for independently verified redacted documents.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <StatusBadge
            label={`${activeCount} Active Link${activeCount === 1 ? '' : 's'}`}
            tone={activeCount > 0 ? 'emerald' : 'slate'}
            pulse={activeCount > 0}
          />
          <button
            type="button"
            onClick={() => void refreshShareLinks()}
            disabled={backendState !== 'connected'}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700/80 bg-slate-900/70 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-cyan-500/40 hover:text-cyan-300 disabled:opacity-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {backendState !== 'connected' && (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-200">
          Processing service is offline. Connect the Z-Guard backend to generate or manage verified share links.
        </div>
      )}

      {eligibleDocs.length === 0 ? (
        <GlassCard className="p-6">
          <div className="flex flex-col items-start gap-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-start gap-3">
              <div className="rounded-xl border border-cyan-500/30 bg-cyan-500/10 p-3 text-cyan-300">
                <ShieldCheck className="h-6 w-6" />
              </div>
              <div>
                <h3 className="text-base font-semibold text-slate-100">
                  No Verified Protected Documents Ready to Share
                </h3>
                <p className="mt-1 max-w-2xl text-sm text-slate-400">
                  Original or unverified documents can never be shared externally. Permanently redact a document in Protection Center and pass Independent Verification first.
                </p>
              </div>
            </div>
            <div className="flex shrink-0 gap-2">
              <button
                type="button"
                onClick={() => setActiveSection('protection')}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-xs font-medium text-slate-200 transition hover:border-cyan-500/40 hover:text-cyan-300"
              >
                Open Protection Center
              </button>
              <button
                type="button"
                onClick={() => setActiveSection('verification')}
                className="rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3.5 py-2 text-xs font-semibold text-cyan-200 transition hover:bg-cyan-500/25"
              >
                Open Verification
              </button>
            </div>
          </div>
        </GlassCard>
      ) : (
        <GlassCard className="p-6">
          <div className="mb-4 flex items-center justify-between border-b border-slate-800/80 pb-3">
            <div className="flex items-center gap-2">
              <Share2 className="h-4 w-4 text-cyan-400" />
              <h3 className="text-sm font-semibold text-slate-100">
                Create Secure Share Link
              </h3>
            </div>
            <span className="text-xs text-slate-400">
              Verified Protected Artifacts Only
            </span>
          </div>

          <form onSubmit={(e) => void handleCreate(e)} className="space-y-5">
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <div>
                <label
                  htmlFor="share-document-select"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Verified Protected Document
                </label>
                <select
                  id="share-document-select"
                  value={selectedDocId}
                  onChange={(e) => setSelectedDocId(e.target.value)}
                  className="w-full rounded-lg border border-slate-700/80 bg-slate-950/80 px-3 py-2 text-sm text-slate-100 outline-none focus:border-cyan-500/60"
                >
                  {eligibleDocs.map((item) => (
                    <option key={item.documentId} value={item.documentId}>
                      {item.documentName}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label
                  htmlFor="share-variant-select"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Protected Artifact Variant
                </label>
                <select
                  id="share-variant-select"
                  value={variant}
                  onChange={(e) => setVariant(e.target.value as 'original' | 'translated')}
                  className="w-full rounded-lg border border-slate-700/80 bg-slate-950/80 px-3 py-2 text-sm text-slate-100 outline-none focus:border-cyan-500/60"
                >
                  {selectedOption?.variants.includes('original') && (
                    <option value="original">Redacted Original-Language Document</option>
                  )}
                  {selectedOption?.variants.includes('translated') && (
                    <option value="translated">Translated &amp; Redacted PDF</option>
                  )}
                </select>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
              <div>
                <label
                  htmlFor="share-expiry-minutes"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Expiration Time (minutes)
                </label>
                <input
                  id="share-expiry-minutes"
                  type="number"
                  min={1}
                  max={43200}
                  value={expiresInMinutes}
                  onChange={(e) => setExpiresInMinutes(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-700/80 bg-slate-950/80 px-3 py-2 text-sm text-slate-100 outline-none focus:border-cyan-500/60"
                />
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {EXPIRY_PRESETS.map((preset) => (
                    <button
                      key={preset.minutes}
                      type="button"
                      onClick={() => setExpiresInMinutes(preset.minutes)}
                      className={`rounded-md border px-2 py-0.5 text-[11px] transition ${
                        expiresInMinutes === preset.minutes
                          ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                          : 'border-slate-800 bg-slate-900/70 text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      {preset.label}
                    </button>
                  ))}
                </div>
              </div>

              <div>
                <label
                  htmlFor="share-max-accesses"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Access Limit (successful downloads)
                </label>
                <input
                  id="share-max-accesses"
                  type="number"
                  min={1}
                  max={1000}
                  value={maxAccesses}
                  onChange={(e) => setMaxAccesses(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-700/80 bg-slate-950/80 px-3 py-2 text-sm text-slate-100 outline-none focus:border-cyan-500/60"
                />
                <p className="mt-1.5 text-[11px] text-slate-500">
                  Failed password attempts do not consume access quota.
                </p>
              </div>

              <div>
                <div className="mb-1.5 flex items-center justify-between">
                  <label
                    htmlFor="share-password-input"
                    className="text-xs font-medium text-slate-300"
                  >
                    Optional Password Protection
                  </label>
                  <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-slate-300">
                    <input
                      id="share-password-toggle"
                      type="checkbox"
                      checked={passwordProtected}
                      onChange={(e) => {
                        setPasswordProtected(e.target.checked);
                        if (!e.target.checked) setPassword('');
                      }}
                      className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-900 text-cyan-500"
                    />
                    Require password
                  </label>
                </div>
                <input
                  id="share-password-input"
                  type="password"
                  disabled={!passwordProtected}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder={passwordProtected ? 'Minimum 4 characters' : 'Disabled'}
                  autoComplete="new-password"
                  className="w-full rounded-lg border border-slate-700/80 bg-slate-950/80 px-3 py-2 text-sm text-slate-100 outline-none focus:border-cyan-500/60 disabled:cursor-not-allowed disabled:opacity-45"
                />
                <p className="mt-1.5 text-[11px] text-slate-500">
                  Hashed with salted scrypt KDF; never stored in plaintext.
                </p>
              </div>
            </div>

            {errorMsg && (
              <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
                {errorMsg}
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
              <p className="text-xs text-slate-400">
                Every link uses a fresh random token and is checked against live verification status on every download.
              </p>
              <button
                type="submit"
                disabled={isCreating || backendState !== 'connected'}
                className="inline-flex items-center gap-2 rounded-lg border border-cyan-500/40 bg-cyan-500/20 px-4 py-2 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/30 disabled:opacity-50"
              >
                <Link2 className="h-3.5 w-3.5" />
                {isCreating ? 'Generating Link...' : 'Generate Secure Link'}
              </button>
            </div>
          </form>

          {createdResult && (
            <div className="mt-5 rounded-xl border border-emerald-500/35 bg-emerald-500/10 p-4">
              <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <div className="flex items-center gap-2 text-xs font-semibold text-emerald-200">
                    <ShieldCheck className="h-4 w-4 text-emerald-400" />
                    Secure Share Link Generated
                  </div>
                  <p className="mt-0.5 text-[11px] text-emerald-200/80">
                    Copy this link now. Only its cryptographic hash is stored on the server, so the full token will not be displayed again.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => void handleCopyLink()}
                  className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-emerald-400/40 bg-emerald-500/20 px-3 py-1.5 text-xs font-semibold text-emerald-100 transition hover:bg-emerald-500/30"
                >
                  {copiedToken ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                  {copiedToken ? 'Copied' : 'Copy Link'}
                </button>
              </div>
              <div className="mt-3 overflow-x-auto rounded-lg border border-emerald-500/25 bg-slate-950/80 px-3 py-2 font-mono text-xs text-cyan-200">
                {generatedFullUrl}
              </div>
              <div className="mt-2.5 flex flex-wrap gap-3 text-[11px] text-slate-300">
                <span>Document: {createdResult.share.document_name}</span>
                <span>•</span>
                <span>Variant: {createdResult.share.artifact_variant}</span>
                <span>•</span>
                <span>Max accesses: {createdResult.share.max_accesses}</span>
                <span>•</span>
                <span>Expires: {formatTimestamp(createdResult.share.expires_at)}</span>
                <span>•</span>
                <span>{createdResult.share.password_protected ? 'Password Protected' : 'Open Token Access'}</span>
              </div>
            </div>
          )}
        </GlassCard>
      )}

      <GlassCard className="p-6">
        <div className="mb-4 flex flex-col gap-2 border-b border-slate-800/80 pb-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h3 className="text-sm font-semibold text-slate-100">
              Generated Share Links ({visibleLinks.length})
            </h3>
            <p className="text-xs text-slate-400">
              Independent access controls and real-time revocation state per link.
            </p>
          </div>
          {selectedDocId && (
            <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-300">
              <input
                type="checkbox"
                checked={filterBySelectedDoc}
                onChange={(e) => setFilterBySelectedDoc(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-900 text-cyan-500"
              />
              Filter by selected document
            </label>
          )}
        </div>

        {visibleLinks.length === 0 ? (
          <div className="py-10 text-center text-sm text-slate-400">
            No secure sharing links have been created yet.
          </div>
        ) : (
          <div className="space-y-3">
            {visibleLinks.map((link) => (
              <div
                key={link.id}
                className="flex flex-col justify-between gap-3 rounded-xl border border-slate-800/90 bg-slate-950/60 p-4 md:flex-row md:items-center"
              >
                <div className="space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold text-slate-100">
                      {link.document_name}
                    </span>
                    <StatusBadge
                      label={link.status}
                      tone={statusTone(link.status)}
                      pulse={link.status === 'Active'}
                    />
                    <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                      {link.artifact_variant} • {link.artifact_format}
                    </span>
                    <span className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900/90 px-1.5 py-0.5 text-[11px] text-slate-300">
                      {link.password_protected ? (
                        <>
                          <Lock className="h-3 w-3 text-violet-300" />
                          Password
                        </>
                      ) : (
                        <>
                          <Unlock className="h-3 w-3 text-slate-400" />
                          No Password
                        </>
                      )}
                    </span>
                  </div>

                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-400">
                    <span className="inline-flex items-center gap-1 font-mono text-slate-300">
                      <KeyRound className="h-3 w-3 text-cyan-400" />
                      {link.token_prefix}…
                    </span>
                    <span>
                      Accesses: <strong className="text-slate-200">{link.access_count} / {link.max_accesses}</strong>
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <Clock className="h-3 w-3" />
                      Expires {formatTimestamp(link.expires_at)}
                    </span>
                  </div>
                </div>

                <div className="flex shrink-0 items-center gap-2">
                  {link.status === 'Active' ? (
                    <button
                      type="button"
                      disabled={revokingId === link.id}
                      onClick={() => void handleRevoke(link.id)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-200 transition hover:bg-rose-500/20 disabled:opacity-50"
                    >
                      <Slash className="h-3.5 w-3.5" />
                      {revokingId === link.id ? 'Revoking...' : 'Revoke'}
                    </button>
                  ) : (
                    <span className="text-xs text-slate-500">Access Closed</span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </GlassCard>
    </div>
  );
};
