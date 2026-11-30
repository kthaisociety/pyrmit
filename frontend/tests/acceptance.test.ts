// Acceptance tests of issue #124: the search mode test in the Pipeline view. Temporary, on this issue's branch only:
// unit-test-ticket folds them into the module test files (PCR-0007).
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import Home from '@/app/(protected)/page';
import PipelineBrowser from '@/components/PipelineBrowser';
import SearchTest, { type SearchTestResult, type SearchTestRun } from '@/components/SearchTest';
import { storeAccessToken } from '@/lib/auth';
import { LanguageProvider } from '@/lib/i18n';
import type { Role } from '@/lib/roles';

import { server } from './mocks/server';

// One router object for every render: the main page reads the signed-in user again whenever it changes
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }));
vi.mock('next/navigation', () => ({ useRouter: () => router }));

const URL = '*/api/pipeline/search-test';

const RUNNING: SearchTestRun = {
  status: 'running', chunks: 40, sampled: 40, chunks_done: 3, questions_done: 11, message: null, result: null,
};

const score = (top1: number, top5: number, top10: number, heading: number | null = null) => ({
  questions: 4, top1, top5, top10, heading,
});

const plain = { semantic: score(1, 1, 1), keyword: score(1, 1, 1), hybrid: score(1, 1, 1) };

const hit = (chunk_id: string, source: string, text = 'Annan text.') => ({ chunk_id, source, text });

const RESULT: SearchTestResult = {
  rows: [
    { kind: 'natural', spelling: null, questions: 4, modes: { semantic: score(0.25, 0.5, 0.75), keyword: score(0.5, 0.5, 1), hybrid: null } },
    { kind: 'statute', spelling: null, questions: 4, modes: { semantic: score(1, 1, 1, 3), keyword: score(0, 0, 0.25, 1), hybrid: score(1, 1, 1, 4) } },
    { kind: 'statute', spelling: 'N:N', questions: 1, modes: plain },
    { kind: 'property', spelling: null, questions: 1, modes: plain },
    { kind: 'plan', spelling: null, questions: 2, modes: plain },
  ],
  misses: [
    {
      question: 'PBL 9:6',
      kind: 'statute',
      spelling: 'LAW N:N',
      chunk: hit('sampled', 'Plan- och bygglag (2010:900), 9 kap. 6 §', '6 § Bygglov krävs för nybyggnad.'),
      ranks: { semantic: 3, keyword: null },
      top: {
        semantic: [hit('a', 'Jordabalk (1970:994), 9 kap. 6 §')],
        keyword: [hit('b', 'Miljöbalk (1998:808), 9 kap. 6 §')],
      },
      question_tokens: [{ token: 'pbl', searched: true }, { token: '9:6', searched: false }],
      chunk_tokens: ['bygglov', 'nybygg'],
    },
  ],
  skipped: 2,
  without_embedding: 5,
};

function done(changes: Partial<SearchTestResult> = {}): SearchTestRun {
  return { ...RUNNING, status: 'done', chunks_done: 40, questions_done: 90, result: { ...RESULT, ...changes } };
}

function serveRun(run: SearchTestRun | null) {
  server.use(http.get(URL, () => HttpResponse.json(run)));
}

/** Answers each read with the next run, repeating the last one, and counts the reads. */
function serveRuns(...runs: SearchTestRun[]) {
  const reads = { count: 0 };
  server.use(http.get(URL, () => HttpResponse.json(runs[Math.min(reads.count++, runs.length - 1)])));
  return reads;
}

/** Records what each start sends, and answers it with a running run. */
function recordStarts() {
  const bodies: unknown[] = [];
  server.use(
    http.post(URL, async ({ request }) => {
      bodies.push(await request.json());
      return HttpResponse.json(RUNNING);
    }),
  );
  return bodies;
}

function show() {
  return render(createElement(SearchTest));
}

