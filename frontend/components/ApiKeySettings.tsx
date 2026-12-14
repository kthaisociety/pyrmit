'use client';

import { useEffect, useState } from 'react';
import { Check, KeyRound, Trash2 } from 'lucide-react';
import { authFetch } from '@/lib/auth';
import { fill, useLanguage } from '@/lib/i18n';

// The user's own OpenRouter key (issue #108). The backend never sends the key back, only whether one is set and its
// last 4 characters; `enabled` is false when the server has no API_KEY_ENCRYPTION_KEY (the shared key always pays).
export interface ApiKeyStatus {
  enabled: boolean;
  has_key: boolean;
  last4: string | null;
}

const ENDPOINT = '/api/auth/api-key';

// The settings page's look, as in Settings.tsx (HEADING, HINT, PILL repeated from there)
const HEADING = 'font-display text-[15px] font-semibold tracking-[-0.01em]';
const HINT = 'text-[13px] text-[var(--ink2)]';
const PILL = 'ui-pill inline-flex h-[34px] shrink-0 items-center gap-1.5 rounded-[11px] px-3 text-[13px] font-medium';

async function errorDetail(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    return typeof data.detail === 'string' ? data.detail : fallback;
  } catch {
    return fallback;
  }
}

export default function ApiKeySettings() {
  const { t } = useLanguage();
  const [status, setStatus] = useState<ApiKeyStatus | null>(null);
  const [loadError, setLoadError] = useState('');
  const [draft, setDraft] = useState('');
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    let cancelled = false;
    authFetch(ENDPOINT)
      .then(async (res) => {
        if (!res.ok) throw new Error();
        const data: ApiKeyStatus = await res.json();
        if (!cancelled) setStatus(data);
      })
      .catch(() => {
        if (!cancelled) setLoadError(t('settings.apiKey.loadFailed'));
      });
    return () => {
      cancelled = true;
    };
  }, [t]);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    const key = draft.trim();
    if (!key) return;
    setBusy(true);
    setError('');
    try {
      const res = await authFetch(ENDPOINT, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ api_key: key }),
      });
      if (!res.ok) throw new Error(await errorDetail(res, t('settings.apiKey.saveFailed')));
      setStatus(await res.json());
      setEditing(false);
      setSaved(true);
      setTimeout(() => setSaved(false), 3000);
    } catch (err: any) {
      setError(err.message || t('settings.apiKey.saveFailed'));
    } finally {
      setDraft(''); // the key never stays in the page, saved or not
      setBusy(false);
    }
  };

  const handleRemove = async () => {
    setBusy(true);
    setError('');
    try {
      const res = await authFetch(ENDPOINT, { method: 'DELETE' });
      if (!res.ok) throw new Error(await errorDetail(res, t('settings.apiKey.removeFailed')));
      setStatus(await res.json());
      setEditing(false);
    } catch (err: any) {
      setError(err.message || t('settings.apiKey.removeFailed'));
    } finally {
      setBusy(false);
    }
  };

  const showForm = status?.enabled && (!status.has_key || editing);

  return (
    <section className="ui-rise space-y-2.5">
      <h2 className={HEADING}>{t('settings.apiKey.heading')}</h2>
      <div className="ui-card space-y-3 p-4">
        <p className={HINT}>{t('settings.apiKey.hint')}</p>

        {loadError ? (
          <p role="alert" className="text-sm text-danger">{loadError}</p>
        ) : !status ? (
          <p className="text-sm text-[var(--ink3)]">{t('settings.apiKey.loading')}</p>
        ) : !status.enabled ? (
          <p className="rounded-xl bg-[var(--mist)] p-3 text-sm">{t('settings.apiKey.off')}</p>
        ) : (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-[var(--mist)] px-3 py-2.5">
              <span className="flex items-center gap-2 text-sm">
                <KeyRound size={14} className="text-[var(--ink3)]" />
                {status.has_key && status.last4
                  ? fill(t('settings.apiKey.set'), { last4: status.last4 })
                  : t('settings.apiKey.shared')}
                {saved && <Check size={14} className="text-ok" aria-hidden />}
              </span>
              {status.has_key && !editing && (
                <span className="flex items-center gap-1.5">
                  <button type="button" onClick={() => setEditing(true)} disabled={busy} className={`${PILL} disabled:opacity-50`}>
                    {t('settings.apiKey.replace')}
                  </button>
                  <button type="button" onClick={handleRemove} disabled={busy}
                          className={`${PILL} text-danger hover:border-[var(--danger)] hover:bg-danger-tint disabled:opacity-50`}>
                    <Trash2 size={14} />
                    {t('settings.apiKey.remove')}
                  </button>
                </span>
              )}
            </div>

            {showForm && (
              <form onSubmit={handleSave} className="space-y-3">
                <label className="block">
                  <span className="mb-1.5 block text-[13px] text-[var(--ink2)]">{t('settings.apiKey.label')}</span>
                  <input
                    type="password"
                    autoComplete="off"
                    spellCheck={false}
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    placeholder={t('settings.apiKey.placeholder')}
                    className="ui-field h-10 w-full rounded-[11px] px-3 font-mono text-sm"
                  />
                </label>
                <div className="flex items-center gap-2">
                  <button type="submit" disabled={busy || !draft.trim()}
                          className="ui-primary h-10 rounded-[11px] px-4 text-[13px] font-medium">
                    {t('settings.apiKey.save')}
                  </button>
                  {editing && (
                    <button
                      type="button"
                      onClick={() => {
                        setEditing(false);
                        setDraft('');
                      }}
                      className={PILL}
                    >
                      {t('settings.apiKey.cancel')}
                    </button>
                  )}
                </div>
              </form>
            )}
            {error && <p role="alert" className="text-sm text-danger">{error}</p>}
          </div>
        )}
      </div>
    </section>
  );
}
