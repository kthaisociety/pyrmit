'use client';

import { useState, type CSSProperties } from 'react';
import { ArrowLeft, LogOut, Trash2, Check, X } from 'lucide-react';
import { authFetch } from '@/lib/auth';
import { useLanguage } from '@/lib/i18n';
import ApiKeySettings from '@/components/ApiKeySettings';
import LanguageSwitch from '@/components/LanguageSwitch';
import UserRoleSettings, { ROLE_LABEL } from '@/components/UserRoleSettings';
import { isOwner, type CurrentUser } from '@/lib/roles';

type User = CurrentUser;

// The app's look (app/globals.css), shared with the chat: each section a ui-card on the white page under a heading in
// the display font, fields with the message box's focus ring, the brand button for a form's main action and pills
// for the others. ApiKeySettings and UserRoleSettings repeat HEADING, HINT, FIELD, PRIMARY and PILL.
const HEADING = 'font-display text-[15px] font-semibold tracking-[-0.01em]';
const HINT = 'text-[13px] text-[var(--ink2)]';
const LABEL = 'mb-1.5 block text-[13px] text-[var(--ink2)]';
const FIELD = 'ui-field h-10 rounded-[11px] px-3 text-sm';
const PRIMARY = 'ui-primary flex h-10 shrink-0 items-center gap-1.5 rounded-[11px] px-4 text-[13px] font-medium';
const PILL = 'ui-pill inline-flex h-[34px] shrink-0 items-center gap-1.5 rounded-[11px] px-3 text-[13px] font-medium';
const DANGER_PILL = 'text-danger hover:border-[var(--danger)] hover:bg-danger-tint';

// A section's place in the rise-in of the page (ui-rise: --i staggers it)
const rise = (index: number) => ({ '--i': index }) as CSSProperties;

interface SettingsProps {
  user: User;
  onBack: () => void;
  onLogout: () => void;
  logoutLoading: boolean;
  logoutError: string;
  onUserUpdated: (user: User) => void;
  onAllChatsCleared: () => void;
}

