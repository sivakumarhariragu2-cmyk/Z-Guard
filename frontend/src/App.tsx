import React from 'react';
import { ZGuardProvider, useZGuard } from './context/ZGuardContext';
import { AppShell } from './components/layout/AppShell';
import { SettingsModal } from './components/layout/SettingsModal';
import { DashboardSection } from './sections/DashboardSection';
import { DocumentsSection } from './sections/DocumentsSection';
import { PrivacyScannerSection } from './sections/PrivacyScannerSection';
import { ProtectionCenterSection } from './sections/ProtectionCenterSection';
import { VerificationSection } from './sections/VerificationSection';
import { SecureSharingSection } from './sections/SecureSharingSection';
import { SharedAccessView } from './sections/SharedAccessView';
import { ReportsAuditSection } from './sections/ReportsAuditSection';

const ActiveSectionView: React.FC = () => {
  const { activeSection } = useZGuard();

  switch (activeSection) {
    case 'dashboard':
      return <DashboardSection />;
    case 'documents':
      return <DocumentsSection />;
    case 'scanner':
      return <PrivacyScannerSection />;
    case 'protection':
      return <ProtectionCenterSection />;
    case 'verification':
      return <VerificationSection />;
    case 'sharing':
      return <SecureSharingSection />;
    case 'reports':
      return <ReportsAuditSection />;
  }
};

export function App() {
  const [shareToken, setShareToken] = React.useState<string | null>(() => {
    if (typeof window === 'undefined') return null;
    const match = /^\/share\/([^/]+)\/?$/.exec(window.location.pathname);
    return match ? decodeURIComponent(match[1]) : null;
  });

  return (
    <ZGuardProvider>
      {shareToken ? (
        <SharedAccessView
          token={shareToken}
          onExitShareView={() => {
            window.history.pushState({}, '', '/');
            setShareToken(null);
          }}
        />
      ) : (
        <>
          <AppShell>
            <ActiveSectionView />
          </AppShell>
          <SettingsModal />
        </>
      )}
    </ZGuardProvider>
  );
}

export default App;
