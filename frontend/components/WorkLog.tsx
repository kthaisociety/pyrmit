'use client';

import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import { fill, type Translate, useLanguage } from '@/lib/i18n';
import type { MessageKey } from '@/lib/messages';
import { IMAGE_TOOLS, ToolImage, type PipelineEvent } from '@/components/PipelineTrace';

// One event of an answer's run, as the stream sends it: a status line, a tool call, or that call's result
export interface Step {
  type: 'thinking' | 'tool_call' | 'tool_result';
  label?: string;   // thinking
  name?: string;    // tool_call / tool_result
  input?: string;   // tool_call
  result?: string;  // tool_result
  chunks?: number;  // tool_result (agent): passages returned
  ms?: number;      // tool_result (agent): duration
  done: boolean;
}

// One row of the work log: a status step ("Understanding your question") or a tool call
interface LogItem {
  kind: 'thinking' | 'tool';
  name: string; // tool name, or the status label
  input?: string;
  result?: string;
  chunks?: number;
  ms?: number;
  done: boolean;
}

// Steps of an answer still generating in the background (the chat was reopened mid-run): the saved trace
// holds the tool calls made so far
export function stepsFromTrace(pipeline: PipelineEvent[]): Step[] {
  return pipeline
    .filter((event) => event.stage === 'call' && event.data.kind === 'tool')
    .flatMap((event) => {
      const call = event.data as { name?: string; tool?: string; input?: string; output?: string; matches?: number; duration_ms?: number };
      const name = call.tool ?? call.name?.split('(')[0] ?? 'tool';
      return [
        { type: 'tool_call', name, input: call.input, done: true },
        { type: 'tool_result', name, result: call.output ?? '', chunks: call.matches, ms: call.duration_ms, done: true },
      ] satisfies Step[];
    });
}

function logItems(steps: Step[]): LogItem[] {
  const items: LogItem[] = [];

  for (const step of steps) {
    if (step.type === 'thinking') {
      const label = step.label?.trim();
      if (label) items.push({ kind: 'thinking', name: label, done: step.done });
      continue;
    }

    if (step.type === 'tool_call') {
      items.push({ kind: 'tool', name: step.name || 'tool', input: step.input, done: step.done });
      continue;
    }

    // Results of parallel calls arrive in call order: the oldest call of that tool without a result
    const result = { result: step.result ?? '', chunks: step.chunks, ms: step.ms, done: true };
    const call = items.find((item) => item.kind === 'tool' && item.name === step.name && item.result === undefined);
    if (call) {
      Object.assign(call, result);
    } else {
      items.push({ kind: 'tool', name: step.name || 'tool', ...result });
    }
  }

  return items;
}

// The name a tool call is listed under; a tool without one is listed under its own name, tidied
const TOOL_LABEL: Record<string, MessageKey> = {
  find_kommun: 'chat.tool.kommun',
  search: 'chat.tool.search',
  grep: 'chat.tool.grep',
  list_documents: 'chat.tool.documents',
  read: 'chat.tool.read',
  law_section: 'chat.tool.law',
  plans: 'chat.tool.plans',
  plan_rules: 'chat.tool.planRules',
  view_map_area: 'chat.tool.map',
  view_pdf_page: 'chat.tool.pdfPage',
  embed_query: 'chat.tool.embed',
  retrieve_local_corpus: 'chat.tool.retrieve',
  retrieve_law_chunks: 'chat.tool.laws',
  retrieve_document_chunks: 'chat.tool.documents',
  law_agent: 'chat.tool.lawAgent',
  document_agent: 'chat.tool.documentAgent',
};

function toolLabel(name: string, t: Translate): string {
  const key = TOOL_LABEL[name];
  return key ? t(key) : name.replace(/_/g, ' ').replace(/^\w/, (char) => char.toUpperCase());
}

