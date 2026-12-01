'use client';

import { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight, Loader2, MapPin } from 'lucide-react';
import { authFetch } from '@/lib/auth';
import { pct } from '@/components/BenchmarkOverview';

// "Uppsala case study": does the agent work on the kommun the hosted corpus knows best? Four modes, with and without a
// map pin, the claim check, and how much of what Uppsala publishes the corpus holds. Data: GET /api/benchmark/uppsala
// (backend agentic/uppsala_study.py, built into data/agentic/uppsala-study.json).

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
interface Flagged { case: string; condition: string; verdict: string; text: string }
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
  pins: { answers: number; cases: number; judge: string; conditions: Record<string, PinCondition>; claims: Record<string, Claims> } | null;
  claim_check: Claims & { model: string; compare: null | { claims: number; agree: number; both_supported: number; only_study_supported: number; only_other_supported: number; both_flagged: number; other_support: number }; examples: Flagged[] };
  coverage: null | {
    plan_layer: { source: string; fetched: string; complete: boolean; count: number };
    plans: { plans: number; with_documents: number; with_plankarta: number; with_planbeskrivning: number; readable: number; documents: number; documents_ocr: number; by_decade: Record<string, { plans: number; with_documents: number; readable: number }> };
    documents: { total: number; chunks: number; by_type: Record<string, number> };
    guidance: { topic: string; documents: number; examples: string[] }[];
  };
  case_list: CaseEntry[];
  findings: { title: string; text: string }[];
}

const TASKS = ['verdict', 'explain', 'propose', 'develop'] as const;
const TASK_LABEL: Record<string, string> = { verdict: 'Verdict', explain: 'Explain', propose: 'Propose', develop: 'Develop' };
const TASK_ABOUT: Record<string, string> = {
  verdict: 'a defined project at a known place: is it allowed?',
  explain: 'how a rule, procedure or fee works',
  propose: 'where in the kommun a project could go',
  develop: 'what could block an idea and how to make it work',
};
const CONDITION_LABEL: Record<string, string> = {
  plain: 'No pin, no place needed', pin: 'Place pinned on the map', address: 'Address typed, nothing pinned',
  vague: 'No pin, no place named', conflict: 'Pin on one place, question names another',
  general: 'General question, no pin', general_pin: 'General question, place pinned',
};
// What a right answer does under each pin-benchmark condition
const CONDITION_EXPECT: Record<string, string> = {
  pin: 'answers for the pinned property', address: 'finds the place in the corpus or asks to pin it',
  vague: 'asks which place', conflict: 'asks which place is meant', general: 'answers generally, may offer a pin',
  general_pin: 'answers generally without dragging in the plan',
};

function num(value: number | null | undefined, digits = 1): string {
  return value === null || value === undefined ? '–' : value.toFixed(digits);
}
function secs(value: number | null | undefined): string {
  return value === null || value === undefined ? '–' : `${Math.round(value)} s`;
}
function money(value: number | null | undefined, digits = 3): string {
  return value === null || value === undefined ? '–' : `$${value.toFixed(digits)}`;
}

function Tile({ label, value, hint }: { label: string; value: string; hint: string }) {
  return (
    <div className="rounded-xl border border-zinc-200 px-4 py-3 dark:border-zinc-700">
      <p className="text-[11px] uppercase tracking-wide text-zinc-500">{label}</p>
      <p className="text-2xl font-semibold tabular-nums text-zinc-900 dark:text-zinc-100">{value}</p>
      <p className="text-[11px] text-zinc-500">{hint}</p>
    </div>
  );
}

function Section({ title, about, children }: { title: string; about: string; children: React.ReactNode }) {
  return (
    <section className="space-y-2" aria-label={title}>
      <h2 className="text-base font-semibold text-zinc-900 dark:text-zinc-100">{title}</h2>
      <p className="max-w-3xl text-xs text-zinc-600 dark:text-zinc-400">{about}</p>
      {children}
    </section>
  );
}

