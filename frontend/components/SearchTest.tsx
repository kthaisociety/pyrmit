'use client';

import { useCallback, useEffect, useRef, useState, type ReactElement, type ReactNode } from 'react';
import { Download, Loader2, Play } from 'lucide-react';
import { authFetch } from '@/lib/auth';
import { formatNumber } from '@/lib/corpus';

// The search mode test of the Pipeline view (issue #124): sample chunks of the connected corpus, search a question
// written from each, and compare semantic, keyword and hybrid search. PipelineBrowser shows it in the search quality
// section. The types are the backend's (schemas.py, SearchTest*).

/** The three ways each question is searched. */
export type SearchMode = 'semantic' | 'keyword' | 'hybrid';

/** What a question is written from: a model's natural question, or one of the three bare references. */
export type SearchQuestionKind = 'natural' | 'statute' | 'property' | 'plan';

/** How one mode did on the questions of one table row. */
export interface SearchTestScore {
  questions: number;
  top1: number; // shares from 0 to 1
  top5: number;
  top10: number;
  heading: number | null; // statute rows only
}

/** One line of the result table: a question kind, or one spelling of a reference kind. */
export interface SearchTestRow {
  kind: SearchQuestionKind;
  spelling: string | null; // null: every question of the kind
  questions: number;
  modes: Record<SearchMode, SearchTestScore | null>;
}

/** A chunk as a miss shows it. */
export interface SearchTestHit {
  chunk_id: string;
  source: string;
  text: string;
}

/** A question whose chunk some mode did not find in its top 10. */
export interface SearchTestMiss {
  question: string;
  kind: SearchQuestionKind;
  spelling: string | null;
  chunk: SearchTestHit;
  ranks: Partial<Record<SearchMode, number | null>>; // a mode left out could not run
  top: Partial<Record<SearchMode, SearchTestHit[]>>;
  question_tokens: { token: string; searched: boolean }[];
  chunk_tokens: string[];
}

/** What a finished search test found. */
export interface SearchTestResult {
  rows: SearchTestRow[];
  misses: SearchTestMiss[];
  skipped: number;
  without_embedding: number;
}

/** A search test run as the backend gives it, while it runs and afterwards. */
export interface SearchTestRun {
  status: 'running' | 'done' | 'failed';
  chunks: number;
  sampled: number;
  chunks_done: number;
  questions_done: number;
  message: string | null;
  result: SearchTestResult | null;
}

const ROUTE = '/api/pipeline/search-test';
const POLL_MS = 2000;
const DEFAULT_CHUNKS = 40;
const MAX_CHUNKS = 200;

const MODES: [SearchMode, string][] = [['semantic', 'Semantic'], ['keyword', 'Keyword'], ['hybrid', 'Hybrid']];
const KINDS: Record<SearchQuestionKind, string> = {
  natural: 'Natural question',
  statute: 'Law section',
  property: 'Property label',
  plan: 'Plan identifier',
};

/** The run in a response, or an error with the backend's `detail`. */
async function runOf(response: Response): Promise<SearchTestRun | null> {
  if (response.ok) return response.json();
  const data = await response.json().catch(() => null);
  throw new Error(typeof data?.detail === 'string' ? data.detail : `HTTP ${response.status}`);
}

