'use client';

import { useEffect, useState } from 'react';
import { Lock } from 'lucide-react';
import { authFetch } from '@/lib/auth';
import { useLanguage } from '@/lib/i18n';
import { ROLES, type Role } from '@/lib/roles';
import type { MessageKey } from '@/lib/messages';

// Settings section for owners (issue #112): every user and their role, changeable. The backend refuses to remove the
// last owner or an owner set by OWNER_EMAILS (409, its message shown here); those rows are locked in the list too.
export interface UserRow {
  id: string;
  name: string;
  email: string;
  role: Role;
  from_owner_emails: boolean;
}

const ROLE_LABEL: Record<Role, MessageKey> = {
  owner: 'settings.roles.owner',
  developer: 'settings.roles.developer',
  user: 'settings.roles.user',
};

async function errorDetail(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    return typeof data.detail === 'string' ? data.detail : fallback;
  } catch {
    return fallback;
  }
}

export default function UserRoleSettings({ currentUserId }: { currentUserId: string }) {
  const { t } = useLanguage();
  const [rows, setRows] = useState<UserRow[] | null>(null);
  const [loadError, setLoadError] = useState('');
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    authFetch('/api/users')
      .then(async (res) => {
        if (!res.ok) throw new Error();
        const data: UserRow[] = await res.json();
        if (!cancelled) setRows(data);
      })
      .catch(() => {
        if (!cancelled) setLoadError(t('settings.roles.loadFailed'));
      });
    return () => {
      cancelled = true;
    };
  }, [t]);

  const owners = rows?.filter((row) => row.role === 'owner').length ?? 0;

  const changeRole = async (row: UserRow, role: Role) => {
    if (role === row.role) return;
    setBusyId(row.id);
    setError('');
    try {
      const res = await authFetch(`/api/users/${encodeURIComponent(row.id)}/role`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ role }),
      });
      if (!res.ok) throw new Error(await errorDetail(res, t('settings.roles.saveFailed')));
      const updated: UserRow = await res.json();
      setRows((prev) => prev?.map((r) => (r.id === updated.id ? updated : r)) ?? null);
    } catch (err: any) {
      setError(err.message || t('settings.roles.saveFailed'));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <section className="ui-rise space-y-2.5">
      <h2 className="font-display text-[15px] font-semibold tracking-[-0.01em]">{t('settings.roles.heading')}</h2>
      <p className="text-[13px] text-[var(--ink2)]">{t('settings.roles.hint')}</p>
      <div className="ui-card overflow-hidden">
        {loadError ? (
          <p role="alert" className="px-4 py-3.5 text-sm text-danger">{loadError}</p>
        ) : !rows ? (
          <p className="px-4 py-3.5 text-sm text-[var(--ink3)]">{t('settings.roles.loading')}</p>
        ) : (
          <ul className="divide-y divide-[var(--line)]">
            {rows.map((row) => {
              const locked = row.role === 'owner' && (row.from_owner_emails || owners <= 1);
              return (
                <li key={row.id} className="flex items-center justify-between gap-3 px-4 py-3">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium">
                      {row.name || row.email}
                      {row.id === currentUserId && (
                        <span className="ml-1.5 text-xs font-normal text-[var(--ink3)]">({t('settings.roles.you')})</span>
                      )}
                    </p>
                    <p className="truncate text-xs text-[var(--ink3)]">{row.email}</p>
                  </div>
                  <span className="flex shrink-0 items-center gap-1.5">
                    {locked && (
                      <span
                        className="text-[var(--ink3)]"
                        title={row.from_owner_emails ? t('settings.roles.fromEnv') : t('settings.roles.lastOwner')}
                      >
                        <Lock size={12} aria-hidden />
                        <span className="sr-only">
                          {row.from_owner_emails ? t('settings.roles.fromEnv') : t('settings.roles.lastOwner')}
                        </span>
                      </span>
                    )}
                    <select
                      aria-label={`${t('settings.roles.roleOf')} ${row.email}`}
                      value={row.role}
                      disabled={busyId !== null || locked}
                      onChange={(e) => changeRole(row, e.target.value as Role)}
                      className="ui-field h-8 rounded-[9px] px-2 text-xs disabled:opacity-60"
                    >
                      {ROLES.map((role) => (
                        <option key={role} value={role}>{t(ROLE_LABEL[role])}</option>
                      ))}
                    </select>
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </div>
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
    </section>
  );
}

export { ROLE_LABEL };
