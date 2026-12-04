// Component tests for components/SearchTest.tsx: the search mode test of the Pipeline view.
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';

import SearchTest, { type SearchTestResult, type SearchTestRun } from '@/components/SearchTest';

import { server } from '../../mocks/server';

const ROUTE = '*/api/pipeline/search-test';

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
  server.use(http.get(ROUTE, () => HttpResponse.json(run)));
}

const failure = (detail: string, status = 500) => HttpResponse.json({ detail }, { status });

/** Answers each read with the next answer, repeating the last one, and counts the reads. */
function serveReads(...answers: (SearchTestRun | null | (() => Response | Promise<Response>))[]) {
  const reads = { count: 0 };
  server.use(
    http.get(ROUTE, () => {
      const answer = answers[Math.min(reads.count++, answers.length - 1)];
      return typeof answer === 'function' ? answer() : HttpResponse.json(answer);
    }),
  );
  return reads;
}

/** An answer the test sends when it chooses to. */
function held() {
  let release!: (response: Response) => void;
  const response = new Promise<Response>((resolve) => {
    release = resolve;
  });
  return { answer: () => response, release };
}

/** Records what each start sends, and answers it with a running run. */
function recordStarts() {
  const bodies: unknown[] = [];
  server.use(
    http.post(ROUTE, async ({ request }) => {
      bodies.push(await request.json());
      return HttpResponse.json(RUNNING);
    }),
  );
  return bodies;
}

const startButton = () => screen.findByRole('button', { name: 'Run search test' });
const field = () => screen.findByRole('spinbutton', { name: 'Chunks to sample' });
const table = () => screen.findByRole('table', { name: 'Search test results' });
const progress = () => screen.findByText(/3 of 40 chunks, 11 questions searched/);
const pause = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 50)));

async function row(name: string) {
  return within(await table()).getByText(name, { exact: true }).closest('tr') as HTMLElement;
}

async function firstMiss() {
  serveRun(done());
  render(<SearchTest />);
  const list = await screen.findByRole('list', { name: 'Misses' });
  return within(list).getAllByRole('listitem')[0];
}

/** The page with no run yet, and the user at it. */
function openIdle() {
  serveRun(null);
  const user = userEvent.setup();
  render(<SearchTest />);
  return user;
}

afterEach(() => {
  vi.useRealTimers();
});

