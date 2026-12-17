import React from 'react';
import { Check } from 'lucide-react';
import type { WorkflowStage } from '../../types/zguard';
import { WORKFLOW_STAGES } from '../../utils/format';

interface WorkflowStepperProps {
  currentStage: WorkflowStage | null;
}

export const WorkflowStepper: React.FC<WorkflowStepperProps> = ({ currentStage }) => {
  const currentIndex = currentStage
    ? WORKFLOW_STAGES.findIndex((s) => s.id === currentStage)
    : -1;

  return (
    <div className="overflow-x-auto pb-1">
      <div className="flex min-w-[680px] items-center justify-between gap-1">
        {WORKFLOW_STAGES.map((stage, idx) => {
          const isCompleted = currentIndex > idx;
          const isCurrent = currentIndex === idx;

          return (
            <React.Fragment key={stage.id}>
              <div className="flex flex-col items-center gap-1.5">
                <div
                  className={`flex h-7 w-7 items-center justify-center rounded-full border text-xs font-semibold transition ${
                    isCompleted
                      ? 'border-cyan-400/60 bg-cyan-500/20 text-cyan-300'
                      : isCurrent
                        ? 'border-violet-400 bg-violet-500/25 text-violet-200 shadow-[0_0_12px_rgba(139,92,246,0.35)]'
                        : 'border-slate-700/80 bg-slate-900/70 text-slate-500'
                  }`}
                >
                  {isCompleted ? <Check className="h-3.5 w-3.5" /> : idx + 1}
                </div>
                <span
                  className={`whitespace-nowrap text-[11px] font-medium ${
                    isCurrent
                      ? 'text-violet-300'
                      : isCompleted
                        ? 'text-cyan-300'
                        : 'text-slate-500'
                  }`}
                >
                  {stage.shortLabel}
                </span>
              </div>
              {idx < WORKFLOW_STAGES.length - 1 && (
                <div
                  className={`mb-5 h-px flex-1 ${
                    isCompleted ? 'bg-cyan-500/50' : 'bg-slate-800'
                  }`}
                />
              )}
            </React.Fragment>
          );
        })}
      </div>
    </div>
  );
};
