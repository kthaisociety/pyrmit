// Component tests for components/Sidebar.tsx.
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, vi } from 'vitest';

import Sidebar from '@/components/Sidebar';
import { LANGUAGE_STORAGE_KEY, LanguageProvider } from '@/lib/i18n';

import { server } from '../../mocks/server';

function renderSidebar(overrides: Partial<Parameters<typeof Sidebar>[0]> = {}) {
  const props = {
    currentSessionId: null,
    onSelectSession: vi.fn(),
    onNewChat: vi.fn(),
    refreshTrigger: 0,
    user: { id: 'u1', name: 'anna', email: 'anna@example.com', role: 'developer' as const },
    onOpenSettings: vi.fn(),
    onOpenDatabase: vi.fn(),
    onOpenBenchmark: vi.fn(),
    onOpenPipeline: vi.fn(),
    collapsed: false,
    onToggle: vi.fn(),
    ...overrides,
  };
  const view = render(<Sidebar {...props} />, { wrapper: LanguageProvider });
  // rerender: the same sidebar with some props changed, as when the page asks for a refresh of the list
  const rerender = (changes: Partial<Parameters<typeof Sidebar>[0]>) => view.rerender(<Sidebar {...props} {...changes} />);
  return { ...props, rerender };
}

// A chat named by its id, last written in at noon (UTC) of a day
const chatOf = (id: string, day: string) => ({ id, title: id, created_at: `${day}T12:00:00Z`, updated_at: `${day}T12:00:00Z` });

// The period headings of the chat list, top to bottom
const headings = () => screen.queryAllByRole('heading', { level: 3 }).map((heading) => heading.textContent);

// A request's answer is read a moment after its handler has run, and a request that should not be sent would
// leave a moment after the key press: wait before saying that nothing changed
const settle = () => new Promise((resolve) => setTimeout(resolve, 50));

