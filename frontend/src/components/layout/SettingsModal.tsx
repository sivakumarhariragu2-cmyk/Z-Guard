import React, { useState } from 'react';
import { Check, Settings, X } from 'lucide-react';
import { useZGuard } from '../../context/ZGuardContext';

export const SettingsModal: React.FC = () => {
  const { isSettingsOpen, setIsSettingsOpen, settings, updateSettings, recordAuditEvent } =
    useZGuard();

  const [draft, setDraft] = useState(settings);
  const [saved, setSaved] = useState(false);

  if (!isSettingsOpen) return null;

  const handleSave = (e: React.FormEvent) => {
    e.preventDefault();
    updateSettings(draft);
    recordAuditEvent('SETTINGS_UPDATED', 'info', 'User preferences updated.');
    setSaved(true);
    setTimeout(() => {
      setSaved(false);
      setIsSettingsOpen(false);
    }, 600);
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="settings-modal-title"
    >
      <div className="glass-panel w-full max-w-md rounded-2xl border border-cyan-500/30 p-6 shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-800 pb-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl border border-cyan-500/30 bg-cyan-500/10 text-cyan-300">
              <Settings className="h-4 w-4" />
            </div>
            <div>
              <h2 id="settings-modal-title" className="text-base font-semibold text-white">
                Settings
              </h2>
              <p className="text-xs text-slate-400">
                Configure privacy defaults and language preferences
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setIsSettingsOpen(false)}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
            aria-label="Close settings"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSave} className="mt-5 space-y-4">
          <div>
            <label className="block text-xs font-medium text-slate-300">
              Default Redaction Label
            </label>
            <input
              type="text"
              value={draft.defaultMaskingToken}
              onChange={(e) => setDraft({ ...draft, defaultMaskingToken: e.target.value })}
              className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-900/90 px-3 py-2 font-mono text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-300">
              Preferred Translation Language
            </label>
            <select
              value={draft.preferredLanguage}
              onChange={(e) => setDraft({ ...draft, preferredLanguage: e.target.value })}
              className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-900/90 px-3 py-2 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
            >
              <option value="en">English (en)</option>
              <option value="ta">Tamil (ta)</option>
            </select>
          </div>

          <div className="flex items-center justify-end gap-3 pt-2">
            <button
              type="button"
              onClick={() => setIsSettingsOpen(false)}
              className="rounded-lg border border-slate-700 bg-slate-800 px-4 py-2 text-xs font-medium text-slate-200 hover:bg-slate-700"
            >
              Cancel
            </button>
            <button
              type="submit"
              className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/20 px-4 py-2 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/30"
            >
              {saved && <Check className="h-3.5 w-3.5" />}
              {saved ? 'Saved' : 'Save Settings'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
