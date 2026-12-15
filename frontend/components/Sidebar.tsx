'use client';

import { Fragment, useState, useEffect, useRef } from 'react';
import Image from 'next/image';
import { SquarePen, Trash2, Check, X, Pencil, Database, FlaskConical, Gauge } from 'lucide-react';
import SidebarToggle from '@/components/SidebarToggle';
import { authFetch } from '@/lib/auth';
import { type Language, type Translate, useLanguage } from '@/lib/i18n';
import { isStaff, type CurrentUser } from '@/lib/roles';

interface ChatSession {
  id: string;
  title: string | null;
  created_at: string;
  updated_at: string;
}

type User = CurrentUser; // with its role (issue #112)

interface SidebarProps {
  currentSessionId: string | null;
  onSelectSession: (id: string) => void;
  onNewChat: () => void;
  refreshTrigger: number;
  user: User | null;
  onOpenSettings: () => void;
  onOpenDatabase: () => void;
  onOpenBenchmark: () => void;
  onOpenPipeline: () => void;
  collapsed: boolean; // the rail: icons only, the history hidden
  onToggle: () => void; // the menu button: folds the sidebar into its rail, or opens it again
}

// The classes of one row of the sidebar. In the rail it is a square around its icon, so the icon stays where it was.
// size: its height, the gap after its icon and its padding (the profile row is taller, around a larger mark)
const rowClass = (collapsed: boolean, size = 'h-9 gap-[11px] px-[11px]') =>
  `flex shrink-0 items-center rounded-[10px] text-left text-sm text-zinc-800 hover:bg-zinc-900/5 dark:text-zinc-200 dark:hover:bg-white/10 ${size} ${collapsed ? 'w-10' : 'w-full'}`;

const DAY_MS = 86_400_000;

// The heading a chat is listed under, by when it was last written in: today, yesterday, the 7 and the 30 days
// before, then the month (this year) or the year. Counted in whole calendar days of the reader's own time zone
function periodOf(updatedAt: string, now: Date, language: Language, t: Translate): string {
  const date = new Date(updatedAt);
  const dayStart = (day: Date) => new Date(day.getFullYear(), day.getMonth(), day.getDate()).getTime();
  const days = Math.round((dayStart(now) - dayStart(date)) / DAY_MS); // rounded: a day is 23 or 25 h at a clock change
  if (days <= 0) return t('sidebar.today');
  if (days === 1) return t('sidebar.yesterday');
  if (days <= 7) return t('sidebar.last7Days');
  if (days <= 30) return t('sidebar.last30Days');
  if (date.getFullYear() === now.getFullYear()) return date.toLocaleDateString(language, { month: 'long' });
  return String(date.getFullYear());
}