describe('starting a search test', () => {
  it('offers to sample 40 chunks', async () => {
    openIdle();

    expect(await field()).toHaveValue(40);
  });

  it('samples 40 chunks unless told otherwise', async () => {
    const user = openIdle();
    const bodies = recordStarts();

    await user.click(await startButton());
    await waitFor(() => expect(bodies).toEqual([{ chunks: 40 }]));
  });

  it('samples the number typed', async () => {
    const user = openIdle();
    const bodies = recordStarts();

    await user.clear(await field());
    await user.type(await field(), '12');
    await user.click(await startButton());
    await waitFor(() => expect(bodies).toEqual([{ chunks: 12 }]));
  });

  it.each(['0', '201', '2.5', '-1', ''])('cannot be started with "%s" chunks', async (value) => {
    const user = openIdle();

    await user.clear(await field());
    if (value) await user.type(await field(), value);
    expect(await startButton()).toBeDisabled();
  });

  it.each(['1', '200'])('can be started with %s chunks', async (value) => {
    const user = openIdle();

    await user.clear(await field());
    await user.type(await field(), value);
    expect(await startButton()).toBeEnabled();
  });

  it('takes no second start while the first is being sent', async () => {
    const start = held();
    server.use(http.post(ROUTE, start.answer));
    const user = openIdle();

    await user.click(await startButton());
    expect(await startButton()).toBeDisabled();
    start.release(HttpResponse.json(RUNNING));
    await progress();
  });

  it('shows the progress of the run it started', async () => {
    const user = openIdle();
    recordStarts();

    await user.click(await startButton());
    expect(await progress()).toBeInTheDocument();
  });

  it('says why a start was refused', async () => {
    server.use(http.post(ROUTE, () => failure('A search test is already running', 409)));
    const user = openIdle();

    await user.click(await startButton());
    expect(await screen.findByRole('alert')).toHaveTextContent('A search test is already running');
  });

  it('names the status of a refusal that gives no reason', async () => {
    server.use(http.post(ROUTE, () => new HttpResponse('Bad gateway', { status: 502 })));
    const user = openIdle();

    await user.click(await startButton());
    expect(await screen.findByRole('alert')).toHaveTextContent('HTTP 502');
  });

  it('shows the run already going after a refused start', async () => {
    serveReads(null, RUNNING);
    server.use(http.post(ROUTE, () => failure('A search test is already running', 409)));
    const user = userEvent.setup();
    render(<SearchTest />);

    await user.click(await startButton());
    expect(await progress()).toBeInTheDocument();
  });

  it('drops the refusal at the next start', async () => {
    server.use(http.post(ROUTE, () => failure('A search test is already running', 409)));
    const user = openIdle();
    await user.click(await startButton());
    await screen.findByRole('alert');

    recordStarts();
    await user.click(await startButton());
    await progress();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('is not undone by an older read that answers afterwards', async () => {
    const first = held();
    serveReads(first.answer, RUNNING);
    recordStarts();
    const user = userEvent.setup();
    render(<SearchTest />);
    await user.click(await startButton());
    await progress();

    first.release(HttpResponse.json(null));
    await settle();
    expect(screen.getByText(/3 of 40 chunks/)).toBeInTheDocument();
  });

  it('ignores the failure of an older read that answers afterwards', async () => {
    const first = held();
    serveReads(first.answer, RUNNING);
    recordStarts();
    const user = userEvent.setup();
    render(<SearchTest />);
    await user.click(await startButton());
    await progress();

    first.release(failure('The server failed'));
    await settle();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

describe('a running search test', () => {
  it('shows how far it is', async () => {
    serveRun(RUNNING);
    render(<SearchTest />);

    expect(await progress()).toBeInTheDocument();
  });

  it('takes no second start', async () => {
    serveRun(RUNNING);
    render(<SearchTest />);

    await progress();
    expect(await startButton()).toBeDisabled();
  });

  it('says it is drawing the chunks before there are any', async () => {
    serveRun({ ...RUNNING, sampled: 0, chunks_done: 0, questions_done: 0 });
    render(<SearchTest />);

    expect(await screen.findByText(/Drawing chunks/)).toBeInTheDocument();
  });

  it('is read again every two seconds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serveReads(RUNNING, { ...RUNNING, chunks_done: 20, questions_done: 60 });
    render(<SearchTest />);
    await progress();

    await pause(2100);
    expect(await screen.findByText(/20 of 40 chunks, 60 questions searched/)).toBeInTheDocument();
  });

  it('shows its result once it ends', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serveReads(RUNNING, done());
    render(<SearchTest />);
    await progress();

    await pause(2100);
    expect(await table()).toBeInTheDocument();
  });

  it('is read no more once it has ended', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const reads = serveReads(RUNNING, done());
    render(<SearchTest />);
    await progress();
    await pause(2100);
    await table();

    const readsWhenDone = reads.count;
    await pause(6000);
    expect(reads.count).toBe(readsWhenDone);
  });

  it('is not read again before the last read has answered', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const slow = held();
    const reads = serveReads(RUNNING, slow.answer);
    render(<SearchTest />);
    await progress();

    await pause(10_000);
    expect(reads.count).toBe(2);
  });

  it('is left running when the page is closed, which only stops the reading', async () => {
    /** Nothing is sent to cancel it: a request without a handler would fail this test. */
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const reads = serveReads(RUNNING);
    const page = render(<SearchTest />);
    await progress();

    page.unmount();
    const readsWhenClosed = reads.count;
    await pause(6000);
    expect(reads.count).toBe(readsWhenClosed);
  });

  it('is read no more when the page is closed while a read is on its way', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const slow = held();
    const reads = serveReads(RUNNING, slow.answer, RUNNING);
    const page = render(<SearchTest />);
    await progress();
    await pause(2100);

    page.unmount();
    slow.release(HttpResponse.json(RUNNING));
    await pause(6000);
    expect(reads.count).toBe(2);
  });

  it('says why the run cannot be read', async () => {
    server.use(http.get(ROUTE, () => failure('The server failed')));
    render(<SearchTest />);

    expect(await screen.findByRole('alert')).toHaveTextContent('The server failed');
  });

  it('drops that message once a later read answers', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serveReads(RUNNING, () => failure('The server failed'), RUNNING);
    render(<SearchTest />);
    await progress();
    await pause(2100);
    await screen.findByRole('alert');

    await pause(2100);
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });
});

