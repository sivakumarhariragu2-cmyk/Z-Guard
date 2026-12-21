import React, { useRef, useState } from 'react';
import { Crop, X } from 'lucide-react';
import type { DetectionItem } from '../../types/zguard';

interface ManualRegionModalProps {
  detection: DetectionItem;
  previewUrl: string;
  onSave: (bboxNormalized: [number, number, number, number]) => Promise<void>;
  onClose: () => void;
}

export const ManualRegionModal: React.FC<ManualRegionModalProps> = ({
  detection,
  previewUrl,
  onSave,
  onClose,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const initialBox =
    detection.manualBbox &&
    detection.manualBbox.length === 4 &&
    Math.max(...detection.manualBbox) <= 1.0
      ? detection.manualBbox
      : [0.1, 0.2, 0.6, 0.3];

  const [box, setBox] = useState<[number, number, number, number]>([
    initialBox[0],
    initialBox[1],
    initialBox[2],
    initialBox[3],
  ]);
  const [dragStart, setDragStart] = useState<{ x: number; y: number } | null>(null);
  const [saving, setSaving] = useState(false);

  const clamp01 = (v: number) => Math.max(0, Math.min(1, v));

  const relativeCoords = (e: React.MouseEvent<HTMLDivElement>) => {
    const el = containerRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    return {
      x: clamp01((e.clientX - rect.left) / rect.width),
      y: clamp01((e.clientY - rect.top) / rect.height),
    };
  };

  const handleMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    const pt = relativeCoords(e);
    if (!pt) return;
    setDragStart(pt);
    setBox([pt.x, pt.y, Math.min(1, pt.x + 0.02), Math.min(1, pt.y + 0.02)]);
  };

  const handleMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!dragStart) return;
    const pt = relativeCoords(e);
    if (!pt) return;
    const x0 = Math.min(dragStart.x, pt.x);
    const y0 = Math.min(dragStart.y, pt.y);
    const x1 = Math.max(dragStart.x, pt.x);
    const y1 = Math.max(dragStart.y, pt.y);
    if (x1 - x0 >= 0.01 && y1 - y0 >= 0.01) {
      setBox([x0, y0, x1, y1]);
    }
  };

  const handleMouseUp = () => {
    setDragStart(null);
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      await onSave(box);
      onClose();
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-label="Manual Redaction Region Selection"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm"
    >
      <div className="w-full max-w-3xl rounded-2xl border border-slate-800 bg-slate-900 p-5 shadow-2xl">
        <div className="mb-3 flex items-center justify-between border-b border-slate-800 pb-3">
          <div className="flex items-center gap-2">
            <Crop className="h-4 w-4 text-cyan-400" />
            <div>
              <h3 className="text-sm font-semibold text-white">
                Select Visual Redaction Region
              </h3>
              <p className="text-xs text-slate-400">
                {detection.label} ({detection.valuePreview}) — Drag across the preview to mark the region to permanently blackout.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close region selector"
            className="rounded-lg border border-slate-700 p-1.5 text-slate-400 hover:text-white"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div
          ref={containerRef}
          onMouseDown={handleMouseDown}
          onMouseMove={handleMouseMove}
          onMouseUp={handleMouseUp}
          onMouseLeave={handleMouseUp}
          className="relative max-h-[55vh] cursor-crosshair select-none overflow-hidden rounded-xl border border-slate-800 bg-slate-950"
        >
          <img
            src={previewUrl}
            alt="Document page preview for manual redaction"
            draggable={false}
            className="block max-h-[55vh] w-full object-contain"
          />
          <div
            data-testid="manual-region-overlay"
            style={{
              left: `${box[0] * 100}%`,
              top: `${box[1] * 100}%`,
              width: `${(box[2] - box[0]) * 100}%`,
              height: `${(box[3] - box[1]) * 100}%`,
            }}
            className="pointer-events-none absolute border-2 border-cyan-400 bg-slate-950/75"
          />
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
          <div className="font-mono text-[11px] text-slate-400">
            Normalized Region: [{box.map((v) => v.toFixed(3)).join(', ')}]
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={saving}
              onClick={() => void handleSave()}
              className="rounded-lg border border-cyan-500/40 bg-cyan-500/20 px-4 py-1.5 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/30 disabled:opacity-50"
            >
              {saving ? 'Applying Redaction...' : 'Save Region & Apply Redaction'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