const startButton = () => screen.findByRole('button', { name: 'Run search test' });
const field = () => screen.findByRole('spinbutton', { name: 'Chunks to sample' });
const table = () => screen.findByRole('table', { name: 'Search test results' });

async function row(name: string) {
  return within(await table()).getByText(name, { exact: true }).closest('tr') as HTMLElement;
}

async function firstMiss() {
  serveRun(done());
  show();
  const list = await screen.findByRole('list', { name: 'Misses' });
  return within(list).getAllByRole('listitem')[0];
}

const STEP = {
  id: 'tools', step: 6, title: 'Search: the tools', what: '', measure: '',
  status: { level: 'info', label: 'ok', note: '' }, flow: { value: 1, caption: '' }, tiles: [],
  sections: [
    { title: 'Time per tool (seconds)', summary: '' },
    { title: 'Search quality (retrieval evaluation)', summary: '', search_test: true },
  ],
};

function servePage() {
  server.use(http.get('*/api/pipeline', () => HttpResponse.json({ corpus: 'data', steps: [STEP] })));
}

/** The Pipeline view as `role` sees it, with the search step opened. */
async function openSearchStep(role?: Role) {
  servePage();
  const user = userEvent.setup();
  render(createElement(PipelineBrowser, { onBack: vi.fn(), role }));
  await user.click(await screen.findByRole('heading', { name: 'Search: the tools' }));
  return user;
}

afterEach(() => {
  vi.useRealTimers();
});

describe('where the search test is', () => {
  it.each(['owner', 'developer'] as const)('is in the search quality section for the %s', async (role) => {
    serveRun(null);
    const user = await openSearchStep(role);
    await user.click(screen.getByRole('button', { name: /Search quality/ }));

    expect(await startButton()).toBeInTheDocument();
  });

  it.each(['owner', 'developer'] as const)('is reached from the main page by the %s', async (role) => {
    /** The app's own page, from the sidebar: it hands the signed-in user's role to the Pipeline view. */
    Element.prototype.scrollIntoView = vi.fn(); // the page opens on the chat, and jsdom cannot scroll
    storeAccessToken('token');
    server.use(
      http.get('*/api/auth/me', () => HttpResponse.json({ id: 'u1', name: 'Astrid', email: 'astrid@kth.se', role })),
    );
    servePage();
    serveRun(null);
    const user = userEvent.setup();
    render(createElement(Home), { wrapper: LanguageProvider });

    await user.click(await screen.findByRole('button', { name: 'Pipeline' }));
    await user.click(await screen.findByRole('heading', { name: 'Search: the tools' }));
    await user.click(screen.getByRole('button', { name: /Search quality/ }));

    expect(await startButton()).toBeInTheDocument();
  });

  it('is shown to owners and developers only', async () => {
    /** A plain user, or no known role, gets no control and nothing is asked of its routes. */
    for (const role of ['user', undefined] as const) {
      const user = await openSearchStep(role);
      await user.click(screen.getByRole('button', { name: /Search quality/ }));
      expect(screen.queryByRole('button', { name: 'Run search test' })).not.toBeInTheDocument();
      cleanup();
    }
    serveRun(null);
    const user = await openSearchStep('developer');
    await user.click(screen.getByRole('button', { name: /Search quality/ }));
    expect(await startButton()).toBeInTheDocument();
  });

  it('is in no other section', async () => {
    serveRun(null);
    const user = await openSearchStep('developer');
    await user.click(screen.getByRole('button', { name: /Time per tool/ }));
    expect(screen.queryByRole('button', { name: 'Run search test' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Search quality/ }));
    expect(await screen.findAllByRole('button', { name: 'Run search test' })).toHaveLength(1);
  });
});

