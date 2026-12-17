import React from 'react';
import { ServerOff } from 'lucide-react';

interface BackendRequiredBannerProps {
  featureName: string;
  endpointPath: string;
}

export const BackendRequiredBanner: React.FC<BackendRequiredBannerProps> = ({
  featureName,
  endpointPath,
}) => {
  return (
    <div className="flex items-start gap-3 rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-sm">
      <ServerOff className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
      <div className="space-y-1">
        <p className="font-medium text-amber-200">
          {featureName} — Processing Service Unavailable
        </p>
        <p className="text-xs leading-relaxed text-amber-200/80">
          The document processing service is not connected yet. Z-Guard will not fabricate
          detections, redactions, or verification results. Start or reconnect the service to use{' '}
          {endpointPath} features.
        </p>
      </div>
    </div>
  );
};
