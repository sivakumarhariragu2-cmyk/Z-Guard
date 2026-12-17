import React from 'react';
import { Cloud, Lock, ShieldCheck } from 'lucide-react';
import type { ExtractOptions } from '../../types/zguard';

export interface CloudOcrSelectionState {
  useCloudOcr: boolean;
  cloudConsent: boolean;
  contentType: NonNullable<ExtractOptions['contentType']>;
}

interface CloudOcrConsentControlProps {
  useCloudOcr: boolean;
  cloudConsent: boolean;
  contentType: NonNullable<ExtractOptions['contentType']>;
  sarvamConfigured?: boolean;
  retentionNotice?: string;
  onChange: (next: CloudOcrSelectionState) => void;
}

export const CloudOcrConsentControl: React.FC<CloudOcrConsentControlProps> = ({
  useCloudOcr,
  cloudConsent,
  contentType,
  sarvamConfigured,
  retentionNotice,
  onChange,
}) => {
  return (
    <div className="space-y-2.5 rounded-xl border border-slate-800/90 bg-slate-900/60 p-3 text-xs">
      <div className="space-y-2">
        <label
          className={`flex cursor-pointer items-start gap-2.5 rounded-lg border p-2.5 transition ${
            !useCloudOcr
              ? 'border-emerald-500/45 bg-emerald-500/10'
              : 'border-slate-800 bg-slate-950/50 hover:border-slate-700'
          }`}
        >
          <input
            type="radio"
            name="ocr-processing-mode"
            checked={!useCloudOcr}
            onChange={() =>
              onChange({
                useCloudOcr: false,
                cloudConsent: false,
                contentType,
              })
            }
            className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-emerald-400"
          />
          <div className="min-w-0 flex-1">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 font-semibold text-white">
                <Lock className="h-3.5 w-3.5 text-emerald-400" />
                Local Processing
              </span>
              <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
                Default
              </span>
            </div>
            <p className="mt-1 text-[11px] leading-relaxed text-slate-300">
              Processes your document on this device. Your document is not sent to an external OCR
              service.
            </p>
          </div>
        </label>

        <label
          className={`flex cursor-pointer items-start gap-2.5 rounded-lg border p-2.5 transition ${
            useCloudOcr
              ? 'border-cyan-500/50 bg-cyan-500/10'
              : 'border-slate-800 bg-slate-950/50 hover:border-slate-700'
          }`}
        >
          <input
            type="radio"
            name="ocr-processing-mode"
            checked={useCloudOcr}
            onChange={() =>
              onChange({
                useCloudOcr: true,
                cloudConsent,
                contentType,
              })
            }
            className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-cyan-400"
          />
          <div className="min-w-0 flex-1">
            <span className="inline-flex items-center gap-1.5 font-semibold text-white">
              <Cloud className="h-3.5 w-3.5 text-cyan-400" />
              Cloud OCR – English &amp; Tamil
            </span>
            <p className="mt-1 text-[11px] leading-relaxed text-slate-300">
              Uses Sarvam AI to extract printed and handwritten text. Your document is sent to an
              external service for processing. Your explicit consent is required.
            </p>
          </div>
        </label>
      </div>

      {useCloudOcr && (
        <div className="space-y-2.5 border-t border-slate-800 pt-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] text-slate-400">Document Content Type</span>
            <select
              value={contentType}
              onChange={(e) =>
                onChange({
                  useCloudOcr,
                  cloudConsent,
                  contentType: e.target.value as NonNullable<ExtractOptions['contentType']>,
                })
              }
              aria-label="Document Content Type"
              className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200 outline-none focus:border-cyan-400"
            >
              <option value="mixed">Mixed Printed &amp; Handwritten</option>
              <option value="handwritten">Handwritten</option>
              <option value="printed">Printed</option>
            </select>
          </div>

          {sarvamConfigured === false && (
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-2.5 py-2 text-[11px] text-amber-200">
              Cloud OCR service is not configured. Local Processing will run instead if extraction
              is started.
            </div>
          )}

          <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-2.5 text-[11px] leading-relaxed text-amber-100">
            <p className="font-medium text-amber-200">Data Retention &amp; Consent Notice</p>
            <p className="mt-1 text-amber-100/90">
              {retentionNotice ||
                'Sarvam Document AI retains uploaded documents for 45 days by default (intermediate cache up to 8 days) unless custom enterprise zero-retention is configured.'}
            </p>
            <label className="mt-2 flex cursor-pointer items-start gap-2 font-medium text-white">
              <input
                type="checkbox"
                checked={cloudConsent}
                onChange={(e) =>
                  onChange({
                    useCloudOcr,
                    cloudConsent: e.target.checked,
                    contentType,
                  })
                }
                className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-cyan-400"
              />
              <span>
                I consent to transmit this document to Sarvam AI for OCR extraction.
              </span>
            </label>
          </div>

          {cloudConsent && (
            <div className="flex items-center gap-1.5 text-[11px] text-cyan-300">
              <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
              <span>Local processing fallback remains available if the cloud service fails.</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
