// Component tests for components/BenchmarkUppsala.tsx: the Uppsala case study tab of the Benchmark view.
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';

import BenchmarkUppsala, { type Stats, type UppsalaStudy } from '@/components/BenchmarkUppsala';

import { server } from '../../mocks/server';

function stats(points: number, extra: Partial<Stats> = {}): Stats {
  return {
    answers: 6, asked: 0, errors: 0, points, mode_ok: 1, verdict_ok: null, anchors: null, proposals_sourced: null,
    evidence: 0.8, unsupported: 0.5, claim_support: 0.7, seconds: 40, first_token_s: 30, cost: 0.01, tool_calls: 12, ...extra,
  };
}

const ANSWER = {
  repeat: 0, mode: 'explain', mode_ok: true, points: 0.9, verdict: null, verdict_ok: null, claim_support: 0.8,
  seconds: 33, cost: 0.0058, comment: 'Covers every point.', answer: '**Answer:** A förhandsbesked is binding for two years.',
  flagged: [{ text: 'It costs 25 300 kr.', verdict: 'uncited' }],
};

const STUDY: UppsalaStudy = {
  built: '2026-12-01T20:00:00',
  setup: { agent: { model: 'openai/gpt-6-luna', effort: 'medium', explore_effort: 'medium' }, judge: 'xiaomi/mimo-v2.6-flash', claim_model: 'liquid/d1.3-ultra', compare_model: 'typesafe/jev-1.14', corpus: 'neon', files: ['uppsala-modes-x.json'] },
  cost: { modes: 0.4, single: 0.15, pins: 0.3, total: 1.2 },
  cases: 12,
  answers: 90,
  modes: {
    overall: stats(0.72, { mode_ok: 0.9 }),
    by_task: { verdict: stats(0.7), explain: stats(0.8), propose: stats(0.6, { mode_ok: 0.5 }), develop: stats(0.75) },
    by_condition: { plain: stats(0.7), pin: stats(0.8, { answers: 8 }), address: stats(0.6, { answers: 8, asked: 2 }) },
    confusion: { verdict: { verdict: 6 }, explain: { explain: 6 }, propose: { propose: 3, explain: 3 }, develop: { develop: 6 } },
    ablation: {
      overall: { modes: stats(0.72), single: stats(0.65) },
      by_task: { verdict: { modes: stats(0.7), single: stats(0.7) }, explain: { modes: stats(0.8), single: stats(0.8) }, propose: { modes: stats(0.6), single: stats(0.4) }, develop: { modes: stats(0.75), single: stats(0.6) } },
    },
  },
  formats: {
    modes: { overall: stats(0.75), by_task: {}, points_vs_base: null, claims_vs_base: null },
    'hybrid-cite-v2': {
      overall: stats(0.76), by_task: {},
      points_vs_base: { pairs: 35, mean: 0.75, base: 0.75, diff: 0, low: -0.04, high: 0.03 },
      claims_vs_base: { pairs: 35, mean: 0.66, base: 0.58, diff: 0.08, low: 0.03, high: 0.14 },
    },
  },
  pins: {
    answers: 46, cases: 15, judge: 'xiaomi/mimo-v2.6-flash',
    conditions: {
      pin: { answers: 30, errors: 0, points: 0.74, facts: 0.52, wrong_place: 0, unsupported: 0.4, asks: 0, asks_ok: 1, offers_pin: 0, seconds: 45, cost: 0.008 },
      address: { answers: 30, errors: 0, points: 0.41, facts: 0.1, wrong_place: 0.1, unsupported: 0.3, asks: 0.24, asks_ok: 0.24, offers_pin: 0.03, seconds: 55, cost: 0.01 },
      vague: { answers: 5, errors: 0, points: null, facts: null, wrong_place: 0, unsupported: 0, asks: 1, asks_ok: 1, offers_pin: 0, seconds: 10, cost: 0.002 },
    },
    claims: { vague: { answers: 0, claims: 0, supported: null, unsupported: null, uncited: null, failed: 0 } },
  },
  locate: {
    answers: 30, cases: 15, judge: 'xiaomi/mimo-v2.6-flash',
    claims: { address: { answers: 30, claims: 206, supported: 0.7, unsupported: 0.24, uncited: 0.06, failed: 0 } },
    conditions: { address: { answers: 30, errors: 0, points: 0.77, facts: 0.82, wrong_place: 0.07, unsupported: 0.3, asks: 0, asks_ok: 0, offers_pin: 0, seconds: 41, cost: 0.009 } },
  },
  claim_check: {
    model: 'liquid/d1.3-ultra', answers: 80, claims: 600, supported: 0.7, unsupported: 0.2, uncited: 0.1, failed: 0,
    compare: { claims: 600, agree: 0.85, both_supported: 400, only_study_supported: 20, only_other_supported: 70, both_flagged: 110, other_support: 0.78 },
    examples: [{ case: 'explain-uppsala-forhandsbesked', condition: 'plain', verdict: 'unsupported', text: 'The fee is 9 500 kr.' }],
  },
  coverage: {
    plan_layer: { source: 'Uppsala kommun', fetched: '2026-10-25', complete: true, count: 1377 },
    plans: { plans: 1377, with_documents: 1234, with_plankarta: 1225, with_planbeskrivning: 1194, readable: 1234, documents: 2497, documents_ocr: 2067, by_decade: { '2010s': { plans: 180, with_documents: 135, readable: 135 }, '2020s': { plans: 85, with_documents: 15, readable: 15 } } },
    documents: { total: 6658, chunks: 93298, by_type: { detaljplan: 5725 } },
    guidance: [{ topic: 'Förhandsbesked', documents: 2, examples: ['Förhandsbesked - Uppsala kommun'] }, { topic: 'Detaljplan process / planbesked', documents: 0, examples: [] }],
  },
  case_list: [{ id: 'explain-uppsala-forhandsbesked', task: 'explain', condition: 'plain', question: 'What is a förhandsbesked in Uppsala kommun?', pin: null, key_points: ['Binding for two years.'], anchors: [], source: 'uppsala.se', answers: [ANSWER], single: [] }],
  findings: [{ figure: '72 %', title: 'The agent works on Uppsala', text: 'Key points 72 %.' }],
};

