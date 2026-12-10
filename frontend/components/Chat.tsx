'use client';

import { useState, useEffect, FormEvent, ReactNode, UIEvent, useRef } from 'react';
import Image from 'next/image';
import {
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  ClipboardList,
  Copy,
  Download,
  FileSearch,
  FileText,
  Image as ImageIcon,
  Layers,
  List,
  Loader2,
  Map as MapIcon,
  MapPin,
  Microscope,
  RefreshCw,
  Regex,
  Scale,
  Search,
  Sparkles,
  Square,
  ThumbsDown,
  ThumbsUp,
  Wrench,
} from 'lucide-react';
import { authFetch } from '@/lib/auth';
import { answerMarkdown, conversationMarkdown, downloadMarkdown, parseAssistantContent } from '@/lib/chatMarkdown';
import { fill, type LanguageState, useLanguage } from '@/lib/i18n';
import ChunkCard from '@/components/ChunkCard';
import PipelineTrace, { type PipelineEvent, type RetrievedChunk } from '@/components/PipelineTrace';
import QuestionCard, { getQuestionCard } from '@/components/QuestionCard';
import SourceViewer, { type Citation } from '@/components/SourceViewer';
import CitedMarkdown, { type ClaimFlag } from '@/components/CitedMarkdown';
import PlaceChip from '@/components/place/PlaceChip';
import PlacePanel from '@/components/place/PlacePanel';
import { placeFromHistory, placeLabel, pointLabel, type Pin } from '@/lib/place';

interface Message {
  id?: number;
  role: string;
  content: string;
  session_id?: string;
  created_at?: string;
  steps?: Step[];
  pipeline?: PipelineEvent[];
  trace?: PipelineEvent[] | null; // saved pipeline events, from the history endpoint
  // Assistant messages from the history: "streaming" | "done" | "error", "stopping" then "stopped" once stopped
  status?: string | null;
  rating?: 1 | -1 | null; // the user's thumbs up or down on an answer (AID-79)
  // An answer this page is receiving over its own stream (#137): "writing" until its text is finished, then
  // "checking" while its claims are checked; unset once the stream has ended. Never sent by the server.
  live?: 'writing' | 'checking';
}

interface Step {
  type: 'thinking' | 'tool_call' | 'tool_result';
  label?: string;   // thinking
  name?: string;    // tool_call / tool_result
  input?: string;   // tool_call
  result?: string;  // tool_result
  chunks?: number;  // tool_result (agent): passages returned
  ms?: number;      // tool_result (agent): duration
  done: boolean;
}

interface StreamEvent {
  type: string;
  delta?: string;
  token?: string;
  session_id?: string;
  label?: string;
  name?: string;
  input?: string;
  result?: string;
  chunks?: number;
  ms?: number;
  message?: string;
  stage?: string;
  data?: Record<string, unknown>;
  user_message_id?: number; // message_ids: the saved question and answer
  assistant_message_id?: number;
}

// An answer the server is still generating: its stream may be open here or not (the user left and came back)
function isGenerating(status: string | null | undefined): boolean {
  return status === 'streaming' || status === 'stopping';
}

const STREAM_STALL_MS = 45_000; // no bytes for this long (keep-alives every 10 s) = dead connection
const FOLLOW_THRESHOLD_PX = 80; // this close to the end of the conversation counts as at the bottom

interface ChatProps {
  sessionId: string | null;
  onSessionCreated: (newSessionId: string) => void;
  user: { name: string } | null;
}

type Translate = LanguageState['t'];

const EXAMPLE_PROMPTS = [
  'chat.example.apartments',
  'chat.example.height',
  'chat.example.detaljplan',
  'chat.example.setback',
] as const;

function extractSseEvents(rawBuffer: string): { events: StreamEvent[]; remainder: string } {
  const normalized = rawBuffer.replace(/\r\n/g, '\n');
  const frames = normalized.split('\n\n');
  const remainder = frames.pop() ?? '';
  const events: StreamEvent[] = [];

  for (const frame of frames) {
    const dataLines = frame
      .split('\n')
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart());

    if (dataLines.length === 0) {
      continue;
    }

    try {
      events.push(JSON.parse(dataLines.join('\n')) as StreamEvent);
    } catch {
      continue;
    }
  }

  return { events, remainder };
}

/** The question card of an assistant message (its `choices` event), or null when it asked nothing. */
function cardOf(message: Message) {
  const data = (message.pipeline ?? []).find((item) => item.stage === 'choices')?.data;
  return getQuestionCard(data, parseAssistantContent(message.content).body);
}

function getCitations(pipeline: PipelineEvent[]): Citation[] {
  const event = pipeline.find((item) => item.stage === 'citations');
  return ((event?.data.items as Citation[] | undefined) ?? []);
}

// The claim check of an answer (#82): null for an answer saved before the check existed, or not checked yet
interface ClaimCheck {
  status: 'checked' | 'failed';
  // A check that could not run, saved with what running it again needs (#139): the chat message to ask for.
  // Absent from a check that ran, and from one that failed before retries existed.
  message_id?: number;
  retry?: unknown;
  claims: {
    text: string;
    verdict: 'supported' | 'unsupported' | 'uncited';
    chunk_ids?: string[];
    supporting?: { chunk_id: string; sentence: string }[];
    unbacked?: string[]; // the sentences of the claim its sources do not back; absent from older answers
  }[];
}

function getClaimCheck(pipeline: PipelineEvent[]): ClaimCheck | null {
  const event = pipeline.find((item) => item.stage === 'claim_check');
  return event ? (event.data as unknown as ClaimCheck) : null;
}

function claimFlags(check: ClaimCheck | null): ClaimFlag[] {
  return (check?.claims ?? [])
    .filter((claim) => claim.verdict !== 'supported')
    .map((claim) => ({ text: claim.text, verdict: claim.verdict as ClaimFlag['verdict'],
                       unbacked: claim.unbacked ?? [], chunk_ids: claim.chunk_ids ?? [] }));
}

// What the source panel lists for a flagged claim (#138): the chunks the claim cites, in its order, under `label`.
// n = 0: not one numbered source. An uncited claim has none.
function claimSources(flag: ClaimFlag, citations: Citation[], label: string): Citation {
  const cited = citations.flatMap((citation) => citation.chunks);
  const ids = [...new Set(flag.chunk_ids ?? [])];
  const chunks = ids.flatMap((id) => cited.find((chunk) => chunk.chunk_id === id) ?? []);
  return { n: 0, label, chunks };
}

// chunk_id -> the sentences of that chunk that back a claim of the answer, for the source panel (#84)
function supportingSentences(check: ClaimCheck | null): Record<string, string[]> {
  const sentences: Record<string, string[]> = {};
  for (const claim of check?.claims ?? []) {
    for (const { chunk_id, sentence } of claim.supporting ?? []) {
      (sentences[chunk_id] ??= []).push(sentence);
    }
  }
  return sentences;
}

const CHECKING_LABEL = 'Checking the claims';

// Whether the live stream has said that the answer's claims are being checked
function startedChecking(steps: Step[] | undefined): boolean {
  return (steps ?? []).some((step) => step.type === 'thinking' && step.label === CHECKING_LABEL);
}

