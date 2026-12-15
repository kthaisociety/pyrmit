'use client';

import { useState, useEffect, useLayoutEffect, CSSProperties, FormEvent, UIEvent, useRef } from 'react';
import {
  ArrowUp, Check, ChevronDown, ClipboardList, Copy, Download, FileText, Loader2, MapPin, Microscope, RefreshCw, Square,
  ThumbsDown, ThumbsUp,
} from 'lucide-react';
import { authFetch } from '@/lib/auth';
import { answerMarkdown, conversationMarkdown, downloadMarkdown, parseAssistantContent } from '@/lib/chatMarkdown';
import { fill, type Translate, useLanguage } from '@/lib/i18n';
import type { MessageKey } from '@/lib/messages';
import ChunkCard from '@/components/ChunkCard';
import PipelineTrace, { type PipelineEvent, type RetrievedChunk } from '@/components/PipelineTrace';
import StartScreen from '@/components/StartScreen';
import WorkLog, { plural, stepsFromTrace, type Step } from '@/components/WorkLog';
import QuestionCard, { getQuestionCard } from '@/components/QuestionCard';
import SourceViewer, { type Citation } from '@/components/SourceViewer';
import CitedMarkdown, { type ClaimFlag } from '@/components/CitedMarkdown';
import PlaceChip from '@/components/place/PlaceChip';
import PlacePanel from '@/components/place/PlacePanel';
import { placeFromHistory, placeLabel, pointLabel, type Pin, type PinnedPlace } from '@/lib/place';

interface Message {
  id?: number;
  role: string;
  content: string;
  session_id?: string;
  created_at?: string;
  steps?: Step[];
  pipeline?: PipelineEvent[];
  trace?: PipelineEvent[] | null; // saved pipeline events, from the history endpoint
  // Assistant messages: "streaming" | "stopping" | "stopped" | "done" | "error"
  status?: string | null;
  rating?: 1 | -1 | null; // the user's thumbs up or down (AID-79)
  // An answer this page is receiving over its own stream (#137): "writing" until its text is finished, then
  // "checking" while its claims are checked; unset once the stream has ended. Never sent by the server.
  live?: 'writing' | 'checking';
  startedAt?: number; // when the question was sent from this page
  workMs?: number; // from then until the answer's text started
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

const FIELD_MAX_PX = 200; // the message box's text grows to about eight lines, then scrolls
const STREAM_STALL_MS = 45_000; // no bytes for this long (keep-alives every 10 s) = dead connection
const FOLLOW_THRESHOLD_PX = 80; // this close to the end of the conversation counts as at the bottom

interface ChatProps {
  sessionId: string | null;
  onSessionCreated: (newSessionId: string) => void;
  onAsked?: () => void; // a question was sent in a chat of the history: that chat was last written in now
  onTitled?: () => void; // the server named a new chat after its first answer (AID-122)
}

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

const TABLE_LABELS: Record<string, MessageKey> = {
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
                  ? 'border-brand-ink bg-brand-tint text-brand-ink'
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
    <div>
      {citations.map((citation) => (
        <button
          key={citation.n}
          onClick={() => onOpen(citation)}
          style={{ '--i': citation.n - 1 } as CSSProperties}
          className="ui-fade flex w-full items-center gap-2.5 rounded-[10px] px-2.5 py-2 text-left text-[13px] text-zinc-700 hover:bg-zinc-900/5 dark:text-zinc-200 dark:hover:bg-white/10"
        >
          <span className="grid h-5 min-w-5 place-items-center rounded-md bg-brand-tint px-1 text-[11px] font-semibold text-brand-ink">
            {citation.n}
          </span>
          <span className="min-w-0 flex-1">{citation.label}</span>
          <span className="text-zinc-500 dark:text-zinc-400">
            {plural(t, citation.chunks.length, 'chat.passages.one', 'chat.passages.other')}
          </span>
        </button>
      ))}
    </div>
  );
}

