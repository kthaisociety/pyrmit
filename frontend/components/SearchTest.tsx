'use client';

import type { ReactElement } from 'react';

// The search mode test of the Pipeline view (issue #124): sample chunks of the connected corpus, search a question
// written from each, and compare semantic, keyword and hybrid search. PipelineBrowser shows it in the search quality
// section. The types are the backend's (schemas.py, SearchTest*).

export type SearchMode = 'semantic' | 'keyword' | 'hybrid';
export type SearchQuestionKind = 'natural' | 'statute' | 'property' | 'plan';

export interface SearchTestScore {
  questions: number;
  top1: number; // shares from 0 to 1
  top5: number;
  top10: number;
  heading: number | null; // statute rows only
}

export interface SearchTestRow {
  kind: SearchQuestionKind;
  spelling: string | null; // null: every question of the kind
  questions: number;
  modes: Record<SearchMode, SearchTestScore | null>;
}

export interface SearchTestHit {
  chunk_id: string;
  source: string;
  text: string;
}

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

export interface SearchTestResult {
  rows: SearchTestRow[];
  misses: SearchTestMiss[];
  skipped: number;
  without_embedding: number;
}

export interface SearchTestRun {
  status: 'running' | 'done' | 'failed';
  chunks: number;
  sampled: number;
  chunks_done: number;
  questions_done: number;
  message: string | null;
  result: SearchTestResult | null;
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
 *   "Question tokens" where a discarded token reads "<token> (discarded)"; and a list named "Chunk tokens".
 *   "No misses." instead of the list when there are none.
 */
export default function SearchTest(): ReactElement {
  throw new Error('Not implemented');
}
