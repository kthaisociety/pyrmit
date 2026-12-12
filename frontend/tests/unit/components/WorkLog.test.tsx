// Unit tests for components/WorkLog.tsx: what the agent did before it answered, live and once the answer is there.
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';

import WorkLog, { stepsFromTrace, type Step } from '@/components/WorkLog';
import { LanguageProvider } from '@/lib/i18n';

import { server } from '../../mocks/server';

const call = (name: string, input: object, result: string, extra: Partial<Step> = {}): Step[] => [
  { type: 'tool_call', name, input: JSON.stringify(input), done: true },
  { type: 'tool_result', name, result, done: true, ...extra },
];

const STEPS: Step[] = [
  ...call('find_kommun', { place: 'Storvreta' }, 'Uppsala (0380) – Uppsala län', { ms: 200 }),
  ...call('search', { query: 'komplementbostadshus' }, 'Eight passages', { chunks: 8, ms: 1400 }),
];

const show = (props: Parameters<typeof WorkLog>[0]) => render(<WorkLog {...props} />, { wrapper: LanguageProvider });

// The mark before a step that went wrong: an exclamation mark where the others have a check
const WARNING = '!';

afterEach(() => {
  vi.useRealTimers();
});

describe('while the agent works', () => {
  it('says that it is working and lists each step with what it asked and got', () => {
    /** A running answer shows "Working" and one line per tool call: the tool, its question, its result, its time. */
    show({ steps: STEPS, running: true, startedAt: Date.now() });

    expect(screen.getByText('Working')).toBeInTheDocument();
    expect(screen.getByText('Kommun')).toBeInTheDocument();
    expect(screen.getByText('Storvreta')).toBeInTheDocument();
    expect(screen.getByText('Uppsala (0380)')).toBeInTheDocument();
    expect(screen.getByText('“komplementbostadshus”')).toBeInTheDocument();
    expect(screen.getByText('8 passages')).toBeInTheDocument();
    expect(screen.getByText('1.4 s')).toBeInTheDocument();
  });

  it('keeps the latest six steps and brings the earlier ones on request', async () => {
    /** A long run shows its last six steps; one click shows the ones before. */
    const eight = Array.from({ length: 8 }, (_, index) =>
      call('law_section', { law: 'PBL', section: `${index + 1} §` }, 'Text')).flat();
    show({ steps: eight, running: true });

    expect(screen.queryByText('PBL 1 §')).not.toBeInTheDocument();
    expect(screen.getByText('PBL 8 §')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '+ 2 earlier steps' }));
    expect(screen.getByText('PBL 1 §')).toBeInTheDocument();
  });

  it('shows what went wrong with a call that failed', () => {
    /** A call the tool refused keeps the tool's own words, past the length other results are cut at, and gets a
     *  warning mark. */
    const refusal = 'Unknown chunk id c:4f2a91e0 (not in this corpus)';
    show({ steps: call('read', { chunk_id: 'c:4f2a91e0' }, refusal), running: true });

    expect(screen.getByText(refusal)).toBeInTheDocument();
    expect(screen.getByText(WARNING)).toBeInTheDocument();
  });

  it('cuts a long result that is no failure to its first words, with no warning mark', () => {
    /** A result of the same length the tool did not refuse is shortened, and its step keeps the check. */
    show({ steps: call('read', { chunk_id: 'c:4f2a91e0' }, 'Bygglov krävs inte för en komplementbyggnad'), running: true });

    expect(screen.getByText('Bygglov krävs inte för en komplementbygg…')).toBeInTheDocument();
    expect(screen.queryByText(WARNING)).not.toBeInTheDocument();
  });

  it("opens a step's full result when clicked", async () => {
    /** A step is a button: a click shows everything the tool answered, a second click folds it away. */
    const passage = '[c:9d1e55aa] En komplementbyggnad får uppföras utan bygglov.';
    show({ steps: call('search', { query: 'komplementbyggnad' }, `One passage\n${passage}`, { chunks: 1 }), running: true });
    expect(screen.queryByText(/En komplementbyggnad får uppföras/)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /Search/ }));
    expect(screen.getByText(/En komplementbyggnad får uppföras/)).toHaveTextContent(`One passage ${passage}`);

    await userEvent.click(screen.getByRole('button', { name: /Search/ }));
    expect(screen.queryByText(/En komplementbyggnad får uppföras/)).not.toBeInTheDocument();
  });

  it('marks a search with no result', () => {
    /** A search that found nothing says "no results" and gets the warning mark. */
    show({ steps: call('search', { query: 'vindkraftverk' }, 'No passages', { chunks: 0 }), running: true });

    expect(screen.getByText('no results')).toBeInTheDocument();
    expect(screen.getByText(WARNING)).toBeInTheDocument();
  });

  it('counts one passage in the singular', () => {
    /** A search with a single passage says "1 passage", and is no failure. */
    show({ steps: call('search', { query: 'attefall' }, 'One passage', { chunks: 1 }), running: true });

    expect(screen.getByText('1 passage')).toBeInTheDocument();
    expect(screen.queryByText(WARNING)).not.toBeInTheDocument();
  });

  it('counts the matches of a grep', () => {
    /** A grep shows its pattern between slashes and how many chunks matched. */
    show({ steps: call('grep', { pattern: 'nockhöjd', kommun: '0115' }, '3 matching chunks in Vallentuna\n[c:1] …'), running: true });

    expect(screen.getByText('/nockhöjd/')).toBeInTheDocument();
    expect(screen.getByText('3 matches')).toBeInTheDocument();
    expect(screen.queryByText(WARNING)).not.toBeInTheDocument();
  });

  it('marks a grep that matched nothing', () => {
    /** No matching chunk: "0 matches" with the warning mark. */
    show({ steps: call('grep', { pattern: 'vindkraft', kommun: '0115' }, '0 matching chunks in Vallentuna'), running: true });

    expect(screen.getByText('0 matches')).toBeInTheDocument();
    expect(screen.getByText(WARNING)).toBeInTheDocument();
  });

  it('counts the documents of a kommun', () => {
    /** A document listing shows the kommun asked about and how many documents came back. */
    show({ steps: call('list_documents', { kommun: 'Vallentuna' }, '12 documents (of 340)\n- Detaljplan Kårsta'), running: true });

    expect(screen.getByText('Vallentuna')).toBeInTheDocument();
    expect(screen.getByText('12 documents')).toBeInTheDocument();
  });

  it('marks a document listing that came back empty', () => {
    /** No document: "0 documents" with the warning mark. */
    show({ steps: call('list_documents', { kommun: 'Vallentuna' }, '0 documents'), running: true });

    expect(screen.getByText('0 documents')).toBeInTheDocument();
    expect(screen.getByText(WARNING)).toBeInTheDocument();
  });

  it('counts the plans found, not the plans the kommun has', () => {
    /** A plan lookup says how many plans it listed: the first number of "5 of 61 plans". */
    show({ steps: call('plans', { kommun: 'Uppsala' }, '5 of 61 plans in Uppsala\n- Del av Atle'), running: true });

    expect(screen.getByText('5 plans')).toBeInTheDocument();
    expect(screen.queryByText(WARNING)).not.toBeInTheDocument();
  });

  it('marks a plan lookup that found none', () => {
    /** No plan listed: "0 plans" with the warning mark. */
    show({ steps: call('plans', { kommun: 'Uppsala', query: 'vindkraft' }, '0 of 61 plans in Uppsala'), running: true });

    expect(screen.getByText('0 plans')).toBeInTheDocument();
    expect(screen.getByText(WARNING)).toBeInTheDocument();
  });

  it('names the plan whose rules were read and counts them', () => {
    /** A plan's rules: the step shows the plan's name in place of its id, and the number of rules. */
    const rules = 'Detaljplan för Kårsta (Vallentuna), status laga kraft 2010-03-05\n14 provisions:\n- e1 Största byggnadsarea';
    show({ steps: call('plan_rules', { plan_id: 'f41489' }, rules), running: true });

    expect(screen.getByText('Detaljplan för Kårsta')).toBeInTheDocument();
    expect(screen.queryByText('f41489')).not.toBeInTheDocument();
    expect(screen.getByText('14 rules')).toBeInTheDocument();
    expect(screen.queryByText(WARNING)).not.toBeInTheDocument();
  });

  it('marks a plan with no rules read from it', () => {
    /** A plan whose rules were never extracted says so, with the warning mark. */
    const rules = 'Detaljplan för Kårsta (Vallentuna), status laga kraft 2010-03-05\nNo provisions extracted for this plan.';
    show({ steps: call('plan_rules', { plan_id: 'f41489' }, rules), running: true });

    expect(screen.getByText('no rules extracted')).toBeInTheDocument();
    expect(screen.getByText(WARNING)).toBeInTheDocument();
  });

  it('shows the picture a map step looked at', async () => {
    /** A step that looked at a map area shows that picture under its line, fetched from the backend. */
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: () => 'blob:map', revokeObjectURL: () => {} }));
    show({ steps: call('view_map_area', { doc_id: 'pdf:0115:aa', around: '5:125' }, 'Map area around 5:125, page 1'), running: true });

    expect(screen.getByText('image')).toBeInTheDocument();
    expect(await screen.findByRole('img', { name: /around 5:125/ })).toBeInTheDocument();
  });

  it('shows no picture for a map step that failed', async () => {
    /** A map step the tool refused has nothing to show: the picture is not asked for. */
    let asked = 0;
    server.use(http.get('*/api/docs/tool-image', () => {
      asked += 1;
      return new HttpResponse(null, { status: 404 });
    }));
    show({ steps: call('view_map_area', { doc_id: 'pdf:0115:aa', around: '5:125' }, 'PDF file missing for pdf:0115:aa'), running: true });

    expect(screen.getByText(WARNING)).toBeInTheDocument();
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
    expect(asked).toBe(0);
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
  });

  it('lists a status step by its own words', () => {
    /** A status the stream sends ("Understanding your question") is a line of the log, not a tool call to open. */
    show({ steps: [{ type: 'thinking', label: 'Understanding your question', done: false }], running: true });

    expect(screen.getByText('Understanding your question')).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('counts the seconds while it works', () => {
    /** Beside "Working" a timer shows the seconds since the question was sent, and keeps counting. */
    vi.useFakeTimers();
    show({ steps: [], running: true, startedAt: Date.now() });
    expect(screen.getByText('0.0 s')).toBeInTheDocument();

    act(() => { vi.advanceTimersByTime(2500); });

    expect(screen.getByText('2.5 s')).toBeInTheDocument();
  });

  it('shows no timer when the start is not known', () => {
    /** An answer found already running (the chat was reopened) says "Working" without a time. */
    show({ steps: [], running: true });

    expect(screen.getByText('Working')).toBeInTheDocument();
    expect(screen.queryByText(/\d s$/)).not.toBeInTheDocument();
  });
});