// One row of the live process timeline: a status step ("Understanding your question") or a tool call
interface ProcessItem {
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
function stepsFromTrace(pipeline: PipelineEvent[]): Step[] {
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

function getProcessItems(steps: Step[]): ProcessItem[] {
  const items: ProcessItem[] = [];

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

const TOOL_INFO: Record<string, { label: Parameters<Translate>[0]; icon: typeof Search }> = {
  find_kommun: { label: 'chat.tool.kommun', icon: MapPin },
  search: { label: 'chat.tool.search', icon: Search },
  grep: { label: 'chat.tool.grep', icon: Regex },
  list_documents: { label: 'chat.tool.documents', icon: List },
  read: { label: 'chat.tool.read', icon: BookOpen },
  law_section: { label: 'chat.tool.law', icon: Scale },
  plans: { label: 'chat.tool.plans', icon: Layers },
  plan_rules: { label: 'chat.tool.planRules', icon: FileText },
  view_map_area: { label: 'chat.tool.map', icon: MapIcon },
  view_pdf_page: { label: 'chat.tool.pdfPage', icon: ImageIcon },
  embed_query: { label: 'chat.tool.embed', icon: Sparkles },
  retrieve_local_corpus: { label: 'chat.tool.retrieve', icon: Search },
  retrieve_law_chunks: { label: 'chat.tool.laws', icon: Scale },
  retrieve_document_chunks: { label: 'chat.tool.documents', icon: FileText },
  law_agent: { label: 'chat.tool.lawAgent', icon: Scale },
  document_agent: { label: 'chat.tool.documentAgent', icon: FileText },
};

function toolInfo(name: string, t: Translate) {
  const info = TOOL_INFO[name];
  if (info) return { label: t(info.label), icon: info.icon };
  return {
    label: name.replace(/_/g, ' ').replace(/^\w/, (char) => char.toUpperCase()),
    icon: Wrench,
  };
}

// What the call asked for, in one line: the agent sends its arguments as JSON, the RAG pipeline as plain text
function describeToolCall(name: string, t: Translate, input?: string): { text: string; tags: string[] } {
  let args: Record<string, unknown> | null = null;
  try {
    const parsed = JSON.parse(input ?? '');
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) args = parsed;
  } catch {
    // plain text input
  }
  if (!args) {
    return { text: input ?? '', tags: [] };
  }

  const values = args;
  const arg = (key: string) => (values[key] === undefined || values[key] === null ? '' : String(values[key]).trim());
  const quoted = (key: string) => (arg(key) ? `“${arg(key)}”` : '');
  const tags = (...items: string[]) => items.filter(Boolean);
  const scope = arg('scope') && arg('scope') !== 'all' ? arg('scope') : '';

  switch (name) {
    case 'find_kommun':
      return { text: arg('place'), tags: [] };
    case 'search':
      return { text: quoted('query'), tags: tags(arg('kommun'), scope) };
    case 'grep':
      return { text: `/${arg('pattern')}/`, tags: tags(arg('kommun'), scope) };
    case 'list_documents':
      return { text: arg('kommun'), tags: tags(arg('doc_type'), quoted('title_contains')) };
    case 'read':
      return {
        text: arg('chunk_id') || arg('doc_id'),
        tags: tags(!arg('chunk_id') && Number(arg('start')) > 0 ? fill(t('chat.call.from'), { start: arg('start') }) : ''),
      };
    case 'law_section':
      return { text: `${arg('law')} ${arg('section')}`, tags: [] };
    case 'plans':
      return { text: arg('kommun'), tags: tags(quoted('query'), arg('status')) };
    case 'plan_rules':
      return { text: arg('plan_id'), tags: tags(arg('topic')) };
    case 'view_map_area':
      return {
        text: fill(t('chat.call.around'), { place: quoted('around') }),
        tags: tags(arg('doc_id'), arg('page') && fill(t('chat.call.page'), { page: arg('page') })),
      };
    case 'view_pdf_page':
      return { text: arg('doc_id'), tags: tags(fill(t('chat.call.page'), { page: arg('page') || '1' })) };
    default:
      return { text: Object.values(values).map(String).join(' · '), tags: [] };
  }
}

// The document a read / plan_rules call opened, from the first line of its result ("<title> (<kommun>, ...")
function resultTitle(item: ProcessItem): string | null {
  const first = (item.result ?? '').split('\n')[0];
  const pattern = item.name === 'read' ? / \([^()]*\d+ chunks.*$/ : item.name === 'plan_rules' ? / \([^()]*\), status .*$/ : null;
  return pattern && pattern.test(first) ? first.replace(pattern, '') : null;
}

function formatDuration(ms: number): string {
  return ms < 100 ? '<0.1 s' : `${(ms / 1000).toFixed(1)} s`;
}

const TOOL_ERROR =/^(Unknown|No kommun|No section|No plan registry|Invalid regex|Bad arguments|Only crawled|PDF file missing)|is not printed as text/;

// "{count} …" in the current language: `one` for exactly 1, `other` for any other count
function plural(t: Translate, count: number, one: Parameters<Translate>[0], other: Parameters<Translate>[0]): string {
  return fill(t(count === 1 ? one : other), { count: String(count) });
}

// What the call returned, in a few words (the agent's result text is cut at 300 characters)
function summarizeToolCall(item: ProcessItem, t: Translate): { text: string; error: boolean } {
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

function CollapsibleMetaSection({
  title,
  icon,
  badge,
  children,
  defaultOpen = false,
  forceOpen = false,
}: {
  title: string;
  icon: ReactNode;
  badge?: string;
  children: ReactNode;
  defaultOpen?: boolean;
  forceOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen || forceOpen);
  const visibleOpen = forceOpen || open;

  return (
    <section className="overflow-hidden rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50/70 dark:bg-zinc-900/40">
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-3 px-3 py-2 text-left transition-colors hover:bg-zinc-100 dark:hover:bg-zinc-800/60"
      >
        <div className="flex size-7 items-center justify-center rounded-lg border border-zinc-200 bg-white text-zinc-600 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-300">
          {icon}
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-[11px] font-semibold uppercase tracking-[0.2em] text-zinc-500 dark:text-zinc-400">
            {title}
          </div>
        </div>
        {badge && (
          <span className="rounded-full border border-zinc-200 bg-white px-2 py-0.5 text-[10px] font-medium text-zinc-500 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-300">
            {badge}
          </span>
        )}
        {visibleOpen ? <ChevronDown size={14} className="text-zinc-400" /> : <ChevronRight size={14} className="text-zinc-400" />}
      </button>
      {visibleOpen && (
        <div className="border-t border-zinc-200 px-3 pb-3 pt-2 dark:border-zinc-700">
          {children}
        </div>
      )}
    </section>
  );
}

const TABLE_LABELS: Record<string, Parameters<Translate>[0]> = {
  law: 'chat.table.law',
  document: 'chat.table.document',
};

interface SourceChunk extends RetrievedChunk {
  agent: string;
}

function getRetrievedChunksBySource(pipeline: PipelineEvent[]): Map<string, SourceChunk[]> {
  const bySource = new Map<string, SourceChunk[]>();
  const seen = new Set<string>();

  for (const event of pipeline) {
    if (event.stage !== 'retrieval') continue;
    const agent = String(event.data.agent ?? '');
    for (const match of (event.data.matches as RetrievedChunk[] | undefined) ?? []) {
      const key = `${agent}:${match.source}:${match.chunk_index}`;
      if (seen.has(key)) continue;
      seen.add(key);
      bySource.set(match.source, [...(bySource.get(match.source) ?? []), { ...match, agent }]);
    }
  }

  for (const chunks of bySource.values()) {
    chunks.sort((a, b) => (a.distance ?? 1) - (b.distance ?? 1));
  }
  return bySource;
}

function SourceList({ sources, pipeline }: { sources: string[]; pipeline: PipelineEvent[] }) {
  const { t } = useLanguage();
  const [selected, setSelected] = useState<string | null>(null);
  const chunksBySource = getRetrievedChunksBySource(pipeline);
  const selectedChunks = selected ? chunksBySource.get(selected) ?? [] : [];

  return (
    <div className="space-y-3 pt-1">
      <div className="flex flex-wrap gap-2">
        {sources.map((source, index) => {
          const count = chunksBySource.get(source)?.length ?? 0;
          const active = selected === source;
          return (
            <button
              key={`${source}-${index}`}
              onClick={() => setSelected(active ? null : source)}
              className={`rounded-full border px-2.5 py-1 text-[11px] transition-colors ${
                active
                  ? 'border-blue-500 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/60 dark:text-blue-300'
                  : 'border-zinc-200 bg-white text-zinc-600 hover:border-zinc-400 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-300 dark:hover:border-zinc-500'
              }`}
            >
              {source}
              {count > 0 && <span className="ml-1 opacity-60">· {count}</span>}
            </button>
          );
        })}
      </div>

      {selected && (
        selectedChunks.length > 0 ? (
          <div className="space-y-1.5">
            {selectedChunks.map((chunk, i) => (
              <ChunkCard
                key={`${chunk.agent}-${chunk.chunk_index}-${i}`}
                source={chunk.source}
                chunkIndex={chunk.chunk_index}
                distance={chunk.distance}
                content={chunk.content}
                meta={[TABLE_LABELS[chunk.agent] ? t(TABLE_LABELS[chunk.agent]) : chunk.agent]}
                defaultOpen={selectedChunks.length === 1}
              />
            ))}
          </div>
        ) : (
          <p className="text-xs italic text-zinc-500">
            {t('chat.noChunkDetails')}
          </p>
        )
      )}
    </div>
  );
}

// Numbered sources of an agent answer: the same numbers as the [n] in the text, each opens the source panel
function CitationList({ citations, onOpen }: { citations: Citation[]; onOpen: (citation: Citation) => void }) {
  const { t } = useLanguage();
  return (
    <div className="space-y-1.5 pt-1">
      {citations.map((citation) => (
        <button
          key={citation.n}
          onClick={() => onOpen(citation)}
          className="flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left text-xs text-zinc-700 hover:bg-zinc-100 dark:text-zinc-200 dark:hover:bg-zinc-800"
        >
          <span className="mt-px rounded bg-blue-100 px-1.5 font-semibold text-blue-700 dark:bg-blue-950 dark:text-blue-300">
            {citation.n}
          </span>
          <span className="min-w-0 flex-1">{citation.label}</span>
          <span className="text-zinc-400">
            {fill(t(citation.chunks.length > 1 ? 'chat.passages.other' : 'chat.passages.one'), { count: String(citation.chunks.length) })}
          </span>
        </button>
      ))}
    </div>
  );
}

// Inspection panels shown under a finished answer
function AnswerDetails({ sources, pipeline, citations, onOpenCitation }: {
  sources: string[];
  pipeline: PipelineEvent[];
  citations: Citation[];
  onOpenCitation: (citation: Citation) => void;
}) {
  const { t } = useLanguage();
  const chunkCount = pipeline
    .filter((event) => event.stage === 'retrieval')
    .reduce((total, event) => total + ((event.data.matches as unknown[] | undefined)?.length ?? 0), 0);

  if (pipeline.length === 0 && sources.length === 0) {
    return null;
  }

  return (
    <div className="mt-4 space-y-3">
      {pipeline.length > 0 && (
        <CollapsibleMetaSection
          badge={fill(t('chat.chunkCount'), { count: String(chunkCount) })}
          icon={<Microscope size={14} />}
          title={t('chat.inspectPipeline')}
        >
          <PipelineTrace events={pipeline} />
        </CollapsibleMetaSection>
      )}

      {citations.length > 0 ? (
        <CollapsibleMetaSection badge={`${citations.length}`} icon={<FileSearch size={14} />} title={t('chat.sources')}>
          <CitationList citations={citations} onOpen={onOpenCitation} />
        </CollapsibleMetaSection>
      ) : sources.length > 0 && (
        <CollapsibleMetaSection
          badge={`${sources.length}`}
          icon={<FileSearch size={14} />}
          title={t('chat.sources')}
        >
          <SourceList sources={sources} pipeline={pipeline} />
        </CollapsibleMetaSection>
      )}
    </div>
  );
}

// Live progress shown while the answer is being generated: one compact line per step, the last few visible
const VISIBLE_STEPS = 3;

function ProcessRow({ item, done }: { item: ProcessItem; done: boolean }) {
  const { t } = useLanguage();
  const [open, setOpen] = useState(false);

  if (item.kind === 'thinking') {
    return (
      <li className="flex items-center gap-2 px-1.5 py-1 text-xs text-zinc-500 dark:text-zinc-400">
        {done ? <Check size={12} className="shrink-0 text-emerald-500" /> : <Loader2 size={12} className="shrink-0 animate-spin text-blue-500" />}
        <span className={done ? '' : 'text-zinc-700 dark:text-zinc-200'}>{item.name}</span>
      </li>
    );
  }

  const { label, icon: Icon } = toolInfo(item.name, t);
  const call = describeToolCall(item.name, t, item.input);
  const title = resultTitle(item);
  const summary = item.done && item.result !== undefined ? summarizeToolCall(item, t) : null;

  return (
    <li>
      <button
        onClick={() => setOpen((o) => !o)}
        disabled={!item.result}
        title={item.input}
        className="flex w-full items-center gap-2 rounded-md px-1.5 py-1 text-left text-xs transition-colors enabled:hover:bg-white disabled:cursor-default dark:enabled:hover:bg-zinc-800/70"
      >
        {done ? <Check size={12} className="shrink-0 text-emerald-500" /> : <Loader2 size={12} className="shrink-0 animate-spin text-amber-500" />}
        <Icon size={12} className="shrink-0 text-zinc-400" />
        <span className="shrink-0 font-medium text-zinc-700 dark:text-zinc-200">{label}</span>
        <span className="min-w-0 truncate text-zinc-500 dark:text-zinc-400">{title ?? call.text}</span>
        {call.tags.map((tag) => (
          <span
            key={tag}
            className="hidden max-w-[9rem] shrink-0 truncate rounded bg-zinc-200/70 px-1.5 text-[10px] text-zinc-500 sm:inline dark:bg-zinc-700/60 dark:text-zinc-300"
          >
            {tag}
          </span>
        ))}
        <span className="ml-auto flex shrink-0 items-center gap-1.5 pl-2 text-[11px] tabular-nums text-zinc-400">
          {summary && (
            <span className={summary.error ? 'text-amber-600 dark:text-amber-400' : ''}>{summary.text}</span>
          )}
          {item.ms !== undefined && <span>· {formatDuration(item.ms)}</span>}
        </span>
      </button>
      {open && item.result && (
        <pre className="mb-1 ml-9 mr-1.5 max-h-40 overflow-auto whitespace-pre-wrap rounded-md border border-zinc-200 bg-white px-2 py-1.5 text-[11px] leading-relaxed text-zinc-600 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-300">
          {item.result}
        </pre>
      )}
    </li>
  );
}

// What happens before the answer arrives: the last VISIBLE_STEPS steps, all of them on demand
// (the finished answer has "Inspect pipeline" instead)
function LiveProgress({ steps }: { steps: Step[] }) {
  const { t } = useLanguage();
  const [expanded, setExpanded] = useState(false);
  const items = getProcessItems(steps);
  const toolCount = items.filter((item) => item.kind === 'tool').length;

  if (items.length === 0) {
    return null;
  }

  const hidden = expanded ? 0 : Math.max(0, items.length - VISIBLE_STEPS);

  return (
    // Fixed width: the bubble would otherwise resize with every new line
    <section className="mb-4 w-[40rem] max-w-full rounded-xl border border-zinc-200 bg-zinc-50/70 dark:border-zinc-700 dark:bg-zinc-900/40">
      <div className="flex items-center gap-2 px-3 py-1.5">
        <Loader2 size={12} className="animate-spin text-zinc-400" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.2em] text-zinc-500 dark:text-zinc-400">{t('chat.process')}</span>
        {toolCount > 0 && (
          <span className="rounded-full border border-zinc-200 bg-white px-2 py-0.5 text-[10px] font-medium text-zinc-500 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-300">
            {plural(t, toolCount, 'chat.toolCalls.one', 'chat.toolCalls.other')}
          </span>
        )}
        {items.length > VISIBLE_STEPS && (
          <button
            onClick={() => setExpanded((e) => !e)}
            className="ml-auto flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
          >
            {expanded ? t('chat.showLess') : fill(t('chat.showAll'), { count: String(items.length) })}
            {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          </button>
        )}
      </div>
      <ol className={`border-t border-zinc-200 px-1.5 py-1 dark:border-zinc-700 ${expanded ? 'max-h-80 overflow-y-auto' : ''}`}>
        {hidden > 0 && (
          <li>
            <button
              onClick={() => setExpanded(true)}
              className="w-full px-1.5 py-0.5 text-left text-[11px] text-zinc-400 hover:text-zinc-600 dark:hover:text-zinc-300"
            >
              {fill(t(hidden > 1 ? 'chat.earlierSteps.other' : 'chat.earlierSteps.one'), { count: String(hidden) })}
            </button>
          </li>
        )}
        {items.slice(hidden).map((item, offset) => {
          const index = hidden + offset;
          // A status step is over once anything follows it
          const done = item.kind === 'thinking' ? item.done || index < items.length - 1 : item.done;
          return <ProcessRow key={index} item={item} done={done} />;
        })}
      </ol>
    </section>
  );
}

type CopyKind = 'answer' | 'sources';

const ACTION_BUTTON = 'rounded-lg p-1.5 text-zinc-400 transition hover:bg-zinc-100 hover:text-zinc-600 disabled:opacity-40 dark:hover:bg-zinc-700 dark:hover:text-zinc-300';

// The row under a finished answer (AID-79): copy (with or without its sources), rate, regenerate, export the chat
function AnswerActions({ hasSources, copied, onCopy, rating, onRate, onRegenerate, retry, onShare }: {
  hasSources: boolean;
  copied: CopyKind | null;
  onCopy: (kind: CopyKind) => void;
  rating?: 1 | -1 | null;
  onRate?: (rating: 1 | -1 | null) => void; // unset: the answer cannot be rated (not saved, or failed)
  onRegenerate?: () => void; // the last answer only
  retry: boolean; // the answer failed: "Retry" instead of "Regenerate"
  onShare: () => void;
}) {
  const { t } = useLanguage();
  const rate = (value: 1 | -1) => onRate?.(rating === value ? null : value);
  return (
    <div role="toolbar" aria-label={t('chat.answerActions')} className="mt-3 flex flex-wrap items-center gap-0.5">
      <button type="button" onClick={() => onCopy('answer')} className={ACTION_BUTTON} title={t('chat.copy')}
              aria-label={t('chat.copy')}>
        {copied === 'answer' ? <Check size={14} className="text-green-500" /> : <Copy size={14} />}
      </button>
      {hasSources && (
        <button type="button" onClick={() => onCopy('sources')} className={ACTION_BUTTON}
                title={t('chat.copyWithSources')} aria-label={t('chat.copyWithSources')}>
          {copied === 'sources' ? <Check size={14} className="text-green-500" /> : <ClipboardList size={14} />}
        </button>
      )}
      {onRate && (
        <>
          <button type="button" onClick={() => rate(1)} aria-pressed={rating === 1} title={t('chat.rateUp')}
                  aria-label={t('chat.rateUp')}
                  className={`${ACTION_BUTTON} ${rating === 1 ? 'text-green-600 dark:text-green-400' : ''}`}>
            <ThumbsUp size={14} fill={rating === 1 ? 'currentColor' : 'none'} />
          </button>
          <button type="button" onClick={() => rate(-1)} aria-pressed={rating === -1} title={t('chat.rateDown')}
                  aria-label={t('chat.rateDown')}
                  className={`${ACTION_BUTTON} ${rating === -1 ? 'text-red-600 dark:text-red-400' : ''}`}>
            <ThumbsDown size={14} fill={rating === -1 ? 'currentColor' : 'none'} />
          </button>
        </>
      )}
      {onRegenerate && (
        retry ? (
          <button type="button" onClick={onRegenerate}
                  className="ml-1 flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-zinc-700 hover:bg-zinc-100 dark:text-zinc-200 dark:hover:bg-zinc-700">
            <RefreshCw size={12} />
            {t('chat.retry')}
          </button>
        ) : (
          <button type="button" onClick={onRegenerate} className={ACTION_BUTTON} title={t('chat.regenerate')}
                  aria-label={t('chat.regenerate')}>
            <RefreshCw size={14} />
          </button>
        )
      )}
      <button type="button" onClick={onShare} className={ACTION_BUTTON} title={t('chat.share')}
              aria-label={t('chat.share')}>
        <Download size={14} />
      </button>
    </div>
  );
}

function AssistantBubble({
  message,
  isStreaming,
  onCopy,
  copied,
  onRate,
  onRegenerate,
  onShare,
  onAnswer,
  onPin,
  awaitingPin,
  reply,
}: {
  message: Message;
  isStreaming: boolean;
  onCopy: (text: string, kind: CopyKind) => void;
  copied: CopyKind | null;
  onRate?: (rating: 1 | -1 | null) => void;
  onRegenerate?: () => void;
  onShare: () => void;
  onAnswer?: (reply: string) => void; // set on the last answer only: older questions have been answered
  onPin?: () => void;
  awaitingPin?: boolean;
  reply?: string; // the user's reply to this message's question card, once given
}) {
  const { t } = useLanguage();
  const { body, sources } = parseAssistantContent(message.content);
  const hasBody = Boolean(body.trim());
  const citations = getCitations(message.pipeline ?? []);
  const card = cardOf(message);
  // The source panel: opened by a citation number, or by a flag, then with the flagged claim on top
  const [openSource, setOpenSource] = useState<{ citation: Citation; claim?: ClaimFlag } | null>(null);
  const setOpenCitation = (citation: Citation) => setOpenSource({ citation });
  const openFlag = (flag: ClaimFlag) =>
    setOpenSource({ citation: claimSources(flag, citations, t('claim.panelTitle')), claim: flag });
  // Answer still being generated on the server (the user left and came back): refreshed by polling
  const inBackground = !isStreaming && isGenerating(message.status);
  // Agent answers saved mid-run: their trace already holds the tool calls made so far
  const steps = inBackground ? stepsFromTrace(message.pipeline ?? []) : message.steps ?? [];
  const showProgress = (isStreaming || inBackground) && !hasBody && steps.length > 0;
  // A check run again from the retry button (#139): its result stands in for the failed one until the chat is
  // loaded again, which brings the saved result
  const [retried, setRetried] = useState<ClaimCheck | null>(null);
  const [retrying, setRetrying] = useState(false);
  const claimCheck = retried ?? getClaimCheck(message.pipeline ?? []);
  const canRetry = claimCheck?.status === 'failed' && Boolean(claimCheck.retry) && claimCheck.message_id != null;
  const retryCheck = async () => {
    if (!canRetry) return;
    setRetrying(true);
    try {
      const response = await authFetch(`/api/chat/messages/${claimCheck.message_id}/claim-check`, { method: 'POST' });
      // A retry the server refused or dropped is no result: the answer stays as it was, to be retried again
      if (response.ok) setRetried((await response.json()) as ClaimCheck);
    } catch (error) {
      console.error('Could not run the claim check again', error);
    } finally {
      setRetrying(false);
    }
  };
  const checking = retrying
    || (hasBody && !claimCheck && (inBackground || (isStreaming && startedChecking(message.steps))));
  // A question card replaces the text of its questions once the answer is done (the text is the same questions)
  const showCard = card !== null && !isStreaming && !inBackground;

  return (
    <div className="relative max-w-[85%] rounded-2xl border border-zinc-200 bg-white px-5 py-3 shadow-sm dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-100">
      <div className="mb-3 flex items-center justify-between gap-3">
        <p className="text-xs font-bold uppercase tracking-wider opacity-70">Pyrmit</p>
      </div>

      {showProgress && <LiveProgress steps={steps} />}
      {!checking && inBackground && hasBody && (
        <div className="mb-2 flex items-center gap-2 text-xs text-zinc-500 dark:text-zinc-400">
          <Loader2 size={12} className="animate-spin" />
          {t('chat.stillGenerating')}
        </div>
      )}

      {showCard ? (
        <QuestionCard questions={card.questions} offerPin={card.offerPin} onAnswer={onAnswer} onPin={onPin}
                      awaitingPin={awaitingPin} reply={reply} />
      ) : hasBody ? (
        <div className="text-sm leading-relaxed prose prose-sm dark:prose-invert max-w-none">
          <div className="prose prose-sm max-w-none dark:prose-invert">
            <CitedMarkdown body={body} citations={citations} onOpen={setOpenCitation} flags={claimFlags(claimCheck)}
                           onOpenFlag={openFlag} />
          </div>
          {checking && (
            // Discreet and pulsing, no spinner: the check runs beside whatever the reader does next (#137)
            <p role="status" className="mt-2 animate-pulse text-xs text-zinc-400 dark:text-zinc-500">
              {t('chat.checkingClaims')}
            </p>
          )}
          {claimCheck?.status === 'failed' && !retrying && (
            <p className="mt-2 text-xs">
              <span className="text-zinc-500 dark:text-zinc-400">{t('chat.claimsNotChecked')}</span>
              {canRetry && (
                <button type="button" onClick={() => void retryCheck()}
                        className="ml-2 font-medium text-zinc-700 underline underline-offset-2 hover:text-zinc-900 dark:text-zinc-200 dark:hover:text-white">
                  {t('chat.retryCheck')}
                </button>
              )}
            </p>
          )}
        </div>
      ) : (isStreaming || inBackground) && !showProgress && (
        // Before the first step arrives (the progress panel shows the rest)
        <div className="flex items-center gap-2 text-sm text-zinc-500 dark:text-zinc-400">
          <Loader2 size={14} className="animate-spin" />
          {inBackground ? t('chat.stillGenerating') : t('chat.starting')}
        </div>
      )}

      {message.status === 'stopped' && (
        <p className="mt-2 text-xs italic text-zinc-500 dark:text-zinc-400">{t('chat.stopped')}</p>
      )}

      {!isStreaming && !inBackground && (
        <AnswerDetails
          sources={sources}
          pipeline={message.pipeline ?? []}
          citations={citations}
          onOpenCitation={setOpenCitation}
        />
      )}
      {!isStreaming && !inBackground && (message.content || onRegenerate) && (
        <AnswerActions
          hasSources={sources.length > 0 || citations.length > 0}
          copied={copied}
          onCopy={(kind) => onCopy(answerMarkdown(message.content, citations, kind === 'sources', t('chat.sources')), kind)}
          rating={message.rating}
          onRate={onRate}
          onRegenerate={onRegenerate}
          retry={message.status === 'error'}
          onShare={onShare}
        />
      )}
      {openSource && (
        <SourceViewer citation={openSource.citation} claim={openSource.claim} onClose={() => setOpenSource(null)}
                      supporting={supportingSentences(claimCheck)} />
      )}
    </div>
  );
}

// An element that handles Enter itself: a text field or a button
function takesEnter(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(target.tagName);
}

/**
 * The top of the map's place sheet while the agent's question card waits for a pin (#151): the place the pin will
 * answer with (`place`, null before a pin is placed) and Confirm, enabled by `canConfirm`.
 */
function PinConfirmBar({ place, canConfirm, onConfirm }: {
  place: string | null; canConfirm: boolean; onConfirm: () => void;
}) {
  const { t } = useLanguage();
  return (
    <div role="group" aria-label={t('chat.pinBar')} className="space-y-2">
      <p className="truncate text-[12px] text-zinc-500 dark:text-zinc-400">
        {place ? (
          <>
            {t('chat.pinBar')}:{' '}
            <span className="font-semibold text-zinc-900 dark:text-zinc-50">{place}</span>
          </>
        ) : t('place.clickToPin')}
      </p>
      <button
        type="button"
        onClick={onConfirm}
        disabled={!canConfirm}
        className="flex h-10 w-full items-center justify-center gap-1.5 rounded-xl bg-blue-500 text-[15px] font-semibold text-white transition duration-100 hover:bg-blue-600 active:scale-[0.98] disabled:cursor-not-allowed disabled:bg-zinc-200 disabled:text-zinc-400 dark:disabled:bg-zinc-700 dark:disabled:text-zinc-500"
      >
        <Check size={17} strokeWidth={2.5} aria-hidden />
        {t('chat.confirmPin')}
      </button>
    </div>
  );
}

export default function Chat({ sessionId, onSessionCreated, user }: ChatProps) {
  const { t } = useLanguage();
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState<{ index: number; kind: CopyKind } | null>(null);
  // The answer whose stop was asked: its Stop button waits for the answer to end (AID-79)
  const [stoppingId, setStoppingId] = useState<number | null>(null);
  const [mapOpen, setMapOpen] = useState(false);
  // The chat's pinned place: the pin and, once looked up, its label (kept apart so a label never moves the pin)
  const [pin, setPin] = useState<Pin | null>(null);
  const [pinLabel, setPinLabel] = useState<string | null>(null);
  // "Pin it on the map" was clicked: the pin set after it (not the one already there) answers the agent's question,
  // once the user confirms it (#151); `placed` once such a pin is on the map
  const [awaitingPin, setAwaitingPin] = useState<{ placed: boolean } | null>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const pendingSessionIdRef = useRef<string | null>(null);
  // Session we just created ourselves: its messages are already in state (with
  // live-only pipeline data), so the history refetch must not overwrite them.
  const createdSessionIdRef = useRef<string | null>(null);
  // The in-flight stream and the session it belongs to: opening another chat aborts the local stream only;
  // the server keeps generating and saving the answer in the history.
  const abortRef = useRef<AbortController | null>(null);
  // Every stream still open: the latest one (abortRef) and the earlier ones whose answers are still being checked
  const streamsRef = useRef(new Set<AbortController>());
  const streamSessionRef = useRef<string | null>(null);
  const sessionIdRef = useRef<string | null>(sessionId);
  sessionIdRef.current = sessionId;

  // Whether new content scrolls the conversation down: while the reader is at its end, not once they scroll up
  const followRef = useRef(true);

  const onConversationScroll = (event: UIEvent<HTMLDivElement>) => {
    const { scrollTop, scrollHeight, clientHeight } = event.currentTarget;
    followRef.current = scrollHeight - scrollTop - clientHeight <= FOLLOW_THRESHOLD_PX;
  };

  // The conversation at its latest message, at once (ADR-0016)
  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'auto' });
  };

  // From now on new content scrolls the conversation down, whatever the reader had scrolled to
  const followLatest = () => {
    followRef.current = true;
  };

  useEffect(() => {
    if (followRef.current) scrollToBottom();
  }, [messages]);

  const clearPin = () => {
    setPin(null);
    setPinLabel(null);
  };

  const movePin = (next: Pin) => {
    setPin(next);
    setPinLabel(null);
    setAwaitingPin((waiting) => waiting && { placed: true });
  };

  // Closing the map ends the wait for a pin: nothing is sent, the pin stays
  const closeMap = () => {
    setMapOpen(false);
    setAwaitingPin(null);
  };

  const loadHistory = (id: string, showLoading: boolean) => {
    if (showLoading) setLoading(true);
    authFetch(`/api/sessions/${id}`)
      .then((res) => res.json())
      .then((data: Message[]) => {
        if (sessionIdRef.current !== id) return; // the user moved to another chat meanwhile
        setMessages(data.map((msg) => ({ ...msg, pipeline: msg.trace ?? undefined })));
        if (showLoading) {
          // Opening a chat brings back the place its latest answer was about (ADR-0004)
          const place = placeFromHistory(data.map((msg) => msg.trace));
          setPin(place ? { lat: place.lat, lon: place.lon } : null);
          setPinLabel(place?.label ?? null);
        }
      })
      .catch((err) => console.error('Failed to fetch history', err))
      .finally(() => {
        if (showLoading) setLoading(false);
      });
  };

  useEffect(() => {
    followLatest();
    setAwaitingPin(null); // a pin waits to answer its own chat's card only
    if (streamsRef.current.size > 0 && sessionId !== streamSessionRef.current) {
      streamsRef.current.forEach((controller) => controller.abort());
      streamsRef.current.clear();
      abortRef.current = null;
    }
    if (sessionId && sessionId === createdSessionIdRef.current) {
      createdSessionIdRef.current = null;
      return;
    }
    if (sessionId) {
      loadHistory(sessionId, true);
    } else {
      setMessages([]);
      setPin(null); // a new chat has no place yet
      setPinLabel(null);
    }
     
  }, [sessionId]);

  // An answer generated in the background (the user left during streaming): refresh until it is finished
  const hasBackgroundAnswer = messages.some((msg) => isGenerating(msg.status));
  // An answer whose text is still being written here, and any answer this page still receives (written or checked)
  const writing = messages.some((msg) => msg.live === 'writing');
  const receiving = messages.some((msg) => msg.live !== undefined);
  // One answer written at a time: the next question can be typed, but not sent, while an answer's text streams, or
  // while an answer the user left and came back to is not finished. An answer whose text is finished and whose
  // claims are being checked here holds nothing back (#137): its stream goes on beside the next answer's.
  const busy = loading || writing || hasBackgroundAnswer;
  useEffect(() => {
    // Reloading the chat would replace the answers still being received
    if (receiving || !sessionId || !hasBackgroundAnswer) return;
    const timer = setTimeout(() => loadHistory(sessionId, false), 2000);
    return () => clearTimeout(timer);
     
  }, [messages, receiving, sessionId, hasBackgroundAnswer]);

  const handleCopy = async (text: string, index: number, kind: CopyKind) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied({ index, kind });
      setTimeout(() => setCopied(null), 2000);
    } catch (err) {
      console.error('Failed to copy', err);
    }
  };

  // The answer being generated, which the Stop button stops: the one streaming here, else one the server is still
  // generating after the user came back
  const generating = messages.find((msg) => msg.live === 'writing') ?? messages.find((msg) => isGenerating(msg.status));
  useEffect(() => {
    if (!generating) setStoppingId(null);
  }, [generating]);

  const stopAnswer = async (id: number) => {
    setStoppingId(id);
    try {
      // The stream then ends with "stopped" (or the polled history brings the status): nothing more to do here
      const response = await authFetch(`/api/chat/messages/${id}/stop`, { method: 'POST' });
      if (!response.ok) setStoppingId(null);
    } catch (error) {
      console.error('Could not stop the answer', error);
      setStoppingId(null);
    }
  };

  // Thumbs up or down, or none: shown at once, put back if the server refused it
  const rateAnswer = async (index: number, id: number, rating: 1 | -1 | null) => {
    const before = messages[index]?.rating ?? null;
    const setRating = (value: 1 | -1 | null) =>
      setMessages((prev) => prev.map((msg) => (msg.id === id ? { ...msg, rating: value } : msg)));
    setRating(rating);
    try {
      const response = await authFetch(`/api/chat/messages/${id}/rating`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ rating }),
      });
      if (!response.ok) setRating(before);
    } catch (error) {
      console.error('Could not rate the answer', error);
      setRating(before);
    }
  };

  // The whole conversation as a Markdown file, with each answer's sources: no link to it is ever made public
  const exportConversation = () => {
    const text = conversationMarkdown(
      messages.map((msg) => ({ role: msg.role, content: msg.content, citations: getCitations(msg.pipeline ?? []),
                               stopped: msg.status === 'stopped' })),
      { title: t('chat.export.title'), you: t('chat.export.you'), assistant: 'Pyrmit', sources: t('chat.sources'),
        stopped: t('chat.stopped') },
    );
    downloadMarkdown(`pyrmit-chat-${new Date().toISOString().slice(0, 10)}.md`, text);
  };

  const sendMessage = async (e: FormEvent) => {
    e.preventDefault();
    // Typed below an open question card, the message answers it: the agent must not ask the same again
    const last = messages.at(-1);
    await send(input, last?.role === 'assistant' && cardOf(last) !== null);
  };

  // The pin placed after "Pin it on the map" goes back to the agent as the answer once the user confirms it, named
  // by its place, or by its point until (or unless) the place is looked up. A pin confirmed while an answer is on its
  // way would be lost, so Confirm waits for it.
  const pinnedPlace = pin ? pinLabel ?? pointLabel(pin) : null;
  const canConfirmPin = awaitingPin?.placed === true && pinnedPlace !== null && !busy;
  const confirmPin = () => {
    if (!canConfirmPin || pinnedPlace === null) return;
    void send(fill(t('chat.pinnedMessage'), { place: pinnedPlace }), true);
  };
  const confirmPinRef = useRef(confirmPin);
  confirmPinRef.current = confirmPin;
  // Enter confirms the pin, unless the focus is on something that takes Enter itself
  useEffect(() => {
    if (!canConfirmPin) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Enter' || event.isComposing || takesEnter(event.target)) return;
      event.preventDefault();
      confirmPinRef.current();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [canConfirmPin]);

  // `answer`: the message answers the agent's question card (from the card, the chat input, or a pin from its button).
  // `again` (AID-79): ask the last question again in place of the last answer, "regenerate" when that answer was
  // saved (the server replaces it), "resend" when the server refused the question and saved nothing.
  const send = async (text: string, answer = false, again?: 'regenerate' | 'resend') => {
    const trimmedInput = text.trim();
    if (!trimmedInput || busy) return;
    if (answer) setAwaitingPin(null); // the card is answered: no pin waits to answer it any more

    followLatest();
    const newHistory = again ? messages.slice(0, -1) : [...messages, { role: 'user', content: trimmedInput }];
    const placeholder: Message = { role: 'assistant', content: '', steps: [], live: 'writing' };
    // Where this answer sits in the conversation: its stream writes there, also once a later answer follows it
    const at = newHistory.length;
    setMessages([...newHistory, placeholder]);
    if (!again) setInput('');
    setLoading(true);
    pendingSessionIdRef.current = null;
    const controller = new AbortController();
    abortRef.current = controller;
    streamsRef.current.add(controller);
    // This stream's own answer, wherever the conversation has got to; nothing once the chat was replaced
    const updateLast = (updater: (msg: Message) => Message) => {
      setMessages((prev) => {
        if (!prev[at]?.live) {
          return prev;
        }
        const updated = [...prev];
        updated[at] = updater(prev[at]);
        return updated;
      });
    };
    streamSessionRef.current = sessionId;
    let announced = false;
    let gotDone = false;
    let stalled = false;
    // The server refused the question before answering (no API key...): nothing was saved, so nothing to reload
    let refused = false;
    let watchdog: ReturnType<typeof setInterval> | undefined;
    // A new chat shows up in the sidebar as soon as the server created it, not only at the end
    const announceSession = (createdSessionId: string | null | undefined) => {
      if (sessionId || announced || !createdSessionId) return;
      announced = true;
      streamSessionRef.current = createdSessionId;
      createdSessionIdRef.current = createdSessionId;
      onSessionCreated(createdSessionId);
    };

    try {
      const res = await authFetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: newHistory, session_id: sessionId,
                               place: pin ? { ...pin, label: pinLabel } : null,
                               ...(answer ? { answer_to_question: true } : {}),
                               ...(again === 'regenerate' ? { regenerate: true } : {}) }),
        signal: controller.signal,
      });

      if (!res.ok) {
        refused = true;
        // The server says why (no API key, a bad pin...): show its words, not just the status
        const detail = await res.json().then((body) => body?.detail, () => null);
        throw new Error(typeof detail === 'string' ? detail : `Request failed: ${res.status}`);
      }
      if (!res.body) throw new Error('No response body');

      setLoading(false);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      const handleStreamEvent = (event: StreamEvent) => {
        switch (event.type) {
          case 'message_ids':
            // The saved answer's id: Stop and the rating buttons name it
            updateLast((msg) => ({ ...msg, id: event.assistant_message_id ?? msg.id }));
            break;

          case 'stopped':
            gotDone = true;
            updateLast((msg) => ({ ...msg, status: 'stopped', steps: (msg.steps ?? []).map((s) => ({ ...s, done: true })) }));
            break;

          case 'thinking':
            updateLast((msg) => ({
              ...msg,
              // The text is finished once the check starts: the next question can be sent from here on
              live: event.label === CHECKING_LABEL ? 'checking' : msg.live,
              steps: [...(msg.steps ?? []), { type: 'thinking', label: event.label, done: false }],
            }));
            break;

          case 'tool_call':
            updateLast((msg) => ({
              ...msg,
              steps: [
                ...(msg.steps ?? []).map((s) =>
                  s.type === 'thinking' && !s.done ? { ...s, done: true } : s
                ),
                { type: 'tool_call', name: event.name, input: event.input, done: false },
              ],
            }));
            break;

          case 'tool_result':
            updateLast((msg) => {
              // Results of parallel calls arrive in call order: close the oldest open call of that tool
              const steps = msg.steps ?? [];
              const open = steps.findIndex((s) => s.type === 'tool_call' && s.name === event.name && !s.done);
              return {
                ...msg,
                steps: [
                  ...steps.map((s, i) => (i === open ? { ...s, done: true } : s)),
                  {
                    type: 'tool_result', name: event.name, result: event.result,
                    chunks: event.chunks, ms: event.ms, done: true,
                  },
                ],
              };
            });
            break;

          case 'pipeline':
            if (event.stage && event.data) {
              const pipelineEvent: PipelineEvent = { stage: event.stage, data: event.data };
              updateLast((msg) => ({
                ...msg,
                pipeline: [...(msg.pipeline ?? []), pipelineEvent],
              }));
            }
            break;

          case 'response.output_text.delta':
            if (event.delta) {
              updateLast((msg) => ({
                ...msg,
                steps: (msg.steps ?? []).map((s) => ({ ...s, done: true })),
                content: msg.content + event.delta,
              }));
            }
            break;

          case 'token':
            if (event.token) {
              updateLast((msg) => ({
                ...msg,
                steps: (msg.steps ?? []).map((s) => ({ ...s, done: true })),
                content: msg.content + event.token,
              }));
            }
            break;

          case 'response.completed':
            updateLast((msg) => ({
              ...msg,
              steps: (msg.steps ?? []).map((s) => ({ ...s, done: true })),
            }));
            break;

          case 'session_id':
            pendingSessionIdRef.current = event.session_id ?? null;
            announceSession(event.session_id);
            break;

          case 'done':
            gotDone = true;
            announceSession(event.session_id ?? pendingSessionIdRef.current);
            pendingSessionIdRef.current = null;
            break;

          case 'error':
            console.error('Stream error:', event.message);
            updateLast((msg) => ({
              ...msg,
              content: msg.content || fill(t('chat.streamError'), { message: String(event.message) }),
              status: 'error',
            }));
            break;
        }
      };

      // The server sends a keep-alive every 10 s: silence means the connection died without closing (a proxy
      // timeout), and the reader would wait forever
      let lastData = Date.now();
      watchdog = setInterval(() => {
        if (Date.now() - lastData > STREAM_STALL_MS) {
          stalled = true;
          controller.abort();
        }
      }, 5000);

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        lastData = Date.now();

        buffer += decoder.decode(value, { stream: true });
        const parsed = extractSseEvents(buffer);
        buffer = parsed.remainder;

        for (const event of parsed.events) {
          handleStreamEvent(event);
        }
      }

      buffer += decoder.decode();
      const finalParsed = extractSseEvents(buffer);
      for (const event of finalParsed.events) {
        handleStreamEvent(event);
      }
    } catch (error) {
      // Aborted because the user opened another chat: the server finishes the answer in the history
      if (controller.signal.aborted && !stalled) return;
      console.error('Error sending message:', error);
      // The server keeps generating once it has the session: show the saved answer instead. Before that, the reply
      // says what went wrong rather than vanishing with no word
      if (refused || !streamSessionRef.current) {
        const message = error instanceof Error ? error.message : String(error);
        updateLast((msg) => ({ ...msg, content: fill(t('chat.streamError'), { message }), status: 'error' }));
      }
    } finally {
      clearInterval(watchdog);
      streamsRef.current.delete(controller);
      if (abortRef.current === controller) {
        abortRef.current = null;
        setLoading(false);
      }
      pendingSessionIdRef.current = null;
      // Stream cut before "done": the server goes on, so the saved message is polled until it is finished. The
      // session is reloaded at once, unless another answer is still being received here: the reload would replace
      // it, so this answer waits as a background one until that stream has ended.
      const streamedSession = streamSessionRef.current;
      const cut = !refused && !gotDone && streamedSession !== null && sessionIdRef.current === streamedSession
        && (stalled || !controller.signal.aborted);
      updateLast((msg) => ({ ...msg, live: undefined,
                             ...(cut && streamsRef.current.size > 0 ? { status: 'streaming' } : {}) }));
      if (cut && streamsRef.current.size === 0) {
        loadHistory(streamedSession, false);
      }
    }
  };
  const lastIdx = messages.length - 1;

  return (
    <div className="flex h-full w-full">
    <div className="flex flex-col h-full flex-1 min-w-0 relative">
      <div role="region" aria-label={t('chat.conversation')} onScroll={onConversationScroll} className="flex-1 overflow-y-auto">
        <div className="max-w-3xl mx-auto p-4 space-y-6 pb-32 pt-10">
          {messages.length === 0 && (
            <div className="flex flex-col items-center justify-center text-center p-8 mt-20">
              <div className="opacity-50 flex flex-col items-center mb-6">
                <div className="w-24 h-24 relative rounded-full overflow-hidden mb-4 shadow-sm">
                  <Image src="/pyrmit_middle.jpg" alt={t('chat.logoAlt')} fill sizes="96px" className="object-cover" />
                </div>
                <h2 className="text-2xl font-bold mb-2">Pyrmit Agent</h2>
                <p className="max-w-md">{t('chat.intro')}</p>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 w-full max-w-lg">
                {EXAMPLE_PROMPTS.map((prompt, i) => (
                  <button
                    key={i}
                    onClick={() => setInput(t(prompt))}
                    className="text-left px-4 py-3 text-sm rounded-xl border border-zinc-200 dark:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
                  >
                    {t(prompt)}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((msg, i) => (
            <div
              key={msg.id ?? `${msg.role}-${msg.created_at ?? i}`}
              className={`group flex items-start gap-3 ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}
            >
              {msg.role !== 'user' && (
                <div className="w-8 h-8 relative rounded-full overflow-hidden flex-shrink-0 mt-1 border border-zinc-200 dark:border-zinc-700">
                  <Image src="/pyrmit_middle.jpg" alt="Pyrmit" fill sizes="36px" className="object-cover" />
                </div>
              )}

              {msg.role === 'user' ? (
                <div className="relative max-w-[85%] rounded-2xl px-5 py-3 shadow-sm bg-blue-600 text-white">
                  <div className="text-sm leading-relaxed whitespace-pre-wrap">{msg.content}</div>
                </div>
              ) : (
                <AssistantBubble
                  copied={copied?.index === i ? copied.kind : null}
                  isStreaming={msg.live !== undefined}
                  message={msg}
                  onCopy={(text, kind) => handleCopy(text, i, kind)}
                  onRate={msg.id !== undefined && msg.status !== 'error'
                    ? (rating) => void rateAnswer(i, msg.id!, rating) : undefined}
                  onRegenerate={i === lastIdx && !busy && messages[i - 1]?.role === 'user'
                    ? () => void send(messages[i - 1].content, false, msg.id === undefined ? 'resend' : 'regenerate')
                    : undefined}
                  onShare={exportConversation}
                  onAnswer={i === lastIdx && !loading ? (answer) => void send(answer, true) : undefined}
                  reply={messages[i + 1]?.role === 'user' ? messages[i + 1].content : undefined}
                  onPin={() => { setMapOpen(true); setAwaitingPin({ placed: false }); }}
                  awaitingPin={awaitingPin !== null && i === lastIdx}
                />
              )}

              {msg.role === 'user' && (
                <div className="w-8 h-8 rounded-full bg-blue-100 dark:bg-blue-900 flex items-center justify-center text-blue-600 dark:text-blue-300 font-bold text-xs flex-shrink-0 mt-1">
                  {user?.name?.charAt(0).toUpperCase() || 'U'}
                </div>
              )}
            </div>
          ))}

          <div ref={messagesEndRef} />
        </div>
      </div>

      {/* Input */}
      <div className="absolute bottom-0 left-0 w-full bg-gradient-to-t from-white via-white to-transparent dark:from-zinc-900 dark:via-zinc-900 pt-10 pb-6 px-4">
        <div className="max-w-3xl mx-auto">
          {pin && (
            <div className="mb-2">
              <PlaceChip place={{ ...pin, label: pinLabel }} onOpen={() => setMapOpen(true)}
                         onClear={clearPin} />
            </div>
          )}
          <form onSubmit={sendMessage} aria-busy={busy} className="relative shadow-lg rounded-xl">
            <button
              type="button"
              onClick={() => (mapOpen ? closeMap() : setMapOpen(true))}
              aria-label={mapOpen ? t('chat.hideMap') : t('chat.openMap')}
              aria-pressed={mapOpen}
              className={`absolute left-2 top-2 bottom-2 px-2.5 rounded-lg transition-transform duration-100 active:scale-95 flex items-center justify-center ${mapOpen ? 'bg-blue-50 text-blue-600 dark:bg-blue-950/60 dark:text-blue-300' : 'text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-700'}`}
            >
              <MapPin size={18} />
            </button>
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={t('chat.placeholder')}
              className="w-full p-4 pl-14 pr-24 rounded-xl border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-800 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent transition-all"
            />
            {generating ? (
              // While an answer is generated: Stop in place of Send (the answer's id comes with its first event)
              <button
                type="button"
                onClick={() => generating.id !== undefined && void stopAnswer(generating.id)}
                disabled={generating.id === undefined || stoppingId === generating.id}
                className="absolute right-2 top-2 bottom-2 px-4 bg-zinc-800 text-white font-medium rounded-lg hover:bg-zinc-900 disabled:bg-zinc-400 dark:bg-zinc-200 dark:text-zinc-900 dark:hover:bg-white dark:disabled:bg-zinc-600 disabled:cursor-not-allowed transition-colors flex items-center justify-center gap-2"
              >
                {stoppingId === generating.id
                  ? <Loader2 size={14} className="animate-spin" />
                  : <Square size={12} fill="currentColor" />}
                {t('chat.stop')}
              </button>
            ) : (
              <button
                type="submit"
                disabled={busy || !input.trim()}
                className="absolute right-2 top-2 bottom-2 px-4 bg-blue-600 text-white font-medium rounded-lg hover:bg-blue-700 disabled:bg-zinc-300 dark:disabled:bg-zinc-700 disabled:cursor-not-allowed transition-colors flex items-center justify-center gap-2"
              >
                {busy && <Loader2 size={14} className="animate-spin" />}
                {t('chat.send')}
              </button>
            )}
          </form>
          <p className="text-center text-xs text-zinc-400 dark:text-zinc-500 mt-3">
            {t('chat.disclaimer')}
          </p>
        </div>
      </div>
    </div>
    {mapOpen && (
      <PlacePanel pin={pin} onPinChange={movePin} onClose={closeMap}
                  onProfile={(profile) => setPinLabel(placeLabel(profile))}
                  action={awaitingPin && (
                    <PinConfirmBar place={awaitingPin.placed ? pinnedPlace : null} canConfirm={canConfirmPin}
                                   onConfirm={confirmPin} />
                  )} />
    )}
    </div>
  );
}