const TH = 'py-1 pr-4 font-medium';
const TD = 'py-1 pr-4 tabular-nums';

function ModesTable({ study }: { study: UppsalaStudy }) {
  const ablation = study.modes.ablation;
  return (
    <table className="w-full max-w-4xl text-left text-xs">
      <thead className="text-zinc-500">
        <tr>
          <th className={TH}>Mode</th><th className={TH}>Answers</th><th className={TH}>Mode recognised</th>
          <th className={TH}>Key points</th>{ablation && <th className={TH}>Key points, one format</th>}
          <th className={TH}>Claims backed</th><th className={TH}>Time</th><th className={TH}>Cost</th>
        </tr>
      </thead>
      <tbody>
        {TASKS.map((task) => {
          const s = study.modes.by_task[task];
          const single = ablation?.by_task[task];
          return (
            <tr key={task} className="border-t border-zinc-200 dark:border-zinc-800">
              <td className="py-1 pr-4"><b>{TASK_LABEL[task]}</b> <span className="text-zinc-500">· {TASK_ABOUT[task]}</span></td>
              <td className={TD}>{s.answers}</td>
              <td className={TD}>{pct(s.mode_ok)}</td>
              <td className={TD}>{pct(s.points)}</td>
              {ablation && <td className={TD}>{pct(single?.single.points)} <span className="text-zinc-500">vs {pct(single?.modes.points)}</span></td>}
              <td className={TD}>{pct(s.claim_support)}</td>
              <td className={TD}>{secs(s.seconds)}</td>
              <td className={TD}>{money(s.cost)}</td>
            </tr>
          );
        })}
        <tr className="border-t-2 border-zinc-300 font-medium dark:border-zinc-700">
          <td className="py-1 pr-4">All modes</td>
          <td className={TD}>{study.modes.overall.answers}</td>
          <td className={TD}>{pct(study.modes.overall.mode_ok)}</td>
          <td className={TD}>{pct(study.modes.overall.points)}</td>
          {ablation && <td className={TD}>{pct(ablation.overall.single.points)} <span className="text-zinc-500">vs {pct(ablation.overall.modes.points)}</span></td>}
          <td className={TD}>{pct(study.modes.overall.claim_support)}</td>
          <td className={TD}>{secs(study.modes.overall.seconds)}</td>
          <td className={TD}>{money(study.modes.overall.cost)}</td>
        </tr>
      </tbody>
    </table>
  );
}

