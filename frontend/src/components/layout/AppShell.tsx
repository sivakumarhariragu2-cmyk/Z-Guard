import React, { useState } from 'react';
import {
  FileText,
  FolderLock,
  LayoutDashboard,
  Menu,
  ScanSearch,
  Settings,
  Share2,
  ShieldAlert,
  ShieldCheck,
  User,
  X,
  FileBarChart2,
  ChevronDown,
} from 'lucide-react';
import type { NavSectionId } from '../../types/zguard';
import { useZGuard } from '../../context/ZGuardContext';
import { WorkflowStepper } from '../ui/WorkflowStepper';
import { formatBytes } from '../../utils/format';

export const NAV_ITEMS: {
  id: NavSectionId;
  label: string;
  subtitle: string;
  icon: React.ComponentType<{ className?: string }>;
}[] = [
  { id: 'dashboard', label: 'Dashboard', subtitle: 'Overview & Risk Posture', icon: LayoutDashboard },
  { id: 'documents', label: 'Documents', subtitle: 'Ingest & SHA-256 Library', icon: FolderLock },
  { id: 'scanner', label: 'Privacy Scanner', subtitle: 'Extraction, OCR & PII', icon: ScanSearch },
  { id: 'protection', label: 'Protection Center', subtitle: 'Review, Mask & Redact', icon: ShieldAlert },
  { id: 'verification', label: 'Verification', subtitle: 'Integrity & Residual Checks', icon: ShieldCheck },
  { id: 'sharing', label: 'Secure Sharing', subtitle: 'Verified Time-Limited Links', icon: Share2 },
  { id: 'reports', label: 'Reports & Audit', subtitle: 'Compliance & Export', icon: FileBarChart2 },
];