export default function Sidebar({ currentSessionId, onSelectSession, onNewChat, refreshTrigger, user, onOpenSettings, onOpenDatabase, onOpenBenchmark, onOpenPipeline, collapsed, onToggle }: SidebarProps) {
  const { t, language } = useLanguage();
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [confirmingDeleteId, setConfirmingDeleteId] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState('');
  const editInputRef = useRef<HTMLInputElement>(null);
  // The chats listed so far: one that appears later (a chat just started) glides in. null before the first list
  const knownRef = useRef<Set<string> | null>(null);
  const [arrived, setArrived] = useState<string[]>([]);

  useEffect(() => {
    authFetch('/api/sessions')
      .then((res) => res.json())
      .then((data: ChatSession[]) => {
        if (!Array.isArray(data)) return; // an error body: the list stays as it was
        const known = knownRef.current;
        if (known) setArrived(data.filter((session) => !known.has(session.id)).map((session) => session.id));
        knownRef.current = new Set(data.map((session) => session.id));
        setSessions(data);
      })
      .catch((err) => console.error('Failed to fetch sessions', err));
  }, [refreshTrigger]);

  useEffect(() => {
    if (editingId && editInputRef.current) {
      editInputRef.current.focus();
      editInputRef.current.select();
    }
  }, [editingId]);

  const handleDelete = async (sessionId: string) => {
    try {
      const res = await authFetch(`/api/sessions/${sessionId}`, {
        method: 'DELETE',
      });
      if (!res.ok) throw new Error('Failed to delete session');
      setSessions((prev) => prev.filter((s) => s.id !== sessionId));
      setConfirmingDeleteId(null);
      if (currentSessionId === sessionId) {
        onNewChat();
      }
    } catch (err) {
      console.error('Failed to delete session', err);
    }
  };

  const handleRename = async (sessionId: string) => {
    const trimmed = editTitle.trim();
    if (!trimmed) {
      setEditingId(null);
      return;
    }
    try {
      const res = await authFetch(`/api/sessions/${sessionId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: trimmed }),
      });
      if (!res.ok) throw new Error('Failed to rename session');
      setSessions((prev) =>
        prev.map((s) => (s.id === sessionId ? { ...s, title: trimmed } : s))
      );
    } catch (err) {
      console.error('Failed to rename session', err);
    }
    setEditingId(null);
  };

  const startEditing = (session: ChatSession) => {
    setEditingId(session.id);
    setEditTitle(session.title || '');
    setConfirmingDeleteId(null);
  };

  const railTitle = (label: string) => (collapsed ? { title: label } : {});

  const now = new Date();
  const periods = sessions.map((session) => periodOf(session.updated_at, now, language, t));

  return (
    <aside
      data-rail={collapsed}
      className={`ui-side relative flex shrink-0 flex-col overflow-clip border-r border-zinc-200/70 bg-[var(--mist)] dark:border-zinc-800 dark:bg-black ${collapsed ? 'w-16' : 'w-[264px]'}`}
    >
      {/* Laid out at the open width: folding to the rail only cuts it off, so nothing moves */}
      <div className="flex min-h-0 w-[264px] flex-1 flex-col p-3">
        <div className="flex h-11 shrink-0 items-center gap-2.5 pl-1">
          <span className="ui-logo size-8 shrink-0">
            <Image src="/pyrmit-frog.png" alt="" width={32} height={32} />
          </span>
          <span className="ui-label font-display text-[19px] font-bold tracking-tight">Pyrmit</span>
        </div>
        {/* At the right edge of the open sidebar (264 px wide); in the rail it moves over the frog (globals.css) */}
        <SidebarToggle open={!collapsed} onClick={onToggle} className="ui-toggle absolute left-[216px] top-4" />
        <button onClick={onNewChat} {...railTitle(t('sidebar.newChat'))} className={`ui-newchat mt-3.5 font-medium ${rowClass(collapsed)}`}>
          <SquarePen size={18} className="shrink-0" />
          <span className="ui-label">{t('sidebar.newChat')}</span>
        </button>

        <div className={`mt-1 min-h-0 flex-1 overflow-y-auto transition-opacity duration-200 ${collapsed ? 'invisible opacity-0' : ''}`}>
          <div className="space-y-px">
            {sessions.map((session, index) => (
              <Fragment key={session.id}>
              {/* The list comes newest first, so a heading goes wherever the period changes */}
              {periods[index] !== periods[index - 1] && (
                <h3 className="px-[11px] pb-1.5 pt-5 text-xs font-medium text-zinc-500 first-letter:uppercase dark:text-zinc-400">{periods[index]}</h3>
              )}
              {/* A chat that arrived glides in and its title is typed out; forgotten once typed (the ui-typed
                  animation of globals.css has ended), so a row drawn again (renamed, a delete called off) never
                  replays it */}
              <div className={`group relative ${arrived.includes(session.id) ? 'ui-hist-new' : ''}`}
                   onAnimationEnd={(event) => { if (event.animationName === 'ui-typed') setArrived([]); }}>
                {confirmingDeleteId === session.id ? (
                  // Inline delete confirmation
                  <div className="flex items-center gap-1 rounded-[10px] border border-red-200 bg-red-50 px-2 py-1.5 text-sm dark:border-red-800 dark:bg-red-950">
                    <span className="flex-1 text-red-700 dark:text-red-300 truncate text-xs">{t('sidebar.confirmDeleteQuestion')}</span>
                    <button
                      onClick={() => handleDelete(session.id)}
                      className="p-1 rounded hover:bg-red-200 dark:hover:bg-red-800 text-red-600 dark:text-red-400"
                      title={t('sidebar.confirmDelete')}
                    >
                      <Check size={14} />
                    </button>
                    <button
                      onClick={() => setConfirmingDeleteId(null)}
                      className="p-1 rounded hover:bg-zinc-200 dark:hover:bg-zinc-700 text-zinc-500"
                      title={t('sidebar.cancel')}
                    >
                      <X size={14} />
                    </button>
                  </div>
                ) : editingId === session.id ? (
                  // Inline rename input
                  <div className="flex items-center gap-1 px-1 py-0.5">
                    <input
                      ref={editInputRef}
                      type="text"
                      value={editTitle}
                      onChange={(e) => setEditTitle(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') handleRename(session.id);
                        if (e.key === 'Escape') {
                          e.preventDefault(); // taken: it does not also close the source panel beside the chat
                          setEditingId(null);
                        }
                      }}
                      onBlur={() => handleRename(session.id)}
                      className="min-w-0 flex-1 rounded-lg border border-brand/50 bg-white px-2 py-1 text-sm focus:outline-none focus:ring-2 focus:ring-brand/20 dark:bg-zinc-800"
                    />
                  </div>
                ) : (
                  // Normal session row
                  <button
                    onClick={() => onSelectSession(session.id)}
                    onDoubleClick={() => startEditing(session)}
                    className={`flex h-[34px] w-full items-center gap-2 rounded-[10px] px-[11px] text-left text-sm ${
                      currentSessionId === session.id
                        ? 'bg-zinc-900/[.075] font-medium dark:bg-white/10'
                        : 'hover:bg-zinc-900/5 dark:hover:bg-white/10'
                    }`}
                  >
                    <span className="ui-title truncate flex-1">{session.title || t('sidebar.newChat')}</span>
                    <div className="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 flex-shrink-0">
                      <span
                        role="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          startEditing(session);
                        }}
                        className="p-1 rounded-md hover:bg-zinc-900/10 dark:hover:bg-zinc-700 text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-300"
                        title={t('sidebar.rename')}
                      >
                        <Pencil size={13} />
                      </span>
                      <span
                        role="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          setConfirmingDeleteId(session.id);
                          setEditingId(null);
                        }}
                        className="p-1 rounded-md hover:bg-red-100 dark:hover:bg-red-900 text-zinc-400 hover:text-red-500 dark:hover:text-red-400"
                        title={t('sidebar.delete')}
                      >
                        <Trash2 size={13} />
                      </span>
                    </div>
                  </button>
                )}
              </div>
              </Fragment>
            ))}
            {sessions.length === 0 && (
              <div className="px-2 py-4 text-xs text-zinc-400 text-center">
                {t('sidebar.noHistory')}
              </div>
            )}
          </div>
        </div>

        <div className="shrink-0 space-y-px pt-2">
          {isStaff(user) && (<>
          <button onClick={onOpenBenchmark} {...railTitle('Benchmark')} className={rowClass(collapsed)}>
            <FlaskConical size={18} className="shrink-0" />
            <span className="ui-label">Benchmark</span>
          </button>
          <button onClick={onOpenPipeline} {...railTitle('Pipeline')} className={rowClass(collapsed)}>
            <Gauge size={18} className="shrink-0" />
            <span className="ui-label">Pipeline</span>
          </button>
          <button onClick={onOpenDatabase} {...railTitle('Database')} className={rowClass(collapsed)}>
            <Database size={18} className="shrink-0" />
            <span className="ui-label">Database</span>
          </button>
          </>)}
          <div className="!mt-2 border-t border-zinc-200 pt-2 dark:border-zinc-800">
            <button
              type="button"
              onClick={onOpenSettings}
              title={t('sidebar.settings')}
              className={rowClass(collapsed, 'h-11 gap-2.5 px-1.5')}
            >
              <span className="grid size-7 shrink-0 place-items-center rounded-full bg-brand-tint text-xs font-semibold text-brand-ink">
                {user?.name?.charAt(0).toUpperCase() || 'U'}
              </span>
              <span className="ui-label min-w-0 flex-1 truncate font-medium">{user?.name}</span>
            </button>
          </div>
        </div>
      </div>
    </aside>
  );
}