export default function Settings({ user, onBack, onLogout, logoutLoading, logoutError, onUserUpdated, onAllChatsCleared }: SettingsProps) {
  const { t } = useLanguage();
  const [name, setName] = useState(user.name);
  const [nameLoading, setNameLoading] = useState(false);
  const [nameSuccess, setNameSuccess] = useState(false);
  const [nameError, setNameError] = useState('');

  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [passwordLoading, setPasswordLoading] = useState(false);
  const [passwordSuccess, setPasswordSuccess] = useState(false);
  const [passwordError, setPasswordError] = useState('');

  const [confirmClear, setConfirmClear] = useState(false);
  const [clearLoading, setClearLoading] = useState(false);

  const handleUpdateName = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed || trimmed === user.name) return;

    setNameLoading(true);
    setNameError('');
    setNameSuccess(false);
    try {
      const res = await authFetch('/api/auth/me', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: trimmed }),
      });
      if (!res.ok) {
        const data = await res.json();
        throw new Error(data.detail || t('settings.updateNameFailed'));
      }
      const updated = await res.json();
      onUserUpdated({ ...user, name: updated.name });
      setNameSuccess(true);
      setTimeout(() => setNameSuccess(false), 3000);
    } catch (err: any) {
      setNameError(err.message);
    } finally {
      setNameLoading(false);
    }
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!currentPassword || !newPassword) return;

    setPasswordLoading(true);
    setPasswordError('');
    setPasswordSuccess(false);
    try {
      const res = await authFetch('/api/auth/password', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
      });
      if (!res.ok) {
        const data = await res.json();
        throw new Error(data.detail || t('settings.changePasswordFailed'));
      }
      setCurrentPassword('');
      setNewPassword('');
      setPasswordSuccess(true);
      setTimeout(() => setPasswordSuccess(false), 3000);
    } catch (err: any) {
      setPasswordError(err.message);
    } finally {
      setPasswordLoading(false);
    }
  };

  const handleClearAllChats = async () => {
    setClearLoading(true);
    try {
      const res = await authFetch('/api/sessions', {
        method: 'DELETE',
      });
      if (!res.ok) throw new Error('Failed to clear chats');
      setConfirmClear(false);
      onAllChatsCleared();
    } catch (err) {
      console.error('Failed to clear chats', err);
    } finally {
      setClearLoading(false);
    }
  };

  return (
    <div className="h-full w-full overflow-y-auto bg-[var(--paper)]">
      <div className="mx-auto max-w-xl px-5 pb-16 pt-4 sm:px-6">
        <button onClick={onBack} aria-label={t('settings.back')} title={t('settings.back')}
                className="ui-icon-button -ml-1.5 grid size-8 place-items-center rounded-[10px]">
          <ArrowLeft size={18} />
        </button>
        <h1 className="ui-rise mb-8 mt-3 font-display text-[30px] font-bold leading-tight tracking-[-0.02em]" style={rise(0)}>
          {t('settings.title')}
        </h1>

        <div className="space-y-8">
          <section className="ui-rise space-y-2.5" style={rise(1)}>
            <h2 className={HEADING}>{t('settings.language')}</h2>
            <div className="ui-card flex items-center justify-between gap-3 px-4 py-3.5">
              <span className="text-sm">{t('language.switch')}</span>
              <LanguageSwitch />
            </div>
          </section>

          <section className="ui-rise space-y-2.5" style={rise(2)}>
            <h2 className={HEADING}>{t('settings.account')}</h2>
            <div className="ui-card flex items-center gap-3.5 px-4 py-4">
              <span className="grid size-12 shrink-0 place-items-center rounded-full bg-brand-tint font-display text-lg font-semibold text-brand-ink">
                {user.name.charAt(0).toUpperCase()}
              </span>
              <div className="min-w-0 flex-1">
                <p className="truncate font-medium">{user.name}</p>
                <p className="truncate text-sm text-[var(--ink2)]">{user.email}</p>
                <span className="mt-1.5 inline-block rounded-full bg-[var(--mist2)] px-2.5 py-0.5 text-xs font-medium text-[var(--ink2)]">
                  {t('settings.role')}: {t(ROLE_LABEL[user.role ?? 'user'])}
                </span>
              </div>
            </div>
          </section>

          <section className="ui-rise space-y-2.5" style={rise(3)}>
            <h2 className={HEADING}>{t('settings.displayName')}</h2>
            <form onSubmit={handleUpdateName} className="ui-card space-y-2 p-4">
              <div className="flex gap-2">
                <input
                  type="text"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  className={`${FIELD} min-w-0 flex-1`}
                  minLength={2}
                  maxLength={100}
                />
                <button
                  type="submit"
                  disabled={nameLoading || name.trim() === user.name || name.trim().length < 2}
                  className={PRIMARY}
                >
                  {nameSuccess ? (
                    <>
                      <Check size={14} />
                      {t('settings.saved')}
                    </>
                  ) : nameLoading ? t('settings.saving') : t('settings.updateName')}
                </button>
              </div>
              {nameError && <p role="alert" className="text-sm text-danger">{nameError}</p>}
            </form>
          </section>

          <section className="ui-rise space-y-2.5" style={rise(4)}>
            <h2 className={HEADING}>{t('settings.changePasswordHeading')}</h2>
            <form onSubmit={handleChangePassword} className="ui-card space-y-3 p-4">
              <label className="block">
                <span className={LABEL}>{t('settings.currentPassword')}</span>
                <input
                  type="password"
                  value={currentPassword}
                  onChange={(e) => setCurrentPassword(e.target.value)}
                  className={`${FIELD} w-full`}
                  minLength={8}
                />
              </label>
              <label className="block">
                <span className={LABEL}>{t('settings.newPassword')}</span>
                <input
                  type="password"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  className={`${FIELD} w-full`}
                  minLength={8}
                />
              </label>
              {passwordError && <p role="alert" className="text-sm text-danger">{passwordError}</p>}
              <div className="flex justify-end pt-1">
                <button
                  type="submit"
                  disabled={passwordLoading || !currentPassword || !newPassword || newPassword.length < 8}
                  className={PRIMARY}
                >
                  {passwordSuccess ? (
                    <>
                      <Check size={14} />
                      {t('settings.changed')}
                    </>
                  ) : passwordLoading ? t('settings.changing') : t('settings.changePassword')}
                </button>
              </div>
            </form>
          </section>

          {/* The two sections below rise in their turn: --i is inherited by their own ui-rise */}
          <div style={rise(5)}>
            <ApiKeySettings />
          </div>

          {isOwner(user) && (
            <div style={rise(6)}>
              <UserRoleSettings currentUserId={user.id} />
            </div>
          )}

          <section className="ui-rise space-y-2.5" style={rise(7)}>
            <h2 className={`${HEADING} text-danger`}>{t('settings.dangerZone')}</h2>
            <div className="ui-card divide-y divide-[var(--line)] overflow-hidden">
              <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3.5">
                <div className="min-w-0">
                  <p className="text-sm font-medium">{t('settings.clearAllChats')}</p>
                  <p className={HINT}>{t('settings.clearAllChatsHint')}</p>
                </div>
                {confirmClear ? (
                  <div className="flex items-center gap-1.5">
                    <button
                      onClick={handleClearAllChats}
                      disabled={clearLoading}
                      className="h-[34px] rounded-[11px] bg-danger px-3 text-[13px] font-medium text-[var(--paper)] transition-opacity hover:opacity-90 disabled:opacity-50"
                    >
                      {clearLoading ? t('settings.clearing') : t('settings.confirm')}
                    </button>
                    <button
                      onClick={() => setConfirmClear(false)}
                      aria-label={t('sidebar.cancel')}
                      className="ui-icon-button grid size-8 place-items-center rounded-[9px]"
                    >
                      <X size={15} />
                    </button>
                  </div>
                ) : (
                  <button onClick={() => setConfirmClear(true)} className={`${PILL} ${DANGER_PILL}`}>
                    <Trash2 size={14} />
                    {t('settings.clearAll')}
                  </button>
                )}
              </div>

              <div className="px-4 py-3.5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-sm font-medium">{t('settings.signOutHeading')}</p>
                    <p className={HINT}>{t('settings.signOutHint')}</p>
                  </div>
                  <button onClick={onLogout} disabled={logoutLoading} className={`${PILL} disabled:opacity-50`}>
                    <LogOut size={14} />
                    {logoutLoading ? t('settings.signingOut') : t('settings.signOut')}
                  </button>
                </div>
                {logoutError && <p role="alert" className="mt-2 text-xs text-danger">{logoutError}</p>}
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