describe('starting a search test', () => {
  it('samples 40 chunks unless told otherwise', async () => {
    serveRun(null);
    const bodies = recordStarts();
    const user = userEvent.setup();
    show();

    expect(await field()).toHaveValue(40);
    await user.click(await startButton());
    await waitFor(() => expect(bodies).toEqual([{ chunks: 40 }]));
  });

  it('samples the number typed', async () => {
    serveRun(null);
    const bodies = recordStarts();
    const user = userEvent.setup();
    show();

    await user.clear(await field());
    await user.type(await field(), '12');
    await user.click(await startButton());
    await waitFor(() => expect(bodies).toEqual([{ chunks: 12 }]));
  });

  it.each(['0', '201', '2.5', ''])('cannot be started with "%s" chunks', async (value) => {
    serveRun(null);
    const user = userEvent.setup();
    show();

    await user.clear(await field());
    if (value) await user.type(await field(), value);
    expect(await startButton()).toBeDisabled();
  });

  it.each(['1', '200'])('can be started with %s chunks', async (value) => {
    serveRun(null);
    const user = userEvent.setup();
    show();

    await user.clear(await field());
    await user.type(await field(), value);
    expect(await startButton()).toBeEnabled();
  });

  it('shows the progress of the run it started', async () => {
    serveRun(null);
    recordStarts();
    const user = userEvent.setup();
    show();

    await user.click(await startButton());
    expect(await screen.findByText(/3 of 40 chunks, 11 questions searched/)).toBeInTheDocument();
  });

  it('says why a start was refused', async () => {
    serveRun(null);
    server.use(http.post(URL, () => HttpResponse.json({ detail: 'A search test is already running' }, { status: 409 })));
    const user = userEvent.setup();
    show();

    await user.click(await startButton());
    expect(await screen.findByRole('alert')).toHaveTextContent('A search test is already running');
  });
});

describe('a running search test', () => {
  it('shows how far it is and takes no second start', async () => {
    serveRun(RUNNING);
    show();

    expect(await screen.findByText(/3 of 40 chunks, 11 questions searched/)).toBeInTheDocument();
    expect(await startButton()).toBeDisabled();
  });

  it('says it is drawing the chunks before there are any', async () => {
    serveRun({ ...RUNNING, sampled: 0, chunks_done: 0, questions_done: 0 });
    show();

    expect(await screen.findByText(/Drawing chunks/)).toBeInTheDocument();
  });

  it('is read again until it ends, then shows its result', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const reads = serveRuns(RUNNING, { ...RUNNING, chunks_done: 20, questions_done: 60 }, done());
    show();

    expect(await screen.findByText(/3 of 40 chunks/)).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(2100));
    expect(await screen.findByText(/20 of 40 chunks, 60 questions searched/)).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(2100));
    expect(await table()).toBeInTheDocument();
    const readsWhenDone = reads.count;
    await act(() => vi.advanceTimersByTimeAsync(6000));
    expect(reads.count).toBe(readsWhenDone);
  });

  it('is left running when the page is closed, which only stops the reading', async () => {
    /** Nothing is sent to cancel it: a request without a handler would fail this test. */
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const reads = serveRuns(RUNNING);
    const page = show();
    expect(await screen.findByText(/3 of 40 chunks/)).toBeInTheDocument();

    page.unmount();
    const readsWhenClosed = reads.count;
    await act(() => vi.advanceTimersByTimeAsync(6000));
    expect(reads.count).toBe(readsWhenClosed);
  });

  it('says why the run cannot be read', async () => {
    server.use(http.get(URL, () => HttpResponse.json({ detail: 'The server failed' }, { status: 500 })));
    show();

    expect(await screen.findByRole('alert')).toHaveTextContent('The server failed');
  });

  it('that failed shows why, and no result', async () => {
    serveRun({ ...RUNNING, status: 'failed', message: 'The corpus is empty' });
    show();

    expect(await screen.findByRole('alert')).toHaveTextContent('The corpus is empty');
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(await startButton()).toBeEnabled();
  });
});