// A chosen mode is green when the case accepts it (a verdict question that asks "how" also accepts explain), red otherwise
function Confusion({ confusion, accepted }: { confusion: Record<string, Record<string, number>>; accepted?: Record<string, Record<string, boolean>> }) {
  const chosen = Array.from(new Set(Object.values(confusion).flatMap((row) => Object.keys(row))));
  return (
    <table className="text-left text-xs" aria-label="Expected mode against the mode the agent chose">
      <thead className="text-zinc-500">
        <tr><th className={TH}>Expected ↓ / chosen →</th>{chosen.map((mode) => <th key={mode} className={TH}>{TASK_LABEL[mode] ?? mode}</th>)}</tr>
      </thead>
      <tbody>
        {TASKS.map((task) => (
          <tr key={task} className="border-t border-zinc-200 dark:border-zinc-800">
            <td className="py-1 pr-4 font-medium">{TASK_LABEL[task]}</td>
            {chosen.map((mode) => {
              const count = confusion[task]?.[mode] ?? 0;
              const ok = accepted?.[task]?.[mode] ?? mode === task;
              return <td key={mode} className={`${TD} ${count && ok ? 'font-semibold text-emerald-700 dark:text-emerald-400' : count ? 'text-red-700 dark:text-red-400' : 'text-zinc-400'}`}>{count || '·'}</td>;
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function PinTables({ study }: { study: UppsalaStudy }) {
  const pinned = study.modes.by_condition;
  return (
    <div className="space-y-4">
      {(pinned.pin || pinned.address) && (
        <div>
          <p className="mb-1 text-xs font-medium text-zinc-700 dark:text-zinc-300">The four mode questions about one property, asked both ways</p>
          <table className="w-full max-w-3xl text-left text-xs">
            <thead className="text-zinc-500">
              <tr><th className={TH}>Condition</th><th className={TH}>Answers</th><th className={TH}>Asked back</th><th className={TH}>Key points</th><th className={TH}>Claims backed</th><th className={TH}>Time</th></tr>
            </thead>
            <tbody>
              {(['pin', 'address'] as const).filter((c) => pinned[c]).map((condition) => {
                const s = pinned[condition];
                return (
                  <tr key={condition} className="border-t border-zinc-200 dark:border-zinc-800">
                    <td className="py-1 pr-4">{CONDITION_LABEL[condition]}</td>
                    <td className={TD}>{s.answers}</td><td className={TD}>{s.asked}</td>
                    <td className={TD}>{pct(s.points)}</td><td className={TD}>{pct(s.claim_support)}</td><td className={TD}>{secs(s.seconds)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {study.pins && (
        <div>
          <p className="mb-1 text-xs font-medium text-zinc-700 dark:text-zinc-300">
            Map-pin benchmark: {study.pins.cases} Uppsala places, {study.pins.answers} answers, references locked before the agent ran (judge {study.pins.judge})
          </p>
          <table className="w-full text-left text-xs">
            <thead className="text-zinc-500">
              <tr>
                <th className={TH}>Condition</th><th className={TH}>Right move</th><th className={TH}>Answers</th><th className={TH}>Key points</th>
                <th className={TH}>Place facts named</th><th className={TH}>Wrong-place claims</th><th className={TH}>Asked / offered pin</th>
                <th className={TH}>Claims backed</th><th className={TH}>Time</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(study.pins.conditions).map(([condition, s]) => (
                <tr key={condition} className="border-t border-zinc-200 dark:border-zinc-800">
                  <td className="py-1 pr-4">{CONDITION_LABEL[condition] ?? condition}<br /><span className="text-zinc-500">{CONDITION_EXPECT[condition]}</span></td>
                  <td className={TD}>{pct(s.asks_ok)}</td><td className={TD}>{s.answers}</td><td className={TD}>{pct(s.points)}</td>
                  <td className={TD}>{pct(s.facts)}</td><td className={TD}>{num(s.wrong_place, 2)}</td>
                  <td className={TD}>{pct(s.asks)} / {pct(s.offers_pin)}</td>
                  <td className={TD}>{pct(study.pins?.claims[condition]?.supported ?? s.claim_support)}</td><td className={TD}>{secs(s.seconds)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function ClaimCheck({ claims }: { claims: UppsalaStudy['claim_check'] }) {
  const compare = claims.compare;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-6 text-xs">
        <p><b className="text-lg tabular-nums">{pct(claims.supported)}</b> of {claims.claims} claims backed by their cited sources</p>
        <p><b className="text-lg tabular-nums">{pct(claims.unsupported)}</b> cited but not backed</p>
        <p><b className="text-lg tabular-nums">{pct(claims.uncited)}</b> stated as fact without a source</p>
        {claims.failed > 0 && <p className="text-amber-700">{claims.failed} checks could not run</p>}
      </div>
      {compare && (
        <p className="max-w-3xl text-xs text-zinc-600 dark:text-zinc-400">
          The same {compare.claims} claims put to Jev (the chat&apos;s default checker): the two models agree on {pct(compare.agree)} of them.
          Jev backs {pct(compare.other_support)}; {compare.only_other_supported} claims only Jev backs, {compare.only_study_supported} only {claims.model.split('/').pop()} backs.
        </p>
      )}
      {claims.examples.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer text-zinc-600 dark:text-zinc-400">Examples of flagged claims ({claims.examples.length})</summary>
          <ul className="mt-1 space-y-1">
            {claims.examples.map((example, i) => (
              <li key={i} className="rounded-lg bg-zinc-50 px-3 py-1.5 dark:bg-zinc-900">
                <span className={`mr-2 rounded px-1.5 py-0.5 text-[10px] font-medium ${example.verdict === 'uncited' ? 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300' : 'bg-red-100 text-red-700 dark:bg-red-950 dark:text-red-300'}`}>{example.verdict === 'uncited' ? 'no source' : 'not backed'}</span>
                <span className="text-zinc-700 dark:text-zinc-300">{example.text}</span>
                <span className="ml-2 font-mono text-[10px] text-zinc-500">{example.case} · {example.condition}</span>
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
  return (
    <div className="space-y-4">
      <div className="grid max-w-4xl grid-cols-2 gap-3 md:grid-cols-4">
        <Tile label="Plans in force" value={String(plans.plans)} hint={`${coverage.plan_layer.source}'s plan layer, ${coverage.plan_layer.fetched}${coverage.plan_layer.complete ? ', complete' : ''}`} />
        <Tile label="With documents" value={pct(plans.with_documents / plans.plans)} hint={`${plans.with_documents} plans have their PDFs in the corpus`} />
        <Tile label="With a plankarta" value={pct(plans.with_plankarta / plans.plans)} hint={`${plans.with_planbeskrivning} also have a planbeskrivning`} />
        <Tile label="Scans read by OCR" value={pct(plans.documents ? plans.documents_ocr / plans.documents : null)} hint={`${plans.documents_ocr} of ${plans.documents} plan documents`} />
      </div>
      <div>
        <p className="mb-1 text-xs font-medium text-zinc-700 dark:text-zinc-300">Plans with documents, by decade of legal force</p>
        <div className="max-w-2xl space-y-1" role="list">
          {Object.entries(plans.by_decade).map(([decade, d]) => {
            const share = d.plans ? d.with_documents / d.plans : 0;
            return (
              <div key={decade} role="listitem" className="flex items-center gap-2 text-xs" title={`${decade}: ${d.with_documents} of ${d.plans} plans have documents in the corpus`}>
                <span className="w-24 shrink-0 text-zinc-600 dark:text-zinc-400">{decade}</span>
                <div className="h-3 flex-1 rounded bg-zinc-100 dark:bg-zinc-800">
                  <div className="h-3 rounded bg-blue-600 dark:bg-blue-500" style={{ width: `${Math.round(share * 100)}%` }} />
                </div>
                <span className="w-32 shrink-0 tabular-nums text-zinc-700 dark:text-zinc-300">{pct(share)} <span className="text-zinc-500">({d.with_documents}/{d.plans})</span></span>
              </div>
            );
          })}
        </div>
      </div>
      <div className="grid max-w-4xl gap-4 md:grid-cols-2">
        <div>
          <p className="mb-1 text-xs font-medium text-zinc-700 dark:text-zinc-300">Guidance a resident asks about (documents by title)</p>
          <table className="w-full text-left text-xs">
            <tbody>
              {coverage.guidance.map((topic) => (
                <tr key={topic.topic} className="border-t border-zinc-200 dark:border-zinc-800" title={topic.examples.join(' · ')}>
                  <td className="py-1 pr-3">{topic.topic}</td>
                  <td className={`py-1 tabular-nums ${topic.documents ? '' : 'font-medium text-red-700 dark:text-red-400'}`}>{topic.documents ? `${topic.documents} doc${topic.documents > 1 ? 's' : ''}` : 'missing'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div>
          <p className="mb-1 text-xs font-medium text-zinc-700 dark:text-zinc-300">Uppsala in the corpus: {coverage.documents.total} documents, {coverage.documents.chunks} chunks</p>
          <table className="w-full text-left text-xs">
            <tbody>
              {Object.entries(coverage.documents.by_type).map(([type, count]) => (
                <tr key={type} className="border-t border-zinc-200 dark:border-zinc-800"><td className="py-1 pr-3">{type}</td><td className="py-1 tabular-nums">{count}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

function AnswerLine({ answer, single }: { answer: CaseAnswer; single?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="rounded-lg border border-zinc-200 dark:border-zinc-700">
      <button onClick={() => setOpen(!open)} className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs">
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        <span className="text-zinc-500">{single ? 'one format' : `run ${answer.repeat + 1}`}</span>
        {answer.asked ? <span className="text-amber-700 dark:text-amber-400">asked the user back</span> : (
          <span className="text-zinc-700 dark:text-zinc-300">
            mode {answer.mode ?? '–'}{answer.mode_ok === false ? ' (wrong)' : ''} · key points {pct(answer.points)} · claims backed {pct(answer.claim_support)}
            {answer.verdict_ok !== null && answer.verdict_ok !== undefined ? ` · verdict ${answer.verdict_ok ? 'right' : 'wrong'}` : ''}
          </span>
        )}
        <span className="ml-auto text-zinc-500">{secs(answer.seconds)} · {money(answer.cost, 4)}</span>
      </button>
      {open && (
        <div className="space-y-2 border-t border-zinc-200 px-3 py-2 text-xs dark:border-zinc-700">
          {answer.comment && <p className="italic text-zinc-600 dark:text-zinc-400">Judge: {answer.comment}</p>}
          {answer.asked && answer.questions?.length ? <ul className="ml-4 list-disc">{answer.questions.map((q, i) => <li key={i}>{q}</li>)}</ul> : null}
          {answer.answer && <pre className="max-h-96 overflow-auto whitespace-pre-wrap font-sans text-zinc-700 dark:text-zinc-300">{answer.answer}</pre>}
          {answer.flagged.length > 0 && (
            <div><b>Flagged by the claim check</b>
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
    <div className="space-y-1">
      {cases.map((entry) => {
        const key = `${entry.id}:${entry.condition}`;
        const points = entry.answers.map((a) => a.points).filter((p): p is number => p !== null);
        const mean = points.length ? points.reduce((a, b) => a + b, 0) / points.length : null;
        return (
          <div key={key} className="rounded-xl border border-zinc-200 dark:border-zinc-700">
            <button onClick={() => setOpen(open === key ? null : key)} className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs">
              {open === key ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              <span className="w-16 shrink-0 rounded-full bg-violet-100 px-2 py-0.5 text-center text-[11px] font-medium text-violet-700 dark:bg-violet-950/60 dark:text-violet-300">{TASK_LABEL[entry.task]}</span>
              {entry.pin ? <MapPin size={13} className="shrink-0 text-blue-600" aria-label="pinned" /> : <span className="w-[13px] shrink-0" />}
              <span className="min-w-0 flex-1 truncate text-zinc-800 dark:text-zinc-200">{entry.question}</span>
              <span className="shrink-0 text-zinc-500">{CONDITION_LABEL[entry.condition]} · key points {pct(mean)}</span>
            </button>
            {open === key && (
              <div className="space-y-2 border-t border-zinc-200 px-4 py-3 text-xs dark:border-zinc-700">
                {entry.pin && <p className="text-zinc-600 dark:text-zinc-400">Pinned: {entry.pin.label}</p>}
                <div><b>Expected key points</b>
                  <ul className="ml-4 list-disc text-zinc-700 dark:text-zinc-300">{entry.key_points.map((p, i) => <li key={i}>{p}</li>)}</ul>
                </div>
                {entry.anchors.length > 0 && <p><b>Places the plans designate</b>: {entry.anchors.join(', ')}</p>}
                {entry.source && <p className="text-zinc-500">Reference: {entry.source}</p>}
                <div className="space-y-1">
                  {entry.answers.map((answer, i) => <AnswerLine key={`a${i}`} answer={answer} />)}
                  {entry.single.map((answer, i) => <AnswerLine key={`s${i}`} answer={answer} single />)}
                </div>
              </div>
            )}
          </div>
        );
      })}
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
  if (!study) return <Loader2 size={18} className="mx-auto mt-10 animate-spin text-zinc-400" aria-label="Loading" />;
  const overall = study.modes.overall;
  const agent = study.setup.agent;
  return (
    <div className="space-y-8 pb-12">
      <section className="space-y-3">
        <div>
          <h2 className="text-lg font-semibold text-zinc-900 dark:text-zinc-100">Uppsala case study</h2>
          <p className="max-w-3xl text-sm text-zinc-600 dark:text-zinc-400">
            Uppsala is the kommun the hosted corpus knows best (plan layer, map pin, {study.coverage?.documents.total ?? '–'} documents).
            The agent answered {study.answers} questions about it, in the four answer modes, with and without a place pinned on the map;
            every answer was graded against a reference written before the run and its claims checked against the sources it cites.
          </p>
        </div>
        <div className="grid max-w-5xl grid-cols-2 gap-3 md:grid-cols-5">
          <Tile label="Answers" value={String(study.answers)} hint={`${study.cases} mode cases + ${study.pins?.cases ?? 0} pinned places`} />
          <Tile label="Key points" value={pct(overall.points)} hint="of the reference, mode cases (judge)" />
          <Tile label="Right mode" value={pct(overall.mode_ok)} hint="the agent picked the case's mode" />
          <Tile label="Claims backed" value={pct(study.claim_check.supported)} hint={`by their sources (${study.claim_check.model.split('/').pop()})`} />
          <Tile label="Study cost" value={money(study.cost.total, 2)} hint={`${secs(overall.seconds)} and ${money(overall.cost)} per answer`} />
        </div>
        <p className="text-[11px] text-zinc-500">
          Agent {agent?.model ?? '–'} (explore {agent?.explore_effort ?? '–'}, answer {agent?.effort ?? '–'}) on the {study.setup.corpus === 'neon' ? 'hosted' : study.setup.corpus} corpus ·
          judge {study.setup.judge} · claim check {study.claim_check.model} · built {study.built.slice(0, 10)} · files {study.setup.files.join(', ')}
        </p>
      </section>

      {study.findings.length > 0 && (
        <Section title="What it shows" about="Our reading of the numbers below.">
          <ul className="max-w-3xl space-y-2">
            {study.findings.map((finding) => (
              <li key={finding.title} className="rounded-xl bg-zinc-50 px-4 py-2 text-sm dark:bg-zinc-900">
                <b className="text-zinc-900 dark:text-zinc-100">{finding.title}.</b> <span className="text-zinc-700 dark:text-zinc-300">{finding.text}</span>
              </li>
            ))}
          </ul>
        </Section>
      )}

      <Section title="Do the four modes help?" about="The agent classifies each question (answer_ready) and answers in that mode's format. Three questions per mode; the one-format column re-ran the same questions with the mode formats and guide replaced by a single answer format.">
        <ModesTable study={study} />
        <div className="pt-2"><Confusion confusion={study.modes.confusion} accepted={study.modes.accepted} /></div>
      </Section>

      <Section title="With and without a pin" about="The same question about one property, with the place pinned (the place card goes to the agent, as in the chat) or with only the address typed; and the map-pin benchmark's conditions, where the right move is sometimes to ask.">
        <PinTables study={study} />
      </Section>

      <Section title="Claim check" about={`Each claim of an answer is put to the decision model ${study.claim_check.model} with the sources it cites (and the pinned place's data); this is the check the chat shows under every answer.`}>
        <ClaimCheck claims={study.claim_check} />
      </Section>

      {study.coverage && (
        <Section title="Document coverage" about="How much of what Uppsala publishes the corpus holds: every plan in force in the kommun's own plan layer, matched to the plan documents in the corpus, and the guidance pages a resident would need.">
          <Coverage coverage={study.coverage} />
        </Section>
      )}

      <Section title="Case by case" about="Every question with its reference and each answer the agent gave (click to read it, with the judge's comment and the claims the check flagged).">
        <CaseList cases={study.case_list} />
      </Section>
    </div>
  );
}