// What the call asked for, in one line: the agent sends its arguments as JSON, the RAG pipeline as plain text
function describeToolCall(name: string, t: Translate, input?: string): string {
  let args: Record<string, unknown> | null = null;
  try {
    const parsed = JSON.parse(input ?? '');
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) args = parsed;
  } catch {
    // plain text input
  }
  if (!args) return input ?? '';

  const values = args;
  const arg = (key: string) => (values[key] === undefined || values[key] === null ? '' : String(values[key]).trim());
  const quoted = (key: string) => (arg(key) ? `“${arg(key)}”` : '');

  switch (name) {
    case 'find_kommun':
      return arg('place');
    case 'search':
      return quoted('query');
    case 'grep':
      return `/${arg('pattern')}/`;
    case 'list_documents':
    case 'plans':
      return arg('kommun');
    case 'read':
      return arg('chunk_id') || arg('doc_id');
    case 'law_section':
      return `${arg('law')} ${arg('section')}`;
    case 'plan_rules':
      return arg('plan_id');
    case 'view_map_area':
      return fill(t('chat.call.around'), { place: quoted('around') });
    case 'view_pdf_page':
      return arg('doc_id');
    default:
      return Object.values(values).map(String).join(' · ');
  }
}

// The document a read / plan_rules call opened, from the first line of its result ("<title> (<kommun>, ...")
function resultTitle(item: LogItem): string | null {
  const first = (item.result ?? '').split('\n')[0];
  const pattern = item.name === 'read' ? / \([^()]*\d+ chunks.*$/ : item.name === 'plan_rules' ? / \([^()]*\), status .*$/ : null;
  return pattern && pattern.test(first) ? first.replace(pattern, '') : null;
}

function formatDuration(ms: number): string {
  return ms < 100 ? '<0.1 s' : `${(ms / 1000).toFixed(1)} s`;
}

const TOOL_ERROR = /^(Unknown|No kommun|No section|No plan registry|Invalid regex|Bad arguments|Only crawled|PDF file missing)|is not printed as text/;

// "{count} …" in the current language: `one` for exactly 1, `other` for any other count
export function plural(t: Translate, count: number, one: MessageKey, other: MessageKey): string {
  return fill(t(count === 1 ? one : other), { count: String(count) });
}

// What the call returned, in a few words (the agent's result text is cut at 300 characters)
function summarizeToolCall(item: LogItem, t: Translate): { text: string; error: boolean } {
  const result = item.result ?? '';
  const first = result.split('\n')[0].trim();
  if (TOOL_ERROR.test(first)) {
    return { text: first.length > 60 ? `${first.slice(0, 60)}…` : first, error: true };
  }

  const count = (pattern: RegExp) => {
    const match = result.match(pattern);
    return match ? Number(match[1]) : null;
  };
  let n: number | null = null;
  switch (item.name) {
    case 'find_kommun': {
      // One line per matching kommun ("Vallentuna (0115) – Stockholms län, ..."): the others are ambiguities
      const others = result.split('\n').filter((line) => / \(\d{4}\) – /.test(line)).length - 1;
      return { text: first.split(' – ')[0] + (others > 0 ? ` +${others}` : ''), error: false };
    }
    case 'grep':
      n = count(/^(\d+) matching chunks/);
      if (n !== null) return { text: plural(t, n, 'chat.result.matches.one', 'chat.result.matches.other'), error: n === 0 };
      break;
    case 'list_documents':
      n = count(/^(\d+) documents/);
      if (n !== null) return { text: plural(t, n, 'chat.result.documents.one', 'chat.result.documents.other'), error: n === 0 };
      break;
    case 'plans':
      n = count(/^(\d+) of \d+ plans/);
      if (n !== null) return { text: plural(t, n, 'chat.result.plans.one', 'chat.result.plans.other'), error: n === 0 };
      break;
    case 'plan_rules':
      n = count(/(\d+) provisions:/);
      if (n !== null) return { text: plural(t, n, 'chat.result.rules.one', 'chat.result.rules.other'), error: false };
      if (result.includes('No provisions extracted')) return { text: t('chat.result.noRules'), error: true };
      break;
    case 'view_map_area':
    case 'view_pdf_page':
      return { text: t('chat.result.image'), error: false };
  }

  if (item.chunks !== undefined) {
    return item.chunks === 0
      ? { text: t('chat.result.noResults'), error: true }
      : { text: plural(t, item.chunks, 'chat.result.passages.one', 'chat.result.passages.other'), error: false };
  }
  return { text: first.length > 40 ? `${first.slice(0, 40)}…` : first, error: false };
}

// How many steps show while the agent works; the earlier ones on demand
const VISIBLE_STEPS = 6;

// Seconds since `startedAt`, counted in place: no render per tick
function Timer({ startedAt }: { startedAt: number }) {
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const tick = () => {
      if (ref.current) ref.current.textContent = `${((Date.now() - startedAt) / 1000).toFixed(1)} s`;
    };
    tick();
    const timer = setInterval(tick, 100);
    return () => clearInterval(timer);
  }, [startedAt]);
  return <span ref={ref} className="text-[13px] tabular-nums text-zinc-500 dark:text-zinc-400" />;
}