function message(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function percent(share: number): string {
  return `${Math.round(100 * share)}%`;
}

/** The run as one JSON file, named with the time of the click and the chunks sampled, and handed to the browser. */
function downloadRun(run: SearchTestRun) {
  const time = new Date().toISOString().replace(/[:.]/g, '-');
  const blob = new Blob([JSON.stringify(run, null, 2)], { type: 'application/json' });
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `search-test-${time}-${run.sampled}-chunks.json`;
  link.click();
  URL.revokeObjectURL(link.href);
}

function Failure({ children }: { children: ReactNode }) {
  return <p role="alert" className="text-xs text-red-600">{children}</p>;
}

function ResultTable({ rows }: { rows: SearchTestRow[] }) {
  return (
    <div className="overflow-x-auto">
      <table aria-label="Search test results" className="w-full text-xs">
        <caption className="pb-1 text-left text-[11px] text-zinc-500">
          Share of the questions found in the top 1 / 5 / 10
        </caption>
        <thead>
          <tr className="border-b border-zinc-200 text-left text-zinc-500 dark:border-zinc-700">
            <th className="px-2 py-1 font-medium">Question</th>
            <th className="px-2 py-1 text-right font-medium">Questions</th>
            {MODES.map(([mode, name]) => <th key={mode} className="px-2 py-1 text-right font-medium">{name}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr
              key={`${row.kind} ${row.spelling}`}
              className="border-b border-zinc-100 align-top text-zinc-700 dark:border-zinc-800 dark:text-zinc-300"
            >
              <td className={`px-2 py-1 ${row.spelling === null ? 'font-medium' : 'pl-6 text-zinc-500'}`}>
                {row.spelling ?? KINDS[row.kind]}
              </td>
              <td className="px-2 py-1 text-right tabular-nums">{formatNumber(row.questions)}</td>
              {MODES.map(([mode]) => {
                const score = row.modes[mode];
                return (
                  <td key={mode} className="px-2 py-1 text-right tabular-nums">
                    {score ? `${percent(score.top1)} / ${percent(score.top5)} / ${percent(score.top10)}` : '–'}
                    {score && score.heading !== null && (
                      <div className="text-[11px] text-zinc-500">heading {score.heading}</div>
                    )}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Tokens({ name, tokens }: { name: string; tokens: { text: string; searched: boolean }[] }) {
  return (
    <div className="space-y-1">
      <p className="text-[11px] font-medium text-zinc-500">{name}</p>
      <ul aria-label={name} className="flex max-h-24 flex-wrap gap-1 overflow-y-auto">
        {tokens.map((token) => (
          <li
            key={token.text}
            className={`rounded px-1.5 py-0.5 font-mono text-[11px] ${
              token.searched
                ? 'bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300'
                : 'bg-amber-50 text-amber-800 dark:bg-amber-950/50 dark:text-amber-300'
            }`}
          >
            {token.searched ? token.text : `${token.text} (discarded)`}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Miss({ miss }: { miss: SearchTestMiss }) {
  return (
    <li className="space-y-2 rounded-lg border border-zinc-200 p-3 text-xs dark:border-zinc-800">
      <p className="font-medium text-zinc-900 dark:text-zinc-100">{miss.question}</p>
      <div className="rounded bg-zinc-50 px-2 py-1.5 dark:bg-zinc-900">
        <p className="text-[11px] font-medium text-zinc-500">Sampled chunk: {miss.chunk.source}</p>
        <p className="max-h-32 overflow-y-auto whitespace-pre-wrap text-zinc-700 dark:text-zinc-300">{miss.chunk.text}</p>
      </div>
      <div className="grid gap-2 md:grid-cols-3">
        {MODES.map(([mode, name]) => {
          const rank = miss.ranks[mode];
          return (
            <div key={mode} role="group" aria-label={name} className="space-y-1">
              <p className="font-medium text-zinc-800 dark:text-zinc-200">
                {name}:{' '}
                <span className="font-normal text-zinc-500">
                  {rank === undefined ? 'could not run' : rank === null ? 'not in the top 10' : `rank ${rank}`}
                </span>
              </p>
              <ol className="list-decimal space-y-0.5 pl-4 text-[11px] text-zinc-600 dark:text-zinc-400">
                {miss.top[mode]?.map((hit) => <li key={hit.chunk_id} title={hit.text}>{hit.source}</li>)}
              </ol>
            </div>
          );
        })}
      </div>
      <Tokens
        name="Keyword tokens (question)"
        tokens={miss.question_tokens.map(({ token, searched }) => ({ text: token, searched }))}
      />
      <Tokens name="Keyword tokens (chunk)" tokens={miss.chunk_tokens.map((text) => ({ text, searched: true }))} />
    </li>
  );
}

function Result({ result }: { result: SearchTestResult }) {
  return (
    <div className="space-y-3">
      <ResultTable rows={result.rows} />
      {result.skipped > 0 && (
        <p className="text-xs text-zinc-500">Skipped chunks: {result.skipped} (the model wrote no question for them)</p>
      )}
      {result.without_embedding > 0 && (
        <p className="text-xs text-amber-700 dark:text-amber-400">
          {`Semantic and hybrid could not run on ${result.without_embedding} questions: no embedding for them`}
        </p>
      )}
      <h4 className="text-xs font-semibold text-zinc-800 dark:text-zinc-200">Misses</h4>
      {result.misses.length === 0 ? (
        <p className="text-xs italic text-zinc-500">No misses.</p>
      ) : (
        <ul aria-label="Misses" className="space-y-2">
          {result.misses.map((miss, i) => <Miss key={i} miss={miss} />)}
        </ul>
      )}
    </div>
  );
}

/**
 * The backend's one search test run: read on mount, again every 2 seconds while it is going, and replaced by `start`.
 * Returns the run (null until read, or when there is none), whether it is running or being started, why the last
 * start or read failed (each null otherwise), and `start`, which asks for a run of that many chunks and, when refused,
 * reads the run again to show the one going.
 */
function useSearchTestRun() {
  const [run, setRun] = useState<SearchTestRun | null>(null);
  const [starting, setStarting] = useState(false);
  const [readError, setReadError] = useState<string | null>(null);
  const [startError, setStartError] = useState<string | null>(null);
  const latest = useRef(0);

  const read = useCallback(async () => {
    const request = ++latest.current;
    try {
      const answer = await runOf(await authFetch(ROUTE));
      if (request !== latest.current) return;
      setRun(answer);
      setReadError(null);
    } catch (error) {
      if (request === latest.current) setReadError(message(error));
    }
  }, []);

  useEffect(() => {
    read();
  }, [read]);

  const running = run?.status === 'running';
  useEffect(() => {
    if (!running) return;
    let timer: ReturnType<typeof setTimeout>;
    let stopped = false;
    const next = () => {
      timer = setTimeout(async () => {
        await read();
        if (!stopped) next();
      }, POLL_MS);
    };
    next();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [running, read]);

  const start = async (chunks: number) => {
    setStarting(true);
    setStartError(null);
    try {
      const answer = await runOf(await authFetch(ROUTE, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chunks }),
      }));
      latest.current += 1;
      setRun(answer);
      setReadError(null);
    } catch (error) {
      setStartError(message(error));
      read();
    } finally {
      setStarting(false);
    }
  };

  return { run, running, starting, startError, readError, start };
}

/**
 * The "Run search test" control, with the progress and result of the one run the backend holds. Developer tool: its
 * texts are English literals (ADR-0012).
 *
 * On mount it reads GET /api/pipeline/search-test, so a page opened again shows the latest run (nothing more than the
 * control when the answer is null).
 *
 * Control: a number field labelled "Chunks to sample", starting at 40, and a button "Run search test" that sends
 * POST /api/pipeline/search-test {chunks}. The button is disabled while a run is going and while the field holds
 * anything but a whole number from 1 to 200. A refused start (409: a run is already going) shows the response's
 * `detail` in an alert. A failed read does too.
 *
 * Running: "Drawing chunks…" until chunks are sampled, then "<chunks_done> of <sampled> chunks, <questions_done>
 * questions searched". It reads the run again every 2 seconds until it is no longer running, and stops reading when
 * it unmounts (the run goes on in the backend: nothing cancels it).
 *
 * Failed: the run's message in an alert, and no result.
 *
 * Done:
 * - a table named "Search test results" with the columns row name, "Questions", "Semantic", "Keyword", "Hybrid" and
 *   one row per result row, in order. The row name cell holds exactly "Natural question", "Law section", "Property
 *   label" or "Plan identifier" for a row of a whole kind, and the spelling for a spelling row. A mode cell reads
 *   "<top1> / <top5> / <top10>" in whole percents ("25% / 50% / 75%"), "–" when the mode searched none of the row,
 *   and on law section rows also "heading <n>".
 * - "Skipped chunks: <n>" when any were skipped.
 * - "Semantic and hybrid could not run on <n> questions" when without_embedding is not 0.
 * - a list named "Misses", one item per miss, everything shown without a click: the question; the sampled chunk's
 *   source and text; per mode a group named "Semantic", "Keyword" or "Hybrid" with "rank <n>", "not in the top 10"
 *   or "could not run" (the mode is not in the miss's ranks) and the sources of its top results; a list named
 *   "Keyword tokens (question)" where a discarded token reads "<token> (discarded)"; and a list named "Keyword tokens (chunk)".
 *   "No misses." instead of the list when there are none.
 * - a button "Export result" above the table that downloads the run as one JSON file, as the page holds it, named
 *   `search-test-<time of the click, to the millisecond>-<chunks sampled>-chunks.json`. A running or failed run has none.
 */
export default function SearchTest(): ReactElement {
  const [chunks, setChunks] = useState(String(DEFAULT_CHUNKS));
  const { run, running, starting, startError, readError, start } = useSearchTestRun();
  const count = Number(chunks);
  const valid = Number.isInteger(count) && count >= 1 && count <= MAX_CHUNKS;

  return (
    <div className="space-y-3 rounded-lg border border-zinc-200 p-3 dark:border-zinc-800">
      <div className="space-y-1">
        <h3 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">Search test on the connected corpus</h3>
        <p className="text-xs text-zinc-600 dark:text-zinc-400">
          Draws chunks at random from the corpus the chat reads, writes questions from each (one by the chat model, the
          others its own references) and searches every question in the three modes. It spends AI credits.
        </p>
      </div>
      <div className="flex flex-wrap items-end gap-2">
        <label className="space-y-1 text-xs text-zinc-500">
          <span className="block">Chunks to sample</span>
          <input
            type="number"
            min={1}
            max={MAX_CHUNKS}
            value={chunks}
            onChange={(e) => setChunks(e.target.value)}
            className="w-24 rounded-lg border border-zinc-300 bg-white px-2.5 py-1 text-xs text-zinc-900 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-100"
          />
        </label>
        <button
          onClick={() => start(count)}
          disabled={!valid || running || starting}
          className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
        >
          <Play size={12} />
          Run search test
        </button>
      </div>
      {startError && <Failure>{startError}</Failure>}
      {readError && <Failure>{readError}</Failure>}
      {run?.status === 'running' && (
        <p className="flex items-center gap-1.5 text-xs text-zinc-600 dark:text-zinc-400">
          <Loader2 size={13} className="animate-spin" />
          {run.sampled === 0
            ? 'Drawing chunks…'
            : `${run.chunks_done} of ${run.sampled} chunks, ${run.questions_done} questions searched`}
        </p>
      )}
      {run?.status === 'failed' && <Failure>{run.message}</Failure>}
      {run?.status === 'done' && run.result && (
        <>
          <button
            onClick={() => downloadRun(run)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-300 px-3 py-1.5 text-xs font-medium text-zinc-700 hover:bg-zinc-50 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800"
          >
            <Download size={12} />
            Export result
          </button>
          <Result result={run.result} />
        </>
      )}
    </div>
  );
}