describe('once the answer is there', () => {
  it('folds to one line with the time worked and the number of tool calls', () => {
    /** A finished answer shows "Worked for 7 s" and its tool calls, the steps folded away. */
    show({ steps: STEPS, running: false, workMs: 7200 });

    expect(screen.getByRole('button', { name: /Worked for 7 s/ })).toHaveTextContent('2 tool calls');
    expect(screen.queryByText('Storvreta')).not.toBeInTheDocument();
  });

  it('opens its steps when clicked', async () => {
    /** The line is a button: a click lists the steps again. */
    show({ steps: STEPS, running: false, workMs: 7200 });

    await userEvent.click(screen.getByRole('button', { name: /Worked for 7 s/ }));
    expect(screen.getByText('Storvreta')).toBeInTheDocument();
  });

  it('says "Worked for 1 s" for a shorter run', () => {
    /** A run of under a second is not rounded down to nothing. */
    show({ steps: STEPS, running: false, workMs: 300 });

    expect(screen.getByRole('button', { name: /Worked for 1 s/ })).toBeInTheDocument();
  });

  it('counts one tool call in the singular', () => {
    /** A single call is "1 tool call". */
    show({ steps: STEPS.slice(0, 2), running: false, workMs: 7200 });

    expect(screen.getByText('1 tool call')).toBeInTheDocument();
  });

  it('counts no tool call for a run of status steps only', () => {
    /** A status step is no tool call: the line gives the time worked alone. */
    show({ steps: [{ type: 'thinking', label: 'Understanding your question', done: true }], running: false, workMs: 2000 });

    expect(screen.getByRole('button', { name: 'Worked for 2 s' })).toBeInTheDocument();
  });

  it('is headed "Steps" when the time was not measured on this page', () => {
    /** An answer opened from the history has no time worked. */
    show({ steps: STEPS, running: false });

    expect(screen.getByRole('button', { name: /Steps/ })).toBeInTheDocument();
  });

  it('shows nothing for an answer that took no step', () => {
    /** No steps, nothing running: no line at all. */
    const { container } = show({ steps: [], running: false });

    expect(container).toBeEmptyDOMElement();
  });
});