// The round mark before a step: a spinner while it runs, then a check that draws itself, or a warning
function StepMark({ done, error = false }: { done: boolean; error?: boolean }) {
  if (!done) {
    return <span className="grid size-5 shrink-0 place-items-center"><span className="ui-ring size-[13px]" /></span>;
  }
  return (
    <span className={`grid size-5 shrink-0 place-items-center rounded-full ${error ? 'bg-warn-tint text-warn' : 'bg-ok-tint text-ok'}`}>
      {error ? <span className="text-[11px] font-bold leading-none">!</span> : (
        <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="3"
             strokeLinecap="round" strokeLinejoin="round" className="ui-check" aria-hidden>
          <path d="M5 12.5l4.5 4.5L19 7.5" />
        </svg>
      )}
    </span>
  );
}

function LogRow({ item, done }: { item: LogItem; done: boolean }) {
  const { t } = useLanguage();
  const [open, setOpen] = useState(false);

  if (item.kind === 'thinking') {
    return (
      <li className="ui-step flex min-h-8 items-center gap-2.5 text-[13.5px] text-zinc-500 dark:text-zinc-400">
        <StepMark done={done} />
        <span className={done ? '' : 'text-zinc-800 dark:text-zinc-100'}>{item.name}</span>
      </li>
    );
  }

  const label = toolLabel(item.name, t);
  const call = describeToolCall(item.name, t, item.input);
  const title = resultTitle(item);
  const summary = item.done && item.result !== undefined ? summarizeToolCall(item, t) : null;
  const showImage = done && IMAGE_TOOLS.has(item.name) && !summary?.error && typeof item.input === 'string';

  return (
    <li className="ui-step">
      <button
        onClick={() => setOpen((o) => !o)}
        disabled={!item.result}
        title={item.input}
        className="flex min-h-8 w-full items-center gap-2.5 rounded-lg text-left text-[13.5px] disabled:cursor-default"
      >
        <StepMark done={done} error={summary?.error} />
        <span className={`shrink-0 font-semibold ${done ? 'text-zinc-800 dark:text-zinc-100' : 'text-brand-ink'}`}>{label}</span>
        <span className="min-w-0 truncate text-zinc-500 dark:text-zinc-400">{title ?? call}</span>
        <span className="ml-auto flex shrink-0 items-center gap-4 pl-3 text-[12.5px] tabular-nums text-zinc-500 dark:text-zinc-400">
          {summary && <span className={summary.error ? 'text-warn' : ''}>{summary.text}</span>}
          {item.ms !== undefined && <span className="w-11 text-right">{formatDuration(item.ms)}</span>}
        </span>
      </button>
      {showImage && (
        // 30 px: under the row's text, past its mark (20 px) and the gap
        <div className="ui-fade mb-2 ml-[30px] mt-0.5">
          <ToolImage compact call={{ kind: 'tool', name: item.name, tool: item.name, input: item.input }} />
        </div>
      )}
      {open && item.result && (
        <pre className="mb-1.5 ml-[30px] max-h-40 overflow-auto whitespace-pre-wrap rounded-lg border border-zinc-200 bg-zinc-50 px-2.5 py-2 text-[11px] leading-relaxed text-zinc-600 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-300">
          {item.result}
        </pre>
      )}
    </li>
  );
}