export const AppShell: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const {
    activeSection,
    setActiveSection,
    documents,
    activeDocument,
    selectDocument,
    setIsSettingsOpen,
    setSettingsTab,
  } = useZGuard();

  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [profileMenuOpen, setProfileMenuOpen] = useState(false);

  const currentNav = NAV_ITEMS.find((item) => item.id === activeSection) ?? NAV_ITEMS[0];

  const handleNavClick = (id: NavSectionId) => {
    setActiveSection(id);
    setMobileMenuOpen(false);
  };

  return (
    <div className="flex min-h-screen bg-[#060913] text-slate-100">
      {/* Subtle radial ambient glow */}
      <div className="pointer-events-none fixed inset-0 overflow-hidden">
        <div className="absolute -top-40 left-1/4 h-96 w-96 rounded-full bg-cyan-500/8 blur-[120px]" />
        <div className="absolute -bottom-40 right-1/4 h-96 w-96 rounded-full bg-violet-500/8 blur-[120px]" />
      </div>

      {/* Mobile overlay */}
      {mobileMenuOpen && (
        <div
          className="fixed inset-0 z-30 bg-slate-950/75 backdrop-blur-xs lg:hidden"
          onClick={() => setMobileMenuOpen(false)}
        />
      )}

      {/* Sidebar: Exactly 6 main navigation sections */}
      <aside
        className={`fixed inset-y-0 left-0 z-40 flex w-72 flex-col border-r border-slate-800/80 bg-[#080d1a]/95 backdrop-blur-xl transition-transform duration-200 lg:static lg:translate-x-0 ${
          mobileMenuOpen ? 'translate-x-0' : '-translate-x-full'
        }`}
      >
        <div className="flex h-16 items-center justify-between border-b border-slate-800/80 px-5">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl border border-cyan-400/40 bg-gradient-to-br from-cyan-500/20 to-violet-500/20 shadow-[0_0_16px_rgba(34,211,238,0.2)]">
              <ShieldCheck className="h-5 w-5 text-cyan-300" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <span className="text-base font-bold tracking-tight text-white">Z-GUARD</span>
                <span className="rounded border border-cyan-500/30 bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan-300">
                  ENTERPRISE
                </span>
              </div>
              <p className="text-[11px] text-slate-400">Document Privacy Platform</p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setMobileMenuOpen(false)}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 lg:hidden"
            aria-label="Close navigation menu"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <nav aria-label="Primary Sidebar Navigation" className="flex-1 space-y-1.5 overflow-y-auto px-3 py-4">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = activeSection === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => handleNavClick(item.id)}
                aria-current={isActive ? 'page' : undefined}
                className={`group flex w-full items-center gap-3 rounded-xl border px-3.5 py-2.5 text-left transition ${
                  isActive
                    ? 'border-cyan-500/40 bg-gradient-to-r from-cyan-500/15 via-cyan-500/5 to-transparent text-white shadow-[0_0_20px_rgba(34,211,238,0.08)]'
                    : 'border-transparent text-slate-400 hover:border-slate-800 hover:bg-slate-900/60 hover:text-slate-200'
                }`}
              >
                <div
                  className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border transition ${
                    isActive
                      ? 'border-cyan-400/40 bg-cyan-500/15 text-cyan-300'
                      : 'border-slate-800 bg-slate-900/80 text-slate-400 group-hover:text-cyan-300'
                  }`}
                >
                  <Icon className="h-4 w-4" />
                </div>
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium">{item.label}</div>
                  <div className="truncate text-[11px] text-slate-500">{item.subtitle}</div>
                </div>
              </button>
            );
          })}
        </nav>
      </aside>

      {/* Main Content Area */}
      <div className="relative z-10 flex min-w-0 flex-1 flex-col">
        {/* Top Header */}
        <header className="sticky top-0 z-20 flex h-16 items-center justify-between border-b border-slate-800/80 bg-[#060913]/85 px-4 backdrop-blur-xl sm:px-6">
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => setMobileMenuOpen(true)}
              className="rounded-lg border border-slate-800 bg-slate-900/70 p-2 text-slate-300 hover:border-cyan-500/40 lg:hidden"
              aria-label="Open navigation menu"
            >
              <Menu className="h-5 w-5" />
            </button>
            <div>
              <h1 className="text-base font-semibold text-white sm:text-lg">{currentNav.label}</h1>
              <p className="hidden text-xs text-slate-400 sm:block">{currentNav.subtitle}</p>
            </div>
          </div>

          <div className="flex items-center gap-3">
            {/* Active Document Quick Selector */}
            {documents.length > 0 && (
              <div className="hidden items-center gap-2 rounded-lg border border-slate-800 bg-slate-900/80 px-2.5 py-1.5 md:flex">
                <FileText className="h-3.5 w-3.5 text-cyan-400" />
                <select
                  aria-label="Active Document Context"
                  value={activeDocument?.id ?? ''}
                  onChange={(e) => selectDocument(e.target.value || null)}
                  className="max-w-[200px] bg-transparent text-xs font-medium text-slate-200 focus:outline-none"
                >
                  {documents.map((doc) => (
                    <option key={doc.id} value={doc.id} className="bg-slate-900 text-slate-100">
                      {doc.name}
                    </option>
                  ))}
                </select>
              </div>
            )}

            {/* Profile / Settings Menu */}
            <div className="relative">
              <button
                type="button"
                onClick={() => setProfileMenuOpen((v) => !v)}
                aria-expanded={profileMenuOpen}
                aria-haspopup="menu"
                className="flex items-center gap-2 rounded-xl border border-slate-800 bg-slate-900/80 px-2.5 py-1.5 text-sm text-slate-200 transition hover:border-cyan-500/40"
              >
                <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br from-cyan-500/30 to-violet-500/30 text-cyan-200">
                  <User className="h-4 w-4" />
                </div>
                <span className="hidden text-xs font-medium sm:inline">Workspace</span>
                <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
              </button>

              {profileMenuOpen && (
                <div
                  role="menu"
                  className="glass-panel absolute right-0 mt-2 w-48 rounded-xl border border-slate-700/80 p-1.5 shadow-2xl"
                >
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setProfileMenuOpen(false);
                      setSettingsTab('general');
                      setIsSettingsOpen(true);
                    }}
                    className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-xs font-medium text-slate-200 transition hover:bg-cyan-500/10 hover:text-cyan-200"
                  >
                    <Settings className="h-4 w-4 text-cyan-400" />
                    Settings
                  </button>
                </div>
              )}
            </div>
          </div>
        </header>

        {/* Persistent Active Document Context Bar */}
        {activeDocument && (
          <div className="border-b border-slate-800/80 bg-slate-900/45 px-4 py-3 sm:px-6">
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="font-semibold text-cyan-300">Active Document:</span>
                <span className="font-medium text-white">{activeDocument.name}</span>
                <span className="text-slate-500">•</span>
                <span className="text-slate-400">{formatBytes(activeDocument.size)}</span>
              </div>
            </div>
            <WorkflowStepper currentStage={activeDocument.stage} />
          </div>
        )}

        {/* Main View */}
        <main className="flex-1 p-4 sm:p-6">{children}</main>
      </div>
    </div>
  );
};