describe('stepsFromTrace', () => {
  it('reads the tool calls of a saved trace as finished steps', () => {
    /** A reopened answer has no live steps: its saved trace gives each tool call and its result. */
    const steps = stepsFromTrace([
      { stage: 'call', data: { kind: 'llm', name: 'Explore turn 1' } },
      { stage: 'call', data: { kind: 'tool', tool: 'search', input: '{"query":"attefall"}', output: 'Found', matches: 3, duration_ms: 900 } },
    ]);

    expect(steps).toEqual([
      { type: 'tool_call', name: 'search', input: '{"query":"attefall"}', done: true },
      { type: 'tool_result', name: 'search', result: 'Found', chunks: 3, ms: 900, done: true },
    ]);
  });

  it('takes the tool from the call name in an older trace', () => {
    /** Traces saved before the tool was recorded name the call "search(…)": the tool is what stands before the bracket. */
    const steps = stepsFromTrace([
      { stage: 'call', data: { kind: 'tool', name: 'search(attefall)', input: '{"query":"attefall"}', output: 'Found', matches: 3 } },
    ]);

    expect(steps).toEqual([
      { type: 'tool_call', name: 'search', input: '{"query":"attefall"}', done: true },
      { type: 'tool_result', name: 'search', result: 'Found', chunks: 3, done: true },
    ]);
  });

  it('lists an older trace under the tool it called', () => {
    /** Such a trace shows in the log like any other: "Search", what it asked, how many passages. */
    const steps = stepsFromTrace([
      { stage: 'call', data: { kind: 'tool', name: 'search(attefall)', input: '{"query":"attefall"}', output: 'Found', matches: 3 } },
    ]);
    show({ steps, running: true });

    expect(screen.getByText('Search')).toBeInTheDocument();
    expect(screen.getByText('“attefall”')).toBeInTheDocument();
    expect(screen.getByText('3 passages')).toBeInTheDocument();
  });
});
