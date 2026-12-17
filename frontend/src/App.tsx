import React from 'react';
import { ZGuardProvider, useZGuard } from './context/ZGuardContext';
import { AppShell } from './components/layout/AppShell';
import { SettingsModal } from './components/layout/SettingsModal';
import { DashboardSection } from './sections/DashboardSection';
import { DocumentsSection } from './sections/DocumentsSection';
import { PrivacyScannerSection } from './sections/PrivacyScannerSection';
import { ProtectionCenterSection } from './sections/ProtectionCenterSection';
import { VerificationSection } from './sections/VerificationSection';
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
    case 'reports':
      return <ReportsAuditSection />;
  }
};

export function App() {
  return (
    <ZGuardProvider>
      <AppShell>
        <ActiveSectionView />
      </AppShell>
      <SettingsModal />
    </ZGuardProvider>
  );
}

export default App;
