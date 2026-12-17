import React from 'react';

type BadgeTone = 'cyan' | 'violet' | 'emerald' | 'amber' | 'rose' | 'slate';

interface StatusBadgeProps {
  label: string;
  tone?: BadgeTone;
  pulse?: boolean;
}

const TONE_CLASSES: Record<BadgeTone, string> = {
  cyan: 'bg-cyan-500/10 text-cyan-300 border-cyan-500/30',
  violet: 'bg-violet-500/10 text-violet-300 border-violet-500/30',
  emerald: 'bg-emerald-500/10 text-emerald-300 border-emerald-500/30',
  amber: 'bg-amber-500/10 text-amber-300 border-amber-500/30',
  rose: 'bg-rose-500/10 text-rose-300 border-rose-500/30',
  slate: 'bg-slate-800/80 text-slate-300 border-slate-700/80',
};

const DOT_CLASSES: Record<BadgeTone, string> = {
  cyan: 'bg-cyan-400',
  violet: 'bg-violet-400',
  emerald: 'bg-emerald-400',
  amber: 'bg-amber-400',
  rose: 'bg-rose-400',
  slate: 'bg-slate-400',
};

export const StatusBadge: React.FC<StatusBadgeProps> = ({
  label,
  tone = 'slate',
  pulse = false,
}) => {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${TONE_CLASSES[tone]}`}
    >
      <span
        className={`h-1.5 w-1.5 rounded-full ${DOT_CLASSES[tone]} ${pulse ? 'animate-pulse' : ''}`}
      />
      {label}
    </span>
  );
};