// Under a finished answer: its sources and the pipeline inspector as two pills. Opening one closes the other
function AnswerDetails({ sources, pipeline, citations, onOpenCitation }: {
  sources: string[];
  pipeline: PipelineEvent[];
  citations: Citation[];
  onOpenCitation: (citation: Citation) => void;
}) {
  const { t } = useLanguage();
  const [open, setOpen] = useState<'sources' | 'pipeline' | null>(null);
  const chunkCount = pipeline
    .filter((event) => event.stage === 'retrieval')
    .reduce((total, event) => total + ((event.data.matches as unknown[] | undefined)?.length ?? 0), 0);
  const sourceCount = citations.length > 0 ? citations.length : sources.length;

  if (pipeline.length === 0 && sourceCount === 0) {
    return null;
  }

  const pill = (key: 'sources' | 'pipeline', icon: typeof FileText, title: string, badge: string) => {
    const Icon = icon;
    return (
      <button
        type="button"
        aria-expanded={open === key}
        onClick={() => setOpen(open === key ? null : key)}
        className="ui-pill inline-flex h-[34px] items-center gap-2 rounded-[11px] px-3 text-[13px] font-medium"
      >
        <Icon size={15} className="text-zinc-500 dark:text-zinc-400" />
        {title}
        <span className="font-normal text-zinc-500 dark:text-zinc-400">{badge}</span>
        <ChevronDown size={14} className={`text-zinc-400 transition-transform duration-300 ${open === key ? 'rotate-180' : ''}`} />
      </button>
    );
  };

  return (
    <div className="mt-4">
      <div className="flex flex-wrap gap-2">
        {sourceCount > 0 && pill('sources', FileText, t('chat.sources'), String(sourceCount))}
        {pipeline.length > 0
          && pill('pipeline', Microscope, t('chat.inspectPipeline'), fill(t('chat.chunkCount'), { count: String(chunkCount) }))}
      </div>
      {open === 'sources' && (
        <div className="ui-fade mt-2.5 rounded-[14px] border border-zinc-200 p-1 dark:border-zinc-700">
          {citations.length > 0
            ? <CitationList citations={citations} onOpen={onOpenCitation} />
            : <div className="p-2"><SourceList sources={sources} pipeline={pipeline} /></div>}
        </div>
      )}
      {open === 'pipeline' && (
        <div className="ui-fade mt-2.5 rounded-[14px] border border-zinc-200 p-3 dark:border-zinc-700">
          <PipelineTrace events={pipeline} />
        </div>
      )}
    </div>
  );
}

// What the source panel shows: a numbered source, or the sources of a flagged claim with the claim on top
interface OpenSource {
  citation: Citation;
  claim?: ClaimFlag;
}

type CopyKind = 'answer' | 'sources';

const ACTION_BUTTON = 'ui-icon-button grid size-8 place-items-center rounded-[9px] disabled:opacity-40';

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
    <div role="toolbar" aria-label={t('chat.answerActions')} className="-ml-[7px] mt-3 flex flex-wrap items-center gap-0.5">
      <button type="button" onClick={() => onCopy('answer')} className={ACTION_BUTTON} title={t('chat.copy')}
              aria-label={t('chat.copy')}>
        {copied === 'answer' ? <Check size={16} className="text-ok" /> : <Copy size={16} />}
      </button>
      {hasSources && (
        <button type="button" onClick={() => onCopy('sources')} className={ACTION_BUTTON}
                title={t('chat.copyWithSources')} aria-label={t('chat.copyWithSources')}>
          {copied === 'sources' ? <Check size={16} className="text-ok" /> : <ClipboardList size={16} />}
        </button>
      )}
      {onRate && (
        <>
          <button type="button" onClick={() => rate(1)} aria-pressed={rating === 1} title={t('chat.rateUp')}
                  aria-label={t('chat.rateUp')} className={`${ACTION_BUTTON} ${rating === 1 ? '!text-ok' : ''}`}>
            <ThumbsUp size={16} fill={rating === 1 ? 'currentColor' : 'none'} />
          </button>
          <button type="button" onClick={() => rate(-1)} aria-pressed={rating === -1} title={t('chat.rateDown')}
                  aria-label={t('chat.rateDown')} className={`${ACTION_BUTTON} ${rating === -1 ? '!text-danger' : ''}`}>
            <ThumbsDown size={16} fill={rating === -1 ? 'currentColor' : 'none'} />
          </button>
        </>
      )}
      {onRegenerate && (
        retry ? (
          <button type="button" onClick={onRegenerate}
                  className="ml-1 flex h-8 items-center gap-1.5 rounded-full px-3 text-[13px] font-medium text-zinc-700 hover:bg-zinc-900/5 dark:text-zinc-200 dark:hover:bg-white/10">
            <RefreshCw size={14} aria-hidden />
            {t('chat.retry')}
          </button>
        ) : (
          <button type="button" onClick={onRegenerate} className={ACTION_BUTTON} title={t('chat.regenerate')}
                  aria-label={t('chat.regenerate')}>
            <RefreshCw size={16} />
          </button>
        )
      )}
      <button type="button" onClick={onShare} className={ACTION_BUTTON} title={t('chat.share')}
              aria-label={t('chat.share')}>
        <Download size={16} />
      </button>
    </div>
  );
}