function serve(body: UppsalaStudy | null = STUDY) {
  server.use(http.get('*/api/benchmark/uppsala', () => (body ? HttpResponse.json(body) : new HttpResponse(null, { status: 404 }))));
}

describe('BenchmarkUppsala', () => {
  it('opens on the headline numbers and the reading of them', async () => {
    serve();
    render(<BenchmarkUppsala />);
    expect(await screen.findByText('Uppsala case study')).toBeInTheDocument();
    expect(screen.getByText('of the reference, mode cases (judge)').parentElement).toHaveTextContent('Key points72 %');
    expect(screen.getByText('$1.20')).toBeInTheDocument(); // study cost
    expect(within(screen.getByRole('region', { name: 'What it shows' })).getByText(/Key points 72 %/)).toBeInTheDocument();
  });

  it('scores each mode, shows the mode confusion and compares the answer formats', async () => {
    serve();
    render(<BenchmarkUppsala />);
    const modes = await screen.findByRole('region', { name: 'Do the four modes help?' });
    const propose = within(modes).getAllByRole('row').find((row) => row.textContent?.startsWith('Propose'));
    expect(propose).toHaveTextContent('50 %'); // mode recognised
    expect(propose).toHaveTextContent('60 %'); // key points
    const formats = screen.getByRole('region', { name: 'One answer format or four?' });
    const shared = within(formats).getAllByRole('row').find((row) => row.textContent?.startsWith('Shared format v2'));
    expect(shared).toHaveTextContent('+8 [+3, +14]'); // claims backed, interval above zero
    expect(shared).toHaveTextContent('±0 [−4, +3]'); // key points unchanged
    const confusion = within(modes).getByRole('table', { name: /Expected mode against/ });
    // columns: verdict, explain, propose, develop; half the propose questions were taken for explain ones
    expect(within(confusion).getAllByRole('row')[3]).toHaveTextContent('Propose·33·');
  });

  it('shows the pin conditions, the claim check against Jev, and the coverage gaps', async () => {
    serve();
    render(<BenchmarkUppsala />);
    const pins = await screen.findByRole('region', { name: 'With and without a pin' });
    const typed = within(pins).getAllByRole('row').find((row) => row.textContent?.startsWith('Address typed, nothing pinned'));
    expect(typed).toHaveTextContent('41 %');
    const located = within(pins).getAllByRole('row').find((row) => row.textContent?.startsWith('Address typed, looked up'));
    expect(located).toHaveTextContent('82 %'); // place facts named once the address is looked up
    expect(located).toHaveTextContent('70 %'); // claims backed, the place found counting as a source
    expect(within(pins).getByText('asks which place')).toBeInTheDocument();
    const claims = screen.getByRole('region', { name: 'Claim check' });
    expect(claims).toHaveTextContent('agree on 85 %');
    const coverage = screen.getByRole('region', { name: 'Document coverage' });
    expect(within(coverage).getByTitle(/2020s: 15 of 85 plans/)).toHaveTextContent('18 %');
    expect(within(coverage).getByText('missing')).toBeInTheDocument();
  });

  it('opens a case to read an answer with the claims the check flagged', async () => {
    serve();
    render(<BenchmarkUppsala />);
    const list = await screen.findByRole('region', { name: 'Case by case' });
    await userEvent.click(within(list).getByText('What is a förhandsbesked in Uppsala kommun?'));
    await userEvent.click(within(list).getByText(/run 1/));
    expect(within(list).getByText(/binding for two years\./)).toBeInTheDocument();
    expect(within(list).getByText('no source: It costs 25 300 kr.')).toBeInTheDocument();
  });

  it('says when the study has not been built', async () => {
    serve(null);
    render(<BenchmarkUppsala />);
    expect(await screen.findByText('The Uppsala case study has not been built yet.')).toBeInTheDocument();
  });
});