// What the agent does before it answers. While it works: "Working" with a timer and the steps as they come.
// Once the answer's text starts: one line, "Worked for 7 s" and the number of tool calls, which opens the steps.
export default function WorkLog({ steps, running, startedAt, workMs }: { steps: Step[]; running: boolean; startedAt?: number; workMs?: number }) {
  const { t } = useLanguage();
  const [opened, setOpened] = useState(false);
  const [showEarlier, setShowEarlier] = useState(false);
  const items = logItems(steps);
  const toolCount = items.filter((item) => item.kind === 'tool').length;

  if (!running && items.length === 0) {
    return null;
  }

  const listed = running || opened;
  const hidden = running && !showEarlier ? Math.max(0, items.length - VISIBLE_STEPS) : 0;
  const calls = toolCount > 0 ? plural(t, toolCount, 'chat.toolCalls.one', 'chat.toolCalls.other') : null;

  return (
    <section className="mb-3.5">
      {running ? (
        <div className="flex h-[30px] items-center gap-[9px] text-sm">
          <span className="grid size-[18px] place-items-center"><span className="ui-ring size-[14px]" /></span>
          <span className="ui-shimmer font-semibold">{t('chat.working')}</span>
          {startedAt !== undefined && <Timer startedAt={startedAt} />}
        </div>
      ) : (
        <button
          type="button"
          aria-expanded={opened}
          onClick={() => setOpened((o) => !o)}
          className="-ml-1 flex h-[30px] items-center gap-[9px] rounded-[9px] pl-1 pr-2.5 text-sm hover:bg-zinc-900/5 dark:hover:bg-white/10"
        >
          <span className="grid size-[18px] place-items-center text-ok"><Check size={15} strokeWidth={2.6} /></span>
          <span className="font-semibold text-zinc-800 dark:text-zinc-100">
            {workMs !== undefined ? fill(t('chat.workedFor'), { time: `${Math.max(1, Math.round(workMs / 1000))} s` }) : t('chat.steps')}
          </span>
          {calls && <span className="text-[13px] text-zinc-500 dark:text-zinc-400">{calls}</span>}
          <ChevronDown size={14} className={`text-zinc-400 transition-transform duration-300 ${opened ? 'rotate-180' : ''}`} />
        </button>
      )}
      {listed && items.length > 0 && (
        <ol className={`pb-1 pl-0.5 pt-2 ${running ? '' : 'max-h-96 overflow-y-auto'}`}>
          {hidden > 0 && (
            <li>
              <button
                onClick={() => setShowEarlier(true)}
                className="h-7 pl-[30px] text-left text-[12.5px] text-zinc-500 hover:text-zinc-700 dark:text-zinc-400 dark:hover:text-zinc-200"
              >
                {plural(t, hidden, 'chat.earlierSteps.one', 'chat.earlierSteps.other')}
              </button>
            </li>
          )}
          {items.slice(hidden).map((item, offset) => {
            const index = hidden + offset;
            // A status step is over once anything follows it
            const done = item.kind === 'thinking' ? item.done || index < items.length - 1 : item.done;
            return <LogRow key={index} item={item} done={done} />;
          })}
        </ol>
      )}
    </section>
  );
}