function Answer({
  message,
  onCopy,
  copied,
  onRate,
  onRegenerate,
  onShare,
  onAnswer,
  onPin,
  awaitingPin,
  reply,
  onOpenSource,
  openClaim,
  onRechecked,
}: {
  message: Message;
  onCopy: (text: string, kind: CopyKind) => void;
  copied: CopyKind | null;
  onRate?: (rating: 1 | -1 | null) => void;
  onRegenerate?: () => void;
  onShare: () => void;
  onAnswer?: (reply: string) => void; // set on the last answer only: older questions have been answered
  onPin?: () => void;
  awaitingPin?: boolean;
  reply?: string; // the user's reply to this message's question card, once given
  onOpenSource: (source: OpenSource) => void; // a citation number or a flag was clicked
  openClaim?: ClaimFlag; // the flagged claim of this answer whose sources are open
  onRechecked: (check: ClaimCheck) => void; // the claim check run again from the retry button gave a result (#139)
}) {
  const { t } = useLanguage();
  const { body, sources } = parseAssistantContent(message.content);
  const hasBody = Boolean(body.trim());
  const citations = getCitations(message.pipeline ?? []);
  const card = cardOf(message);
  const receiving = message.live !== undefined; // this page is still getting the answer, its text or its check
  // Answer still being generated on the server (the user left and came back): refreshed by polling
  const inBackground = !receiving && isGenerating(message.status);
  // The steps received on this page, else those the saved trace holds (an answer reopened, mid-run or finished)
  const steps = message.steps?.length ? message.steps : stepsFromTrace(message.pipeline ?? []);
  const working = (receiving || inBackground) && !hasBody;
  // Written on this page (not loaded from the history): its numbers and flags pop in
  const fresh = message.id === undefined;
  const [retrying, setRetrying] = useState(false);
  const claimCheck = getClaimCheck(message.pipeline ?? []);
  const openCitation = (citation: Citation) => onOpenSource({ citation });
  const openFlag = (flag: ClaimFlag) =>
    onOpenSource({ citation: claimSources(flag, citations, t('claim.panelTitle')), claim: flag });
  const canRetry = claimCheck?.status === 'failed' && Boolean(claimCheck.retry) && claimCheck.message_id != null;
  const retryCheck = async () => {
    if (!canRetry) return;
    setRetrying(true);
    try {
      const response = await authFetch(`/api/chat/messages/${claimCheck.message_id}/claim-check`, { method: 'POST' });
      // A retry the server refused or dropped is no result: the answer stays as it was, to be retried again
      if (response.ok) onRechecked((await response.json()) as ClaimCheck);
    } catch (error) {
      console.error('Could not run the claim check again', error);
    } finally {
      setRetrying(false);
    }
  };
  const checking = retrying
    || (hasBody && !claimCheck && (inBackground || (receiving && startedChecking(message.steps))));
  // A question card replaces the text of its questions once the answer is done (the text is the same questions)
  const showCard = card !== null && !receiving && !inBackground;

  return (
    <div className={`min-w-0 ${fresh ? 'ui-fresh' : ''}`}>
      <WorkLog steps={steps} running={working} startedAt={message.startedAt} workMs={message.workMs} />
      {!checking && inBackground && hasBody && (
        <div className="mb-2 flex items-center gap-2 text-xs text-zinc-500 dark:text-zinc-400">
          <Loader2 size={12} className="animate-spin" />
          {t('chat.stillGenerating')}
        </div>
      )}

      {showCard ? (
        <QuestionCard questions={card.questions} offerPin={card.offerPin} onAnswer={onAnswer} onPin={onPin}
                      awaitingPin={awaitingPin} reply={reply} />
      ) : hasBody && (
        <div className="prose max-w-none text-[15px] leading-[1.65] dark:prose-invert">
          <CitedMarkdown body={body} citations={citations} onOpen={openCitation} flags={claimFlags(claimCheck)}
                         onOpenFlag={openFlag} openFlag={openClaim} writing={message.live === 'writing'} />
          {checking && (
            // Discreet, no spinner: the check runs beside whatever the reader does next (#137)
            <p role="status" className="ui-shimmer mt-2 w-fit text-[13px]">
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
      )}

      {message.status === 'stopped' && (
        <p className="mt-2 text-[13px] text-zinc-500 dark:text-zinc-400">{t('chat.stopped')}</p>
      )}

      {!receiving && !inBackground && (
        <AnswerDetails
          sources={sources}
          pipeline={message.pipeline ?? []}
          citations={citations}
          onOpenCitation={openCitation}
        />
      )}
      {message.live !== 'writing' && !inBackground && (message.content || onRegenerate) && (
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
      <p className="truncate text-[13px] text-zinc-500 dark:text-zinc-400">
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
        className="flex h-10 w-full items-center justify-center gap-1.5 rounded-xl bg-brand text-[15px] font-semibold text-white transition-colors hover:bg-brand-dark disabled:cursor-not-allowed disabled:opacity-40"
      >
        <Check size={17} strokeWidth={2.5} aria-hidden />
        {t('chat.confirmPin')}
      </button>
    </div>
  );
}

export default function Chat({ sessionId, onSessionCreated, onAsked, onTitled }: ChatProps) {
  const { t } = useLanguage();
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState<{ index: number; kind: CopyKind } | null>(null);
  // The answer whose stop was asked: its Stop button waits for the answer to end (AID-79)
  const [stoppingId, setStoppingId] = useState<number | null>(null);
  const [mapOpen, setMapOpen] = useState(false);
  // The message box glides from the start screen to the bottom when a question is sent from it; it never glides
  // back (a new chat shows the start screen at once)
  const [glide, setGlide] = useState(false);
  const stageRef = useRef<HTMLDivElement>(null);
  const slotRef = useRef<HTMLDivElement>(null); // where the message box sits on the start screen
  const composerRef = useRef<HTMLDivElement>(null);
  const fieldRef = useRef<HTMLTextAreaElement>(null);
  // The source panel, one for the whole chat: what it shows, and the answer (its place in `messages`) it belongs to
  const [source, setSource] = useState<(OpenSource & { index: number }) | null>(null);
  // Underlined in the panel: the sentences that back the claims of that answer, as its claim check stands now
  const supporting = source ? supportingSentences(getClaimCheck(messages[source.index]?.pipeline ?? [])) : {};
  // The source panel takes the map's place while it is open (globals.css), so the map shows only without it
  const mapShown = mapOpen && !source;
  const openMap = () => {
    setSource(null);
    setMapOpen(true);
  };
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
    setSource(null); // the panel showed a source of the chat that was open
    if (sessionId) {
      loadHistory(sessionId, true);
    } else {
      setMessages([]);
      setPin(null); // a new chat has no place yet
      setPinLabel(null);
      setGlide(false); // the start screen is shown at once, and so is a chat opened from it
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

  // A claim check run again gave a result: it takes the failed one's place in its answer, as on the server
  const replaceClaimCheck = (index: number, check: ClaimCheck) => {
    setMessages((prev) => prev.map((msg, i) => (i !== index ? msg : {
      ...msg,
      pipeline: (msg.pipeline ?? []).map((event) => (
        event.stage === 'claim_check' ? { ...event, data: check as unknown as PipelineEvent['data'] } : event)),
    })));
  };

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
  // A suggestion of the start screen: one with a place pins it, shows it on the map and asks about it
  const askSuggestion = (question: string, place?: PinnedPlace) => {
    if (place) {
      setPin({ lat: place.lat, lon: place.lon });
      setPinLabel(place.label);
      openMap();
    }
    void send(question, false, undefined, place);
  };

  // place: the chat's place for this question, given by a suggestion that set it in this same click (state set now
  // is not read until the next render)
  const send = async (text: string, answer = false, again?: 'regenerate' | 'resend', place?: PinnedPlace) => {
    const trimmedInput = text.trim();
    if (!trimmedInput || busy) return;
    if (answer) setAwaitingPin(null); // the card is answered: no pin waits to answer it any more

    followLatest();
    const newHistory = again ? messages.slice(0, -1) : [...messages, { role: 'user', content: trimmedInput }];
    const placeholder: Message = { role: 'assistant', content: '', steps: [], live: 'writing', startedAt: Date.now() };
    setGlide(messages.length === 0);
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
                               place: place ?? (pin ? { ...pin, label: pinLabel } : null),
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
      // The server notes the chat as written in when it takes the question (a new chat is announced below)
      if (sessionId) onAsked?.();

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
          case 'token': {
            // The answer's text: with its first piece the steps are over and the time worked is set
            const text = event.delta ?? event.token;
            if (text) {
              updateLast((msg) => ({
                ...msg,
                steps: (msg.steps ?? []).map((s) => ({ ...s, done: true })),
                workMs: msg.workMs ?? (msg.startedAt ? Date.now() - msg.startedAt : undefined),
                content: msg.content + text,
              }));
            }
            break;
          }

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

          case 'title':
            // A summary of the first question and answer replaced the chat's first title: the history shows it
            onTitled?.();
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
  // The start screen: a new chat with nothing asked yet (a chat being opened from the history is not one)
  const empty = messages.length === 0 && !sessionId;

  // The message box grows with the question, line by line, up to FIELD_MAX_PX; past that it scrolls
  useLayoutEffect(() => {
    const field = fieldRef.current;
    if (!field) return;
    field.style.height = 'auto';
    field.style.height = `${Math.min(field.scrollHeight, FIELD_MAX_PX)}px`;
  }, [input]);

  // On the start screen the message box sits under the suggestions: the room kept for it there (the slot) is as
  // tall as the box, and the box is lifted from the bottom to it
  useLayoutEffect(() => {
    const stage = stageRef.current;
    const composer = composerRef.current;
    if (!empty || !stage || !composer) return;
    const liftComposer = () => {
      const slot = slotRef.current;
      if (!slot) return;
      slot.style.height = `${composer.offsetHeight}px`;
      const lift = slot.getBoundingClientRect().top - (stage.getBoundingClientRect().bottom - composer.offsetHeight);
      // Never below its place at the bottom: on a window too low for the start screen the box stays in view
      composer.style.setProperty('--lift', `${Math.min(0, lift)}px`);
    };
    liftComposer();
    const observer = new ResizeObserver(liftComposer);
    observer.observe(stage);
    observer.observe(composer); // a long question makes the box taller
    // The headline's font arrives after the first paint and can wrap it differently
    void document.fonts?.ready.then(liftComposer);
    return () => observer.disconnect();
    // pin: the place chip above the box makes it taller
  }, [empty, pin]);

  return (
    <div className="flex h-full w-full">
    <div ref={stageRef} className="relative flex h-full min-w-0 flex-1 flex-col">
      <div role="region" aria-label={t('chat.conversation')} onScroll={onConversationScroll} className="flex-1 overflow-y-auto">
        {/* pb-48: the last message ends above the message box, its place chip and the line under it */}
        <div className="mx-auto max-w-3xl px-6 pb-48 pt-11">
          {messages.map((msg, i) => (
            <div
              key={msg.id ?? `${msg.role}-${msg.created_at ?? i}`}
              className={msg.role === 'user' ? 'mb-6 flex justify-end' : 'mb-8'}
            >
              {/* Who speaks, for a screen reader: on the page the side and the colour say it */}
              <h3 className="sr-only">{msg.role === 'user' ? t('chat.you') : 'Pyrmit'}</h3>
              {msg.role === 'user' ? (
                <div className={`max-w-[78%] whitespace-pre-wrap rounded-[21px_21px_6px_21px] bg-brand px-[17px] py-[11px] text-[15px] leading-normal text-white ${msg.id === undefined ? 'ui-bubble' : ''}`}>
                  {msg.content}
                </div>
              ) : (
                <Answer
                  copied={copied?.index === i ? copied.kind : null}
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
                  onPin={() => { openMap(); setAwaitingPin({ placed: false }); }}
                  awaitingPin={awaitingPin !== null && i === lastIdx}
                  // A copy of the citation: clicking the same number again is a new opening for the panel, which
                  // then calls off a close on its way
                  onOpenSource={(opened) => setSource({ ...opened, citation: { ...opened.citation }, index: i })}
                  openClaim={source?.index === i ? source.claim : undefined}
                  onRechecked={(check) => replaceClaimCheck(i, check)}
                />
              )}
            </div>
          ))}

          <div ref={messagesEndRef} />
        </div>
      </div>

      {empty && <StartScreen onAsk={askSuggestion} slotRef={slotRef} />}

      {/* Says "Copied" for two seconds; empty the rest of the time, so a screen reader hears it when it comes.
          bottom-[150px]: clear of the message box with a place chip above it */}
      <div role="status"
           className="ui-toast absolute bottom-[150px] left-1/2 z-40 flex h-[38px] items-center gap-2 rounded-full pl-3 pr-4 text-[13px] font-medium">
        {copied !== null && <><Check size={15} className="text-ok" aria-hidden />{t('chat.copied')}</>}
      </div>

      <div
        ref={composerRef}
        style={{
          transform: empty ? 'translateY(var(--lift, 0px))' : undefined,
          transition: glide && !empty ? 'transform .75s var(--spring)' : undefined,
        }}
        className={`pointer-events-none absolute bottom-0 left-0 w-full px-6 pb-5 pt-7 ${empty ? '' : 'bg-gradient-to-t from-white from-[78%] to-transparent dark:from-zinc-900'}`}
      >
        <div className="pointer-events-auto mx-auto max-w-3xl">
          {pin && (
            <div className="mb-2.5">
              <PlaceChip place={{ ...pin, label: pinLabel }} onOpen={openMap}
                         onClear={clearPin} />
            </div>
          )}
          {/* py-2: with the 40 px buttons a one-line box is 58 px high; a longer question grows it upwards */}
          <form onSubmit={sendMessage} aria-busy={busy} className="ui-composer flex min-h-[58px] items-end gap-1.5 rounded-[29px] px-[9px] py-2">
            <button
              type="button"
              onClick={() => (mapShown ? closeMap() : openMap())}
              aria-label={mapShown ? t('chat.hideMap') : t('chat.openMap')}
              aria-pressed={mapShown}
              className={`grid size-10 shrink-0 place-items-center rounded-full transition-colors ${mapShown || pin ? 'bg-brand-tint text-brand-ink' : 'text-zinc-500 hover:bg-zinc-900/5 hover:text-zinc-800 dark:hover:bg-white/10 dark:hover:text-zinc-100'}`}
            >
              <MapPin size={19} />
            </button>
            {/* Enter sends, Shift+Enter starts a new line */}
            <textarea
              ref={fieldRef}
              rows={1}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing) return;
                e.preventDefault();
                e.currentTarget.form?.requestSubmit();
              }}
              placeholder={t('chat.placeholder')}
              className="min-w-0 flex-1 resize-none bg-transparent px-1.5 py-2 text-[15.5px] leading-6 text-zinc-900 outline-none placeholder:text-zinc-400 dark:text-zinc-100"
            />
            {generating ? (
              // While an answer is generated: Stop in place of Send (the answer's id comes with its first event)
              <button
                type="button"
                onClick={() => generating.id !== undefined && void stopAnswer(generating.id)}
                disabled={generating.id === undefined || stoppingId === generating.id}
                aria-label={t('chat.stop')}
                title={t('chat.stop')}
                className="grid size-10 shrink-0 place-items-center rounded-full bg-zinc-900 text-white transition-colors hover:bg-zinc-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-white"
              >
                {stoppingId === generating.id
                  ? <Loader2 size={17} className="animate-spin" />
                  : <Square size={13} fill="currentColor" />}
              </button>
            ) : (
              <button
                type="submit"
                disabled={busy || !input.trim()}
                aria-label={t('chat.send')}
                data-busy={busy}
                className="ui-send grid size-10 shrink-0 place-items-center rounded-full disabled:cursor-not-allowed"
              >
                {busy ? <Loader2 size={17} className="animate-spin" /> : <ArrowUp size={19} strokeWidth={2.4} />}
              </button>
            )}
          </form>
          <p className="mt-2.5 text-center text-xs text-zinc-400 dark:text-zinc-500">
            {t('chat.disclaimer')}
          </p>
        </div>
      </div>
    </div>
    {/* The source panel opens here, beside the chat; while it is docked the map, right after it, gives it its
        place (globals.css) */}
    {source && (
      <SourceViewer citation={source.citation} claim={source.claim} supporting={supporting}
                    onClose={() => setSource(null)} dock />
    )}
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
