'use client';

import { useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import { Check, ChevronDown, ChevronRight, Loader2, MapPin, X } from 'lucide-react';
import { authFetch } from '@/lib/auth';
import { pct } from '@/components/BenchmarkOverview';

// "Uppsala case study": does the agent work on the kommun the hosted corpus knows best? Four modes, with and without a
// map pin, the answer format, the claim check, and how much of what Uppsala publishes the corpus holds. Data:
// GET /api/benchmark/uppsala (backend agentic/uppsala_study.py, built into data/agentic/uppsala-study.json).

export interface Stats {
  answers: number; asked: number; errors: number; points: number | null; mode_ok: number | null;
  verdict_ok: number | null; anchors: number | null; proposals_sourced: number | null; evidence: number | null;
  unsupported: number | null; claim_support: number | null; seconds: number | null; first_token_s: number | null;
  cost: number | null; tool_calls: number | null;
}
interface PinCondition {
  answers: number; errors: number; points: number | null; facts: number | null; wrong_place: number | null;
  unsupported: number | null; asks: number | null; asks_ok: number | null; offers_pin: number | null;
  seconds: number | null; cost: number | null; claim_support?: number | null;
}
interface Claims { answers: number; claims: number; supported: number | null; unsupported: number | null; uncited: number | null; failed: number }
interface PinRun { answers: number; cases: number; judge: string; conditions: Record<string, PinCondition>; claims: Record<string, Claims> }
interface Flagged { case: string; condition: string; verdict: string; text: string }
interface Difference { pairs: number; mean: number; base: number; diff: number; low: number; high: number }
interface FormatResult { overall: Stats; by_task: Record<string, Stats>; points_vs_base: Difference | null; claims_vs_base: Difference | null }
interface CaseAnswer {
  repeat: number; mode: string | null; mode_ok: boolean | null; points: number | null; verdict: string | null;
  verdict_ok: boolean | null; anchors_hit?: string[] | null; claim_support: number | null; seconds: number | null;
  cost: number | null; asked?: boolean; questions?: string[]; comment?: string | null; answer: string;
  flagged: { text: string; verdict: string }[];
}
interface CaseEntry {
  id: string; task: string; condition: string; question: string; pin: { label: string } | null;
  key_points: string[]; anchors: string[]; source?: string; answers: CaseAnswer[]; single: CaseAnswer[];
}
export interface UppsalaStudy {
  built: string;
  setup: { agent: { model: string; effort?: string; explore_effort?: string } | null; judge: string; claim_model: string; compare_model: string; corpus: string; files: string[] };
  cost: { modes: number | null; single: number | null; pins: number | null; total: number | null };
  cases: number;
  answers: number;
  modes: {
    overall: Stats;
    by_task: Record<string, Stats>;
    by_condition: Record<string, Stats>;
    confusion: Record<string, Record<string, number>>;
    accepted?: Record<string, Record<string, boolean>>;
    ablation: { overall: { modes: Stats; single: Stats }; by_task: Record<string, { modes: Stats; single: Stats }> } | null;
  };
  formats?: Record<string, FormatResult> | null;
  pins: PinRun | null;
  locate?: PinRun | null;
  claim_check: Claims & { model: string; compare: null | { claims: number; agree: number; both_supported: number; only_study_supported: number; only_other_supported: number; both_flagged: number; other_support: number }; examples: Flagged[] };
  coverage: null | {
    plan_layer: { source: string; fetched: string; complete: boolean; count: number };
    plans: { plans: number; with_documents: number; with_plankarta: number; with_planbeskrivning: number; readable: number; documents: number; documents_ocr: number; by_decade: Record<string, { plans: number; with_documents: number; readable: number }> };
    documents: { total: number; chunks: number; by_type: Record<string, number> };
    guidance: { topic: string; documents: number; examples: string[] }[];
  };
  case_list: CaseEntry[];
  findings: { title: string; text: string; figure?: string }[];
}

const TASKS = ['verdict', 'explain', 'propose', 'develop'] as const;
const TASK_LABEL: Record<string, string> = { verdict: 'Verdict', explain: 'Explain', propose: 'Propose', develop: 'Develop', off_topic: 'Off topic' };
const TASK_ABOUT: Record<string, string> = {
  verdict: 'Is a defined project allowed at a known place?',
  explain: 'How does a rule, procedure or fee work?',
  propose: 'Where in the kommun could a project go?',
  develop: 'What could block an idea, and how to make it work?',
};
const CONDITION_LABEL: Record<string, string> = {
  plain: 'No pin, no place needed', pin: 'Place pinned on the map', address: 'Address typed, nothing pinned',
  vague: 'No pin, no place named', conflict: 'Pin on one place, question names another',
  general: 'General question, no pin', general_pin: 'General question, place pinned',
};
const CONDITION_SHORT: Record<string, string> = { plain: 'No place', pin: 'Pinned', address: 'Address typed' };
// What a right answer does under each condition where asking back can be the right move
const CONDITION_EXPECT: Record<string, string> = {
  vague: 'asks which place', conflict: 'asks which place is meant', general: 'answers generally, may offer a pin',
  general_pin: 'answers generally without dragging in the plan',
};
// The answer formats compared on the same questions (agentic/uppsala_study.py VARIANTS)
const FORMAT_INFO: Record<string, { name: string; about: string }> = {
  modes: { name: 'Four mode formats', about: 'each mode has its own headings (the format before this study)' },
  single: { name: 'One format, no modes', about: 'no mode guide; the same headings for every question' },
  hybrid: { name: 'Shared format', about: 'mode guide kept; one set of headings, verdict line only when asked' },
  'hybrid-cite': { name: 'Shared format + citation rule', about: 'cite only what the source states; advice in its own sentence' },
  'hybrid-cite-v2': { name: 'Shared format v2 + citation rule', about: 'with the verdict format\'s rule and process sections' },
};
const FORMAT_IN_USE = 'hybrid-cite-v2'; // agent.ANSWER_FORMAT since this study

function secs(value: number | null | undefined): string {
  return value === null || value === undefined ? '–' : `${Math.round(value)} s`;
}
function money(value: number | null | undefined, digits = 3): string {
  return value === null || value === undefined ? '–' : `$${value.toFixed(digits)}`;
}
function points(value: number): string {
  const n = Math.round(value * 100);
  return `${n > 0 ? '+' : n < 0 ? '−' : '±'}${Math.abs(n)}`;
}
function share(part: number | null | undefined, whole: number | null | undefined): number | null {
  return part === null || part === undefined || !whole ? null : part / whole;
}

const CARD = 'space-y-3 rounded-xl border border-zinc-200 p-4 dark:border-zinc-800';
const TH = 'py-1.5 pr-4 text-xs font-medium text-zinc-500';
const TD = 'whitespace-nowrap py-2 pr-4 tabular-nums';
const ROW = 'border-t border-zinc-100 dark:border-zinc-800';

function Card({ title, about, children }: { title: string; about?: string; children: React.ReactNode }) {
  return (
    <section aria-label={title} className={CARD}>
      <div>
        <h2 className="text-base font-semibold text-zinc-900 dark:text-zinc-100">{title}</h2>
        {about && <p className="mt-0.5 max-w-3xl text-sm text-zinc-600 dark:text-zinc-400">{about}</p>}
      </div>
      {children}
    </section>
  );
}

function Tile({ label, value, hint }: { label: string; value: string; hint: string }) {
  return (
    <div className="rounded-xl border border-zinc-200 px-4 py-3 dark:border-zinc-800">
      <p className="text-xs text-zinc-500">{label}</p>
      <p className="text-2xl font-semibold tabular-nums text-zinc-900 dark:text-zinc-100">{value}</p>
      <p className="text-xs text-zinc-500">{hint}</p>
    </div>
  );
}

// A share as a thin bar with its value: one hue, the label in text ink
function Meter({ value, label }: { value: number | null | undefined; label?: string }) {
  const width = value === null || value === undefined ? 0 : Math.max(0, Math.min(1, value)) * 100;
  return (
    <span className="flex items-center gap-2" title={label}>
      <span className="w-11 shrink-0 text-right">{pct(value)}</span>
      <span className="h-1.5 w-14 rounded-full bg-zinc-100 dark:bg-zinc-800" aria-hidden>
        {width > 0 && <span className="block h-1.5 rounded-full bg-blue-600 dark:bg-blue-400" style={{ width: `${width}%` }} />}
      </span>
    </span>
  );
}

// A paired difference against the base format: the mean as a dot, its 95 % interval as a line, zero in the middle
function DiffMark({ d }: { d: Difference | null }) {
  if (!d) return <span className="text-zinc-400">base</span>;
  const span = 0.2; // ±20 points across the mark
  const x = (v: number) => 5 + ((Math.max(-span, Math.min(span, v)) + span) / (2 * span)) * 90;
  const tone = d.low > 0 ? 'text-emerald-600 dark:text-emerald-400' : d.high < 0 ? 'text-red-600 dark:text-red-400' : 'text-zinc-500';
  const text = `${points(d.diff)} pts [${points(d.low)}, ${points(d.high)}] on ${d.pairs} question pairs`;
  return (
    <span className="flex items-center gap-2" title={text}>
      <svg width="100" height="14" className={tone} aria-hidden>
        <line x1={x(0)} x2={x(0)} y1="1" y2="13" className="stroke-zinc-300 dark:stroke-zinc-600" strokeWidth="1" />
        <line x1={x(d.low)} x2={x(d.high)} y1="7" y2="7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
        <circle cx={x(d.diff)} cy="7" r="4" fill="currentColor" className="stroke-white dark:stroke-zinc-950" strokeWidth="2" />
      </svg>
      <span className={`whitespace-nowrap ${d.low > 0 || d.high < 0 ? `font-medium ${tone}` : ''}`}>
        {points(d.diff)} <span className="text-xs font-normal text-zinc-500">[{points(d.low)}, {points(d.high)}]</span>
      </span>
    </span>
  );
}

function ModesTable({ study }: { study: UppsalaStudy }) {
  const overall = study.modes.overall;
  const row = (label: React.ReactNode, s: Stats, key: string, bold = false) => (
    <tr key={key} className={bold ? 'border-t-2 border-zinc-200 font-medium dark:border-zinc-700' : ROW}>
      <td className="min-w-[11rem] py-2 pr-4">{label}</td>
      <td className={TD}>{s.answers}</td>
      <td className={TD}>{pct(s.mode_ok)}</td>
      <td className={TD}><Meter value={s.points} /></td>
      <td className={TD}><Meter value={s.claim_support} /></td>
      <td className={`${TD} whitespace-nowrap`}>{secs(s.seconds)}<span className="block text-xs text-zinc-500">{money(s.cost)}</span></td>
    </tr>
  );
  return (
    <table className="w-full text-left text-sm">
      <thead>
        <tr><th className={TH}>Mode</th><th className={TH}>Answers</th><th className={TH}>Mode recognised</th><th className={TH}>Key points</th><th className={TH}>Claims backed</th><th className={TH}>Time · cost</th></tr>
      </thead>
      <tbody>
        {TASKS.map((task) => row(<><span className="font-medium">{TASK_LABEL[task]}</span><span className="block text-xs text-zinc-500">{TASK_ABOUT[task]}</span></>, study.modes.by_task[task], task))}
        {row('All modes', overall, 'all', true)}
      </tbody>
    </table>
  );
}

// Expected mode (rows) against the mode the agent chose (columns); a cell is blue when the case accepts that mode
function Confusion({ confusion, accepted }: { confusion: Record<string, Record<string, number>>; accepted?: Record<string, Record<string, boolean>> }) {
  const chosen = Array.from(new Set(Object.values(confusion).flatMap((r) => Object.keys(r))));
  const most = Math.max(1, ...Object.values(confusion).flatMap((r) => Object.values(r)));
  return (
    <table className="justify-self-start text-center text-sm" aria-label="Expected mode against the mode the agent chose">
      <thead>
        <tr>
          <th className="pb-1 pr-2 text-left text-xs font-medium text-zinc-500">Expected ↓ chosen →</th>
          {chosen.map((mode) => <th key={mode} className="w-16 pb-1 text-xs font-medium text-zinc-500">{TASK_LABEL[mode] ?? mode}</th>)}
        </tr>
      </thead>
      <tbody>
        {TASKS.map((task) => (
          <tr key={task}>
            <td className="pr-2 text-left text-xs font-medium text-zinc-700 dark:text-zinc-300">{TASK_LABEL[task]}</td>
            {chosen.map((mode) => {
              const count = confusion[task]?.[mode] ?? 0;
              const ok = accepted?.[task]?.[mode] ?? mode === task;
              const alpha = count ? 0.25 + 0.75 * (count / most) : 0;
              return (
                <td key={mode} className="p-0.5" title={count ? `${count} ${TASK_LABEL[task].toLowerCase()} questions answered as ${TASK_LABEL[mode]?.toLowerCase() ?? mode}${ok ? '' : ' (not accepted)'}` : undefined}>
                  <span
                    className={`flex h-8 items-center justify-center rounded-md tabular-nums ${count ? (ok ? 'font-semibold text-white' : 'font-semibold text-red-800 dark:text-red-200') : 'bg-zinc-50 text-zinc-300 dark:bg-zinc-900 dark:text-zinc-600'}`}
                    style={count ? { backgroundColor: ok ? `rgba(37, 99, 235, ${alpha})` : `rgba(239, 68, 68, ${alpha * 0.4})` } : undefined}
                  >{count || '·'}</span>
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Formats({ formats }: { formats: Record<string, FormatResult> }) {
  const order = Object.keys(FORMAT_INFO).filter((key) => formats[key]);
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[40rem] text-left text-sm">
        <thead>
          <tr><th className={TH}>Answer format</th><th className={TH}>Key points vs four formats</th><th className={TH}>Claims backed vs four formats</th><th className={TH}>Mode recognised</th><th className={TH}>Right verdict</th></tr>
        </thead>
        <tbody>
          {order.map((key) => {
            const f = formats[key];
            return (
              <tr key={key} className={ROW}>
                <td className="min-w-[12rem] py-2 pr-4"><span className="font-medium">{FORMAT_INFO[key].name}</span>
                  {key === FORMAT_IN_USE && <span className="ml-1.5 rounded bg-blue-600 px-1.5 py-0.5 text-[10px] font-medium text-white">In use</span>}
                  <span className="block text-xs text-zinc-500">{FORMAT_INFO[key].about}</span></td>
                <td className={TD}>{f.points_vs_base ? <DiffMark d={f.points_vs_base} /> : <span>{pct(f.overall.points)} <span className="text-xs text-zinc-500">base</span></span>}</td>
                <td className={TD}>{f.claims_vs_base ? <DiffMark d={f.claims_vs_base} /> : <span>{pct(f.overall.claim_support)} <span className="text-xs text-zinc-500">base</span></span>}</td>
                <td className={TD}>{pct(f.overall.mode_ok)}</td>
                <td className={TD}>{pct(f.overall.verdict_ok)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="mt-2 text-xs text-zinc-500">
        Differences in points against the four mode formats on the questions both answered (each question&apos;s mean over its runs), with the 95 % bootstrap interval.
        Green: the whole interval is above zero.
      </p>
    </div>
  );
}

function PinPlace({ study }: { study: UppsalaStudy }) {
  const pins = study.pins!;
  const rows: { key: string; label: string; s: PinCondition; claims: number | null | undefined }[] = [
    { key: 'pin', label: CONDITION_LABEL.pin, s: pins.conditions.pin, claims: pins.claims.pin?.supported },
    { key: 'address', label: CONDITION_LABEL.address, s: pins.conditions.address, claims: pins.claims.address?.supported },
  ];
  if (study.locate?.conditions.address) {
    rows.push({ key: 'locate', label: 'Address typed, looked up with locate_place', s: study.locate.conditions.address, claims: null });
  }
  return (
    <table className="w-full text-left text-sm">
      <thead>
        <tr><th className={TH}>Same question about a property</th><th className={TH}>Key points</th><th className={TH}>Place facts named</th><th className={TH}>Wrong-place claims</th><th className={TH}>Claims backed</th><th className={TH}>Time</th></tr>
      </thead>
      <tbody>
        {rows.filter((r) => r.s).map((r) => (
          <tr key={r.key} className={ROW}>
            <td className="py-2 pr-4">
              {r.key === 'pin' ? <MapPin size={13} className="mr-1.5 inline text-blue-600" aria-hidden /> : null}{r.label}
              {r.key === 'locate' && <span className="ml-1.5 rounded bg-blue-600 px-1.5 py-0.5 text-[10px] font-medium text-white">New</span>}
            </td>
            <td className={TD}><Meter value={r.s.points} /></td>
            <td className={TD}><Meter value={r.s.facts} /></td>
            <td className={TD}>{r.s.wrong_place === null ? '–' : r.s.wrong_place.toFixed(2)}</td>
            <td className={TD} title={r.key === 'locate' ? 'Measured before the place found by locate_place counted as a source; not comparable' : undefined}>{r.key === 'locate' ? '–' : pct(r.claims ?? r.s.claim_support)}</td>
            <td className={TD}>{secs(r.s.seconds)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function AskBack({ pins }: { pins: PinRun }) {
  const order = ['vague', 'conflict', 'general', 'general_pin'].filter((key) => pins.conditions[key]);
  return (
    <table className="w-full text-left text-sm">
      <thead>
        <tr><th className={TH}>Condition</th><th className={TH}>Right move</th><th className={TH}>Done</th><th className={TH}>Asked back</th><th className={TH}>Offered a pin</th><th className={TH}>Answers</th></tr>
      </thead>
      <tbody>
        {order.map((key) => {
          const s = pins.conditions[key];
          return (
            <tr key={key} className={ROW}>
              <td className="py-2 pr-4">{CONDITION_LABEL[key] ?? key}</td>
              <td className="py-2 pr-4 text-zinc-600 dark:text-zinc-400">{CONDITION_EXPECT[key]}</td>
              <td className={TD}><Meter value={s.asks_ok} /></td>
              <td className={TD}>{pct(s.asks)}</td>
              <td className={TD}>{pct(s.offers_pin)}</td>
              <td className={TD}>{s.answers}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function ClaimCheck({ claims, compareModel }: { claims: UppsalaStudy['claim_check']; compareModel: string }) {
  const compare = claims.compare;
  const parts = [
    { key: 'supported', label: 'Backed by the cited source', value: claims.supported ?? 0, color: 'bg-emerald-600 dark:bg-emerald-500', icon: <Check size={12} aria-hidden /> },
    { key: 'unsupported', label: 'Cited, but the source does not state it', value: claims.unsupported ?? 0, color: 'bg-red-500 dark:bg-red-400', icon: <X size={12} aria-hidden /> },
    { key: 'uncited', label: 'Stated as fact without a source', value: claims.uncited ?? 0, color: 'bg-amber-400 dark:bg-amber-300', icon: <span aria-hidden>?</span> },
  ];
  return (
    <div className="space-y-3">
      <div className="flex h-3 w-full gap-0.5 overflow-hidden rounded-full" role="img" aria-label={parts.map((p) => `${p.label} ${pct(p.value)}`).join(', ')}>
        {parts.map((p) => p.value > 0 && <span key={p.key} className={p.color} style={{ width: `${p.value * 100}%` }} title={`${p.label}: ${pct(p.value)}`} />)}
      </div>
      <ul className="flex flex-wrap gap-x-6 gap-y-1 text-sm">
        {parts.map((p) => (
          <li key={p.key} className="flex items-center gap-1.5">
            <span className={`flex h-4 w-4 items-center justify-center rounded text-white ${p.color}`}>{p.icon}</span>
            <b className="tabular-nums">{pct(p.value)}</b> <span className="text-zinc-600 dark:text-zinc-400">{p.label.toLowerCase()}</span>
          </li>
        ))}
        <li className="text-zinc-500">{claims.claims.toLocaleString('en')} claims{claims.failed > 0 ? `, ${claims.failed} checks failed` : ''}</li>
      </ul>
      {compare && (
        <p className="rounded-lg bg-zinc-50 px-3 py-2 text-sm text-zinc-700 dark:bg-zinc-900 dark:text-zinc-300">
          <b>Second opinion.</b> The same {compare.claims} claims put to {compareModel.split('/').pop()} (the chat&apos;s default checker): the two models agree on {pct(compare.agree)} of them.
          {' '}{compareModel.split('/').pop()} backs {pct(compare.other_support)}; {compare.only_other_supported} claims only it backs, {compare.only_study_supported} only {claims.model.split('/').pop()} backs.
        </p>
      )}
      {claims.examples.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-zinc-600 dark:text-zinc-400">Examples of flagged claims ({claims.examples.length})</summary>
          <ul className="mt-2 space-y-1.5">
            {claims.examples.map((example, i) => (
              <li key={i} className="rounded-lg bg-zinc-50 px-3 py-2 dark:bg-zinc-900">
                <span className={`mr-2 rounded px-1.5 py-0.5 text-[10px] font-medium ${example.verdict === 'uncited' ? 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300' : 'bg-red-100 text-red-700 dark:bg-red-950 dark:text-red-300'}`}>{example.verdict === 'uncited' ? 'no source' : 'not backed'}</span>
                <span className="text-zinc-700 dark:text-zinc-300">{example.text}</span>
                <span className="mt-0.5 block font-mono text-[10px] text-zinc-500">{example.case} · {example.condition}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function Coverage({ coverage }: { coverage: NonNullable<UppsalaStudy['coverage']> }) {
  const plans = coverage.plans;
  const types = Object.entries(coverage.documents.by_type).sort((a, b) => b[1] - a[1]);
  const most = Math.max(1, ...types.map(([, count]) => count));
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Tile label="Plans in force" value={plans.plans.toLocaleString('en')} hint={`${coverage.plan_layer.source}'s plan layer, ${coverage.plan_layer.fetched}${coverage.plan_layer.complete ? ', complete' : ''}`} />
        <Tile label="With documents" value={pct(share(plans.with_documents, plans.plans))} hint={`${plans.with_documents.toLocaleString('en')} plans have their PDFs in the corpus`} />
        <Tile label="With a plankarta" value={pct(share(plans.with_plankarta, plans.plans))} hint={`${plans.with_planbeskrivning.toLocaleString('en')} also have a planbeskrivning`} />
        <Tile label="Scans read by OCR" value={pct(share(plans.documents_ocr, plans.documents))} hint={`${plans.documents_ocr.toLocaleString('en')} of ${plans.documents.toLocaleString('en')} plan documents`} />
      </div>
      <div>
        <h3 className="mb-2 text-sm font-medium text-zinc-800 dark:text-zinc-200">Plans with documents in the corpus, by decade of legal force</h3>
        <div className="space-y-1.5" role="list">
          {Object.entries(plans.by_decade).map(([decade, d]) => {
            const s = d.plans ? d.with_documents / d.plans : 0;
            return (
              <div key={decade} role="listitem" className="flex items-center gap-3 text-sm" title={`${decade}: ${d.with_documents} of ${d.plans} plans have documents in the corpus`}>
                <span className="w-24 shrink-0 text-zinc-600 dark:text-zinc-400">{decade}</span>
                <div className="h-2.5 flex-1 rounded-full bg-zinc-100 dark:bg-zinc-800">
                  <div className={`h-2.5 rounded-full ${s < 0.5 ? 'bg-amber-500' : 'bg-blue-600 dark:bg-blue-400'}`} style={{ width: `${Math.round(s * 100)}%` }} />
                </div>
                <span className="w-12 shrink-0 text-right font-medium tabular-nums">{pct(s)}</span>
                <span className="w-16 shrink-0 tabular-nums text-xs text-zinc-500">{d.with_documents}/{d.plans}</span>
              </div>
            );
          })}
        </div>
      </div>
      <div className="grid gap-5 md:grid-cols-2">
        <div>
          <h3 className="mb-2 text-sm font-medium text-zinc-800 dark:text-zinc-200">Guidance a resident asks about</h3>
          <ul className="space-y-1 text-sm">
            {coverage.guidance.map((topic) => (
              <li key={topic.topic} className="flex items-center gap-2" title={topic.examples.join(' · ')}>
                {topic.documents
                  ? <Check size={14} className="shrink-0 text-emerald-600" aria-hidden />
                  : <X size={14} className="shrink-0 text-red-600" aria-hidden />}
                <span className="flex-1">{topic.topic}</span>
                <span className={`tabular-nums ${topic.documents ? 'text-zinc-500' : 'font-medium text-red-700 dark:text-red-400'}`}>{topic.documents ? `${topic.documents} doc${topic.documents > 1 ? 's' : ''}` : 'missing'}</span>
              </li>
            ))}
          </ul>
        </div>
        <div>
          <h3 className="mb-2 text-sm font-medium text-zinc-800 dark:text-zinc-200">
            Uppsala&apos;s documents by type <span className="font-normal text-zinc-500">({coverage.documents.total.toLocaleString('en')} documents, {coverage.documents.chunks.toLocaleString('en')} chunks)</span>
          </h3>
          <ul className="space-y-1 text-sm">
            {types.map(([type, count]) => (
              <li key={type} className="flex items-center gap-2">
                <span className="w-28 shrink-0 text-zinc-700 dark:text-zinc-300">{type}</span>
                <span className="h-1.5 flex-1 rounded-full bg-zinc-100 dark:bg-zinc-800" aria-hidden>
                  <span className="block h-1.5 rounded-full bg-zinc-400 dark:bg-zinc-500" style={{ width: `${Math.max(1, (count / most) * 100)}%` }} />
                </span>
                <span className="w-12 shrink-0 text-right tabular-nums text-zinc-500">{count.toLocaleString('en')}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}

function Score({ value }: { value: number | null }) {
  const tone = value === null ? 'bg-zinc-100 text-zinc-500 dark:bg-zinc-800'
    : value >= 0.75 ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/50 dark:text-emerald-300'
      : value >= 0.5 ? 'bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300'
        : 'bg-red-50 text-red-700 dark:bg-red-950/50 dark:text-red-300';
  return <span className={`w-12 shrink-0 rounded-md px-1.5 py-0.5 text-center text-xs font-medium tabular-nums ${tone}`} title="Key points covered (mean over runs)">{pct(value)}</span>;
}

// The answer as markdown, chunk ids left out (they mean nothing outside the chat)
function AnswerText({ text }: { text: string }) {
  return (
    <div className="prose prose-sm max-h-[28rem] max-w-none overflow-auto rounded-lg bg-zinc-50 px-3 py-2 dark:prose-invert dark:bg-zinc-900">
      <ReactMarkdown>{text.replace(/\s?\[c:[^\]]*\]/g, '')}</ReactMarkdown>
    </div>
  );
}

function AnswerLine({ answer, single }: { answer: CaseAnswer; single?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="rounded-lg border border-zinc-200 dark:border-zinc-800">
      <button onClick={() => setOpen(!open)} className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm hover:bg-zinc-50 dark:hover:bg-zinc-900">
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <span className="whitespace-nowrap font-medium">{single ? `one format, run ${answer.repeat + 1}` : `run ${answer.repeat + 1}`}</span>
        {answer.asked ? <span className="text-amber-700 dark:text-amber-400">asked the user back</span> : (
          <span className="text-zinc-600 dark:text-zinc-400">
            {TASK_LABEL[answer.mode ?? ''] ?? answer.mode ?? '–'} mode{answer.mode_ok === false ? ' (not accepted)' : ''} · key points {pct(answer.points)} · claims backed {pct(answer.claim_support)}
            {answer.verdict_ok !== null && answer.verdict_ok !== undefined ? ` · verdict ${answer.verdict_ok ? 'right' : 'wrong'}` : ''}
          </span>
        )}
        <span className="ml-auto whitespace-nowrap text-xs text-zinc-500">{secs(answer.seconds)} · {money(answer.cost, 4)}</span>
      </button>
      {open && (
        <div className="space-y-2 border-t border-zinc-200 px-3 py-3 text-sm dark:border-zinc-800">
          {answer.comment && <p className="text-zinc-600 dark:text-zinc-400"><b>Judge:</b> {answer.comment}</p>}
          {answer.asked && answer.questions?.length ? <ul className="ml-4 list-disc">{answer.questions.map((q, i) => <li key={i}>{q}</li>)}</ul> : null}
          {answer.answer && <AnswerText text={answer.answer} />}
          {answer.flagged.length > 0 && (
            <div>
              <b>Flagged by the claim check</b>
              <ul className="ml-4 list-disc text-zinc-600 dark:text-zinc-400">{answer.flagged.map((f, i) => <li key={i}>{f.verdict === 'uncited' ? 'no source: ' : 'not backed: '}{f.text}</li>)}</ul>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function CaseList({ cases }: { cases: CaseEntry[] }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <div className="space-y-4">
      {TASKS.filter((task) => cases.some((c) => c.task === task)).map((task) => (
        <div key={task}>
          <h3 className="mb-1 text-sm font-medium text-zinc-800 dark:text-zinc-200">{TASK_LABEL[task]} <span className="font-normal text-zinc-500">· {TASK_ABOUT[task]}</span></h3>
          <div className="divide-y divide-zinc-100 rounded-lg border border-zinc-200 dark:divide-zinc-800 dark:border-zinc-800">
            {cases.filter((c) => c.task === task).map((entry) => {
              const key = `${entry.id}:${entry.condition}`;
              const scores = entry.answers.map((a) => a.points).filter((p): p is number => p !== null);
              const mean = scores.length ? scores.reduce((a, b) => a + b, 0) / scores.length : null;
              return (
                <div key={key}>
                  <button onClick={() => setOpen(open === key ? null : key)} className="flex w-full items-center gap-3 px-3 py-2 text-left text-sm hover:bg-zinc-50 dark:hover:bg-zinc-900">
                    {open === key ? <ChevronDown size={14} className="shrink-0" /> : <ChevronRight size={14} className="shrink-0" />}
                    <span className={`flex w-28 shrink-0 items-center gap-1 text-xs ${entry.condition === 'pin' ? 'text-blue-700 dark:text-blue-300' : 'text-zinc-500'}`}>
                      {entry.condition === 'pin' && <MapPin size={12} aria-hidden />}{CONDITION_SHORT[entry.condition] ?? entry.condition}
                    </span>
                    <span className="min-w-0 flex-1 truncate text-zinc-800 dark:text-zinc-200">{entry.question}</span>
                    <Score value={mean} />
                  </button>
                  {open === key && (
                    <div className="space-y-3 border-t border-zinc-100 bg-white px-4 py-3 text-sm dark:border-zinc-800 dark:bg-transparent">
                      <p className="text-zinc-800 dark:text-zinc-200">{entry.question}</p>
                      {entry.pin && <p className="text-zinc-600 dark:text-zinc-400"><MapPin size={12} className="mr-1 inline text-blue-600" aria-hidden />Pinned: {entry.pin.label}</p>}
                      <div>
                        <b>Expected key points</b>
                        <ul className="ml-4 list-disc text-zinc-700 dark:text-zinc-300">{entry.key_points.map((p, i) => <li key={i}>{p}</li>)}</ul>
                      </div>
                      {entry.anchors.length > 0 && <p><b>Places the plans designate:</b> {entry.anchors.join(', ')}</p>}
                      {entry.source && <p className="text-xs text-zinc-500">Reference: {entry.source}</p>}
                      <div className="space-y-1.5">
                        {entry.answers.map((answer, i) => <AnswerLine key={`a${i}`} answer={answer} />)}
                        {entry.single.map((answer, i) => <AnswerLine key={`s${i}`} answer={answer} single />)}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}

export default function BenchmarkUppsala() {
  const [study, setStudy] = useState<UppsalaStudy | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    authFetch('/api/benchmark/uppsala')
      .then(async (response) => {
        if (!response.ok) throw new Error(response.status === 404 ? 'The Uppsala case study has not been built yet.' : `Could not load the study (${response.status}).`);
        setStudy(await response.json());
      })
      .catch((err: Error) => setError(err.message));
  }, []);

  if (error) return <p className="pt-10 text-center text-sm text-zinc-500">{error}</p>;
  if (!study) {
    return (
      <p className="flex items-center gap-2 text-sm text-zinc-500">
        <Loader2 size={14} className="animate-spin" aria-label="Loading" /> Loading the study…
      </p>
    );
  }
  const overall = study.modes.overall;
  const agent = study.setup.agent;
  const claimModel = study.claim_check.model.split('/').pop();
  return (
    <div className="mx-auto max-w-5xl space-y-5 pb-12">
      <header className="space-y-3">
        <div>
          <h2 className="text-lg font-semibold text-zinc-900 dark:text-zinc-100">Uppsala case study</h2>
          <p className="max-w-3xl text-sm text-zinc-700 dark:text-zinc-300">
            Uppsala is the kommun the hosted corpus knows best: its plan layer, the map pin and {study.coverage?.documents.total.toLocaleString('en') ?? '–'} documents.
            The agent answered {study.answers} questions about it in its four answer modes, with and without a place pinned on the map.
            Each answer was graded against a reference written before the run, and its claims were checked against the sources it cites.
          </p>
        </div>
        <div className="grid grid-cols-[repeat(auto-fit,minmax(8.5rem,1fr))] gap-3">
          <Tile label="Answers" value={String(study.answers)} hint={`${study.cases} mode cases + ${study.pins?.cases ?? 0} pinned places`} />
          <Tile label="Key points" value={pct(overall.points)} hint="of the reference, mode cases (judge)" />
          <Tile label="Right mode" value={pct(overall.mode_ok)} hint="the agent picked an accepted mode" />
          <Tile label="Claims backed" value={pct(study.claim_check.supported)} hint={`by their cited sources (${claimModel})`} />
          <Tile label="Study cost" value={money(study.cost.total, 2)} hint={`${secs(overall.seconds)} and ${money(overall.cost)} per answer`} />
        </div>
        <details className="text-xs text-zinc-600 dark:text-zinc-400">
          <summary className="cursor-pointer">How the study was run</summary>
          <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
            <dt className="font-medium">Agent</dt><dd>{agent?.model ?? '–'} (exploration {agent?.explore_effort ?? '–'}, answer {agent?.effort ?? '–'}), {study.setup.corpus === 'neon' ? 'hosted corpus' : `${study.setup.corpus} corpus`}</dd>
            <dt className="font-medium">Judge</dt><dd>{study.setup.judge} (key points, verdict, mode)</dd>
            <dt className="font-medium">Claim check</dt><dd>{study.claim_check.model}, compared with {study.setup.compare_model}</dd>
            <dt className="font-medium">Built</dt><dd>{study.built.slice(0, 10)}</dd>
            <dt className="font-medium">Result files</dt><dd className="font-mono">{study.setup.files.join(', ')}</dd>
          </dl>
        </details>
      </header>

      {study.findings.length > 0 && (
        <section aria-label="What it shows" className="space-y-2">
          <h2 className="text-base font-semibold text-zinc-900 dark:text-zinc-100">What it shows</h2>
          <div className="grid gap-3 lg:grid-cols-2">
            {study.findings.map((finding) => (
              <article key={finding.title} className="rounded-xl border border-zinc-200 p-4 dark:border-zinc-800">
                {finding.figure && <p className="text-xl font-semibold tabular-nums text-blue-700 dark:text-blue-300">{finding.figure}</p>}
                <h3 className="font-medium text-zinc-900 dark:text-zinc-100">{finding.title}</h3>
                <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">{finding.text}</p>
              </article>
            ))}
          </div>
        </section>
      )}

      <Card title="Do the four modes help?" about="The agent sorts each question into a mode, which steers its search; in this run each mode also had its own answer format. Three questions per mode, each asked twice; pinned cases also with the address typed.">
        <div className="grid items-start gap-6 2xl:grid-cols-[1fr_auto]">
          <div className="overflow-x-auto"><ModesTable study={study} /></div>
          <div className="space-y-1">
            <Confusion confusion={study.modes.confusion} accepted={study.modes.accepted} />
            <p className="max-w-sm text-xs text-zinc-500">Blue: a mode the case accepts (a verdict question that also asks how it is done accepts explain); red: one it does not.</p>
          </div>
        </div>
      </Card>

      {study.formats && (
        <Card title="One answer format or four?" about="The same questions answered with other answer formats: the Uppsala cases plus the hosted corpus's other cases (Vallentuna, Stockholm, the statutes). The mode guide steers the search either way; only the headings and citation rules change.">
          <Formats formats={study.formats} />
        </Card>
      )}

      {study.pins && (
        <Card title="With and without a pin" about={`The map-pin benchmark: ${study.pins.cases} Uppsala places with references locked before the agent ran, ${study.pins.answers} answers (judge ${study.pins.judge}).`}>
          <div className="overflow-x-auto"><PinPlace study={study} /></div>
          <h3 className="pt-2 text-sm font-medium text-zinc-800 dark:text-zinc-200">When the right move is to ask back</h3>
          <div className="overflow-x-auto"><AskBack pins={study.pins} /></div>
        </Card>
      )}

      <Card title="Claim check" about={`Each claim of an answer is put to ${study.claim_check.model} with the sources it cites (and the pinned place's data). The chat runs the same check under every answer.`}>
        <ClaimCheck claims={study.claim_check} compareModel={study.setup.compare_model} />
      </Card>

      {study.coverage && (
        <Card title="Document coverage" about="How much of what Uppsala publishes the corpus holds: every plan in force in the kommun's own plan layer, matched to the plan documents in the corpus, and the guidance pages a resident would need.">
          <Coverage coverage={study.coverage} />
        </Card>
      )}

      <Card title="Case by case" about="Every question with its reference and each answer the agent gave. Open a case to read the answers, the judge's comment and the claims the check flagged.">
        <CaseList cases={study.case_list} />
      </Card>
    </div>
  );
}