describe('a failed search test', () => {
  const FAILED: SearchTestRun = { ...RUNNING, status: 'failed', message: 'The corpus is empty' };

  it('shows why', async () => {
    serveRun(FAILED);
    render(<SearchTest />);

    expect(await screen.findByRole('alert')).toHaveTextContent('The corpus is empty');
  });

  it('shows no result', async () => {
    serveRun({ ...FAILED, result: RESULT });
    render(<SearchTest />);

    await screen.findByRole('alert');
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('can be started again', async () => {
    serveRun(FAILED);
    render(<SearchTest />);

    await screen.findByRole('alert');
    expect(await startButton()).toBeEnabled();
  });
});

describe('the result of a search test', () => {
  it('is shown again when the page is opened after the run', async () => {
    serveRun(done());
    render(<SearchTest />);

    expect(await table()).toBeInTheDocument();
  });

  it('has a column per mode', async () => {
    serveRun(done());
    render(<SearchTest />);

    const headers = within(await table()).getAllByRole('columnheader').map((header) => header.textContent);
    expect(headers.slice(1)).toEqual(['Questions', 'Semantic', 'Keyword', 'Hybrid']);
  });

  it('has a row per line of the result', async () => {
    serveRun(done());
    render(<SearchTest />);

    expect(within(await table()).getAllByRole('row')).toHaveLength(6);
  });

  it('gives each row the share found in the top 1, 5 and 10 of each mode', async () => {
    serveRun(done());
    render(<SearchTest />);

    expect(await row('Natural question')).toHaveTextContent(/25% \/ 50% \/ 75%.*50% \/ 50% \/ 100%.*–/);
  });

  it.each(['Natural question', 'Law section', 'N:N', 'Property label', 'Plan identifier'])(
    'names a row "%s" by its question kind or spelling',
    async (name) => {
      serveRun(done());
      render(<SearchTest />);

      expect(await row(name)).toBeInTheDocument();
    },
  );

  it('counts the finds of the heading chunk on law section rows', async () => {
    serveRun(done());
    render(<SearchTest />);

    expect(await row('Law section')).toHaveTextContent(/heading 3.*heading 1.*heading 4/);
  });

  it('counts no heading chunk on other rows', async () => {
    serveRun(done());
    render(<SearchTest />);

    expect(await row('Natural question')).not.toHaveTextContent('heading');
  });

  it('counts the skipped chunks', async () => {
    serveRun(done());
    render(<SearchTest />);

    expect(await screen.findByText(/Skipped chunks: 2/)).toBeInTheDocument();
  });

  it('says that semantic and hybrid search could not run', async () => {
    serveRun(done());
    render(<SearchTest />);

    expect(await screen.findByText(/Semantic and hybrid could not run on 5 questions/)).toBeInTheDocument();
  });

  it('says nothing of skips when there were none', async () => {
    serveRun(done({ skipped: 0 }));
    render(<SearchTest />);

    await table();
    expect(screen.queryByText(/Skipped chunks/)).not.toBeInTheDocument();
  });

  it('says nothing of missing embeddings when there were none', async () => {
    serveRun(done({ without_embedding: 0 }));
    render(<SearchTest />);

    await table();
    expect(screen.queryByText(/could not run on/)).not.toBeInTheDocument();
  });

  it.each(['PBL 9:6', 'Plan- och bygglag (2010:900), 9 kap. 6 §', '6 § Bygglov krävs för nybyggnad.'])(
    'shows "%s" on a miss: its question and the sampled chunk',
    async (text) => {
      expect(await firstMiss()).toHaveTextContent(text);
    },
  );

  it.each([['Semantic', 'rank 3'], ['Keyword', 'not in the top 10'], ['Hybrid', 'could not run']])(
    'shows the rank of a miss in %s search',
    async (mode, rank) => {
      expect(within(await firstMiss()).getByRole('group', { name: mode })).toHaveTextContent(rank);
    },
  );

  it.each([['Semantic', 'Jordabalk (1970:994), 9 kap. 6 §'], ['Keyword', 'Miljöbalk (1998:808), 9 kap. 6 §']])(
    'shows the top results of %s search beside the miss',
    async (mode, source) => {
      expect(within(await firstMiss()).getByRole('group', { name: mode })).toHaveTextContent(source);
    },
  );

  it.each([['Keyword tokens (question)', ['pbl', '9:6 (discarded)']], ['Keyword tokens (chunk)', ['bygglov', 'nybygg']]])(
    'lists the %s of a miss, the discarded ones marked',
    async (name, expected) => {
      const list = within(await firstMiss()).getByRole('list', { name });

      expect(within(list).getAllByRole('listitem').map((item) => item.textContent?.trim())).toEqual(expected);
    },
  );

  it('says when there are no misses', async () => {
    serveRun(done({ misses: [] }));
    render(<SearchTest />);

    expect(await screen.findByText('No misses.')).toBeInTheDocument();
  });

  it('lists nothing when there are no misses', async () => {
    serveRun(done({ misses: [] }));
    render(<SearchTest />);

    await screen.findByText('No misses.');
    expect(screen.queryByRole('list', { name: 'Misses' })).not.toBeInTheDocument();
  });
});

describe('exporting the result of a search test', () => {
  /** What each click on the export button downloads: the file name, and the text of the file. */
  function recordDownloads() {
    const blobs: Blob[] = [];
    const files: { name: string; blob: Blob }[] = [];
    vi.stubGlobal('URL', Object.assign(URL, {
      createObjectURL: (blob: Blob) => {
        blobs.push(blob);
        return `blob:export-${blobs.length - 1}`;
      },
      revokeObjectURL: () => {},
    }));
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      files.push({ name: this.download, blob: blobs[Number(this.href.replace(/^.*export-/, ''))] });
    });
    return files;
  }

  const textOf = (blob: Blob) =>
    new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(blob);
    });

  const exportButton = () => screen.findByRole('button', { name: 'Export result' });
  const sampledOf37 = () => ({ ...done(), sampled: 37 });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('is offered beside the result of a finished run', async () => {
    serveRun(done());
    render(<SearchTest />);

    await table();
    expect(await exportButton()).toBeEnabled();
  });

  it('is offered again when the page is opened after the run', async () => {
    serveReads(RUNNING, done());
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<SearchTest />);
    await progress();
    await pause(2100);

    expect(await exportButton()).toBeInTheDocument();
  });

  it.each([
    ['there is no run', null],
    ['a run is going', RUNNING],
    ['a run failed', { ...RUNNING, status: 'failed', message: 'The corpus is empty', result: RESULT } as SearchTestRun],
  ])('is not offered when %s', async (_when, run) => {
    serveRun(run);
    render(<SearchTest />);

    await startButton();
    await settle();
    expect(screen.queryByRole('button', { name: 'Export result' })).not.toBeInTheDocument();
  });

  it('downloads one JSON file holding the whole run, nothing trimmed', async () => {
    const files = recordDownloads();
    const run = sampledOf37();
    serveRun(run);
    const user = userEvent.setup();
    render(<SearchTest />);

    await user.click(await exportButton());
    expect(files).toHaveLength(1);
    expect(files[0].blob.type).toBe('application/json');
    expect(JSON.parse(await textOf(files[0].blob))).toEqual(run);
  });

  it('names the file with the time of the click and the number of chunks sampled', async () => {
    const files = recordDownloads();
    serveRun(sampledOf37());
    const user = userEvent.setup();
    render(<SearchTest />);
    const button = await exportButton();

    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-04T15:30:45.123Z'));
    await user.click(button);
    expect(files.map((file) => file.name)).toEqual(['search-test-2026-12-04T15-30-45-123Z-37-chunks.json']);
  });

  it('downloads another file, under another name, when clicked again', async () => {
    const files = recordDownloads();
    serveRun(sampledOf37());
    const user = userEvent.setup();
    render(<SearchTest />);
    const button = await exportButton();

    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-04T15:30:45.123Z'));
    await user.click(button);
    vi.setSystemTime(new Date('2026-12-04T15:30:45.124Z'));
    await user.click(button);
    expect(files).toHaveLength(2);
    expect(files[0].name).not.toBe(files[1].name);
  });
});