describe('Sidebar', () => {
  it('closes from its menu button', async () => {
    /** The menu button at the top hides the sidebar. */
    const { onToggle } = renderSidebar();

    await userEvent.click(screen.getByRole('button', { name: 'Close sidebar' }));

    expect(onToggle).toHaveBeenCalled();
  });

  it("opens from the rail's menu button", async () => {
    /** Folded into its rail, the sidebar's menu button is named Open sidebar and opens it again. */
    const { onToggle } = renderSidebar({ collapsed: true });

    await userEvent.click(screen.getByRole('button', { name: 'Open sidebar' }));

    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('button', { name: 'Close sidebar' })).not.toBeInTheDocument();
  });

  it("names the rail's buttons", async () => {
    /** In the rail a button shows only its icon, so its name is its tooltip. */
    const props = renderSidebar({ collapsed: true });
    await screen.findByText('Bygglov Storgatan 3');

    for (const name of ['New Chat', 'Benchmark', 'Pipeline', 'Database']) {
      expect(screen.getByTitle(name)).toBeInTheDocument();
    }
    await userEvent.click(screen.getByTitle('New Chat'));
    await userEvent.click(screen.getByTitle('Pipeline'));
    expect(props.onNewChat).toHaveBeenCalledTimes(1);
    expect(props.onOpenPipeline).toHaveBeenCalledTimes(1);
  });

  it('gives the buttons no tooltip while the sidebar is open', async () => {
    /** Open, each button shows its label, so it carries no tooltip repeating it. */
    server.use(http.get('*/api/sessions', () => HttpResponse.json([]))); // no untitled chat, itself named New Chat
    renderSidebar();
    await screen.findByText('No chat history');

    for (const name of ['New Chat', 'Benchmark', 'Pipeline', 'Database']) {
      expect(screen.getByRole('button', { name })).toBeInTheDocument();
      expect(screen.queryByTitle(name)).not.toBeInTheDocument();
    }
  });

  it('lists the sessions from the backend, with a fallback title for untitled ones', async () => {
    /** The chats of the backend are listed by title; a chat without a title reads New Chat. */
    renderSidebar();

    expect(await screen.findByText('Bygglov Storgatan 3')).toBeInTheDocument();
    expect(screen.getAllByText('New Chat')).toHaveLength(2); // the button and the untitled session
  });

  it('shows an empty state when there are no sessions', async () => {
    /** Without any chat, the list says there is no chat history. */
    server.use(http.get('*/api/sessions', () => HttpResponse.json([])));
    renderSidebar();

    expect(await screen.findByText('No chat history')).toBeInTheDocument();
  });

  it('lists the chats under the period they were last written in', async () => {
    /** Newest first: today, yesterday, the 7 and 30 days before, then the month of this year, then the year. */
    vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-12-11T12:00:00Z') });
    const chat = (id: string, day: string) => ({ id, title: id, created_at: `${day}T12:00:00Z`, updated_at: `${day}T12:00:00Z` });
    server.use(http.get('*/api/sessions', () => HttpResponse.json([
      chat('a', '2026-12-11'), chat('b', '2026-12-10'), chat('c', '2026-12-06'), chat('d', '2026-12-05'),
      chat('e', '2026-11-20'), chat('f', '2026-09-15'), chat('g', '2025-03-01'),
    ])));
    try {
      renderSidebar();
      await screen.findByText('a');

      const list = screen.getAllByRole('heading', { level: 3 }).map((heading) => heading.textContent);
      // Seven chats, six headings: c and d both fall in the 7 days before yesterday and share one
      expect(list).toEqual(['Today', 'Yesterday', 'Previous 7 days', 'Previous 30 days', 'September', '2025']);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    [1, 'Yesterday'],
    [2, 'Previous 7 days'],
    [7, 'Previous 7 days'],
    [8, 'Previous 30 days'],
    [30, 'Previous 30 days'],
    [31, 'November'],
  ])('lists a chat last written in %i days ago under %s', async (days, heading) => {
    /** Where one period ends and the next begins: day 7 is the last of the 7 days, day 30 the last of the 30. */
    vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-12-11T12:00:00Z') });
    const day = new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10);
    server.use(http.get('*/api/sessions', () => HttpResponse.json([chatOf('a', day)])));
    try {
      renderSidebar();
      await screen.findByText('a');

      expect(headings()).toEqual([heading]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('counts whole calendar days, not hours', async () => {
    /** Ten minutes past midnight, a chat written in ten minutes before midnight was yesterday. */
    vi.useFakeTimers({ toFake: ['Date'], now: new Date(2026, 11, 11, 0, 10) });
    const lateLastNight = new Date(2026, 11, 10, 23, 50).toISOString();
    server.use(http.get('*/api/sessions', () =>
      HttpResponse.json([{ id: 'a', title: 'a', created_at: lateLastNight, updated_at: lateLastNight }]),
    ));
    try {
      renderSidebar();
      await screen.findByText('a');

      expect(headings()).toEqual(['Yesterday']);
    } finally {
      vi.useRealTimers();
    }
  });

  it('lists the chats of last year under the 30 days or the year, after the turn of the year', async () => {
    /** In January a chat of late December is still in the 30 days before; one of November is under its year, not its month. */
    vi.useFakeTimers({ toFake: ['Date'], now: new Date('2027-01-10T12:00:00Z') });
    server.use(http.get('*/api/sessions', () => HttpResponse.json([chatOf('a', '2026-12-20'), chatOf('b', '2026-11-01')])));
    try {
      renderSidebar();
      await screen.findByText('a');

      expect(headings()).toEqual(['Previous 30 days', '2026']);
    } finally {
      vi.useRealTimers();
    }
  });

  it('lists a chat written in under Today after a refresh', async () => {
    /** A chat of an earlier month that got a new message moves under Today when the list is fetched again. */
    vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-12-11T12:00:00Z') });
    try {
      const view = renderSidebar();
      await screen.findByText('Bygglov Storgatan 3');
      expect(headings()).toEqual(['October']);
      server.use(http.get('*/api/sessions', () => HttpResponse.json([
        { id: 's1', title: 'Bygglov Storgatan 3', created_at: '2026-10-01T10:00:00Z', updated_at: '2026-12-11T12:00:00Z' },
        { id: 's2', title: null, created_at: '2026-10-02T10:00:00Z', updated_at: '2026-10-02T10:00:00Z' },
      ])));

      view.rerender({ refreshTrigger: 1 });

      await waitFor(() => expect(headings()).toEqual(['Today', 'October']));
      expect(screen.getByText('Bygglov Storgatan 3')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps the listed chats when the list cannot be fetched', async () => {
    /** A refresh the backend answers with an error leaves the chats already listed where they were. */
    const view = renderSidebar();
    await screen.findByText('Bygglov Storgatan 3');
    let failed = 0;
    server.use(http.get('*/api/sessions', () => {
      failed += 1;
      return HttpResponse.json({ detail: 'Internal Server Error' }, { status: 500 });
    }));

    view.rerender({ refreshTrigger: 1 });

    await waitFor(() => expect(failed).toBe(1));
    await settle();
    expect(screen.getByText('Bygglov Storgatan 3')).toBeInTheDocument();
    expect(screen.queryByText('No chat history')).not.toBeInTheDocument();
  });

  it('names the periods in Swedish when Swedish is the chosen language', async () => {
    /** The period headings follow the page language: Idag, and the month by its Swedish name. */
    window.localStorage.setItem(LANGUAGE_STORAGE_KEY, 'sv');
    vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-12-11T12:00:00Z') });
    const chat = (id: string, day: string) => ({ id, title: id, created_at: `${day}T12:00:00Z`, updated_at: `${day}T12:00:00Z` });
    server.use(http.get('*/api/sessions', () => HttpResponse.json([chat('a', '2026-12-11'), chat('f', '2026-09-15')])));
    try {
      renderSidebar();
      await screen.findByText('a');

      expect(screen.getAllByRole('heading', { level: 3 }).map((heading) => heading.textContent)).toEqual(['Idag', 'september']);
    } finally {
      vi.useRealTimers();
    }
  });

  it('selects a session when it is clicked', async () => {
    /** Clicking a chat in the list opens it. */
    const props = renderSidebar();

    await userEvent.click(await screen.findByText('Bygglov Storgatan 3'));

    expect(props.onSelectSession).toHaveBeenCalledWith('s1');
  });

  it('gives up a rename on Escape', async () => {
    /** Escape while renaming a chat brings its old title back, and nothing is sent to the backend. */
    let renames = 0;
    server.use(http.patch('*/api/sessions/:sessionId', () => {
      renames += 1;
      return HttpResponse.json({});
    }));
    renderSidebar();
    await screen.findByText('Bygglov Storgatan 3');

    await userEvent.click(screen.getAllByTitle('Rename')[0]);
    const field = screen.getByRole('textbox');
    expect(field).toHaveValue('Bygglov Storgatan 3');
    await userEvent.clear(field);
    await userEvent.type(field, 'Annat namn{Escape}');

    await settle();
    expect(screen.getByText('Bygglov Storgatan 3')).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.queryByText('Annat namn')).not.toBeInTheDocument();
    expect(renames).toBe(0);
  });

  it('deletes the current session after confirmation and starts a new chat', async () => {
    /** Delete asks first; once confirmed the chat leaves the list, and the open chat gives way to a new one. */
    let deletedId: string | undefined;
    server.use(
      http.delete('*/api/sessions/:sessionId', ({ params }) => {
        deletedId = params.sessionId as string;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const props = renderSidebar({ currentSessionId: 's1' });
    await screen.findByText('Bygglov Storgatan 3');

    await userEvent.click(screen.getAllByTitle('Delete')[0]);
    await userEvent.click(screen.getByTitle('Confirm delete'));

    await waitFor(() => expect(screen.queryByText('Bygglov Storgatan 3')).not.toBeInTheDocument());
    expect(deletedId).toBe('s1');
    expect(props.onNewChat).toHaveBeenCalled();
  });

  it('opens the Database view from the sidebar', async () => {
    /** The Database button opens the Database view. */
    const props = renderSidebar();

    await userEvent.click(screen.getByRole('button', { name: /Database/ }));

    expect(props.onOpenDatabase).toHaveBeenCalled();
    await screen.findByText('Bygglov Storgatan 3');
  });

  it('opens the Benchmark view from the sidebar', async () => {
    /** The Benchmark button opens the Benchmark view. */
    const props = renderSidebar();

    await userEvent.click(screen.getByRole('button', { name: /Benchmark/ }));

    expect(props.onOpenBenchmark).toHaveBeenCalled();
    await screen.findByText('Bygglov Storgatan 3');
  });

  it.each(['owner', 'developer'] as const)('shows the work views to a %s', (role) => {
    /** Owners and developers get the Benchmark, Pipeline and Database buttons. */
    renderSidebar({ user: { id: 'u1', name: 'anna', email: 'anna@example.com', role } });

    for (const name of [/Benchmark/, /Pipeline/, /Database/]) {
      expect(screen.getByRole('button', { name })).toBeInTheDocument();
    }
  });

  it('hides Benchmark, Pipeline and Database from a plain user', () => {
    /** Issue #112: users chat; the backend refuses them those routes too. */
    renderSidebar({ user: { id: 'u1', name: 'anna', email: 'anna@example.com', role: 'user' } });

    for (const name of [/Benchmark/, /Pipeline/, /Database/]) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
    }
    expect(screen.getByRole('button', { name: /anna/ })).toBeInTheDocument();
  });

  it('shows its texts in Swedish when Swedish is the chosen language', async () => {
    /** With Swedish chosen (in settings, remembered per browser), the sidebar's texts are Swedish. */
    window.localStorage.setItem(LANGUAGE_STORAGE_KEY, 'sv');
    server.use(http.get('*/api/sessions', () => HttpResponse.json([])));
    renderSidebar();

    expect(await screen.findByRole('button', { name: 'Ny chatt' })).toBeInTheDocument();
  });

  it('shows the user name on a button', async () => {
    /** The bottom of the sidebar has one button named by the user's name. */
    renderSidebar();
    await screen.findByText('Bygglov Storgatan 3');

    expect(screen.getByRole('button', { name: /anna/ })).toBeInTheDocument();
  });

  it('shows the user initial inside the profile button', async () => {
    /** The initial sits on the same button as the name. */
    renderSidebar();
    await screen.findByText('Bygglov Storgatan 3');

    expect(within(screen.getByRole('button', { name: /anna/ })).getByText('A')).toBeInTheDocument();
  });

  it('says on hover that the profile button opens settings', async () => {
    /** The profile button's tooltip reads Settings. */
    renderSidebar();
    await screen.findByText('Bygglov Storgatan 3');

    expect(screen.getByRole('button', { name: /anna/ })).toHaveAttribute('title', 'Settings');
  });

  it('opens settings when the profile button is clicked', async () => {
    /** Clicking the profile button opens the settings view. */
    const props = renderSidebar();
    await screen.findByText('Bygglov Storgatan 3');

    await userEvent.click(screen.getByRole('button', { name: /anna/ }));

    expect(props.onOpenSettings).toHaveBeenCalled();
  });

  it('has no separate settings button', async () => {
    /** The old Settings button is gone from the sidebar. */
    renderSidebar();
    await screen.findByText('Bygglov Storgatan 3');

    expect(screen.queryByRole('button', { name: /Settings/ })).not.toBeInTheDocument();
  });

  it('has no language switch', async () => {
    /** The language is chosen in settings, not in the sidebar. */
    renderSidebar();
    await screen.findByText('Bygglov Storgatan 3');

    expect(screen.queryByRole('button', { name: 'Svenska' })).not.toBeInTheDocument();
  });

  it('does not show the email', async () => {
    /** The sidebar shows the name only, not the email. */
    renderSidebar();
    await screen.findByText('Bygglov Storgatan 3');

    expect(screen.queryByText('anna@example.com')).not.toBeInTheDocument();
  });

  it('keeps the staff views above the profile button', async () => {
    /** Staff see Database placed before the profile button. */
    renderSidebar();
    await screen.findByText('Bygglov Storgatan 3');

    const database = screen.getByRole('button', { name: /Database/ });
    const profile = screen.getByRole('button', { name: /anna/ });
    expect(database.compareDocumentPosition(profile) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('shows a fallback initial for a user without a name', async () => {
    /** A user with an empty name gets "U" on the profile button. */
    renderSidebar({ user: { id: 'u1', name: '', email: 'anna@example.com', role: 'developer' } });
    await screen.findByText('Bygglov Storgatan 3');

    expect(within(screen.getByTitle('Settings')).getByText('U')).toBeInTheDocument();
  });
});