describe('the result of a search test', () => {
  it('is shown again when the page is opened after the run', async () => {
    serveRun(done());
    show();

    expect(await table()).toBeInTheDocument();
  });

  it('gives each row the share found in the top 1, 5 and 10 of each mode', async () => {
    serveRun(done());
    show();

    const headers = within(await table()).getAllByRole('columnheader').map((header) => header.textContent);
    expect(headers.slice(1)).toEqual(['Questions', 'Semantic', 'Keyword', 'Hybrid']);
    expect(within(await table()).getAllByRole('row')).toHaveLength(6);
    expect(await row('Natural question')).toHaveTextContent(/25% \/ 50% \/ 75%.*50% \/ 50% \/ 100%.*–/);
  });

  it('names its rows by question kind and by spelling', async () => {
    serveRun(done());
    show();

    for (const name of ['Natural question', 'Law section', 'N:N', 'Property label', 'Plan identifier']) {
      expect(await row(name)).toBeInTheDocument();
    }
  });

  it('counts the finds of the heading chunk on law section rows only', async () => {
    serveRun(done());
    show();

    expect(await row('Law section')).toHaveTextContent(/heading 3.*heading 1.*heading 4/);
    expect(await row('Natural question')).not.toHaveTextContent('heading');
  });

  it('counts the skipped chunks', async () => {
    serveRun(done());
    show();

    expect(await screen.findByText(/Skipped chunks: 2/)).toBeInTheDocument();
  });

  it('says that semantic and hybrid search could not run', async () => {
    serveRun(done());
    show();

    expect(await screen.findByText(/Semantic and hybrid could not run on 5 questions/)).toBeInTheDocument();
  });

  it('says nothing of skips or missing embeddings when there were none', async () => {
    serveRun(done({ skipped: 0, without_embedding: 0 }));
    show();

    expect(await table()).toBeInTheDocument();
    expect(screen.queryByText(/Skipped chunks/)).not.toBeInTheDocument();
    expect(screen.queryByText(/could not run on/)).not.toBeInTheDocument();
  });

  it('shows each miss with its question and the sampled chunk', async () => {
    const miss = await firstMiss();

    expect(miss).toHaveTextContent('PBL 9:6');
    expect(miss).toHaveTextContent('Plan- och bygglag (2010:900), 9 kap. 6 §');
    expect(miss).toHaveTextContent('6 § Bygglov krävs för nybyggnad.');
  });

  it('shows the rank of a miss in each mode', async () => {
    const miss = await firstMiss();

    expect(within(miss).getByRole('group', { name: 'Semantic' })).toHaveTextContent('rank 3');
    expect(within(miss).getByRole('group', { name: 'Keyword' })).toHaveTextContent('not in the top 10');
    expect(within(miss).getByRole('group', { name: 'Hybrid' })).toHaveTextContent('could not run');
  });

  it('shows the top results of each mode beside the miss', async () => {
    const miss = await firstMiss();

    expect(within(miss).getByRole('group', { name: 'Semantic' })).toHaveTextContent('Jordabalk (1970:994), 9 kap. 6 §');
    expect(within(miss).getByRole('group', { name: 'Keyword' })).toHaveTextContent('Miljöbalk (1998:808), 9 kap. 6 §');
  });

  it("shows the question's tokens, the discarded ones marked, and the chunk's tokens", async () => {
    const miss = await firstMiss();
    const tokens = (name: string) =>
      within(within(miss).getByRole('list', { name })).getAllByRole('listitem').map((item) => item.textContent?.trim());

    expect(tokens('Question tokens')).toEqual(['pbl', '9:6 (discarded)']);
    expect(tokens('Chunk tokens')).toEqual(['bygglov', 'nybygg']);
  });

  it('says when there are no misses', async () => {
    serveRun(done({ misses: [] }));
    show();

    expect(await screen.findByText('No misses.')).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Misses' })).not.toBeInTheDocument();
  });
});
