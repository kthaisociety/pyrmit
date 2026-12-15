// Component tests for components/PipelineBrowser.tsx.
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, vi } from 'vitest';

import PipelineBrowser from '@/components/PipelineBrowser';
import type { Role } from '@/lib/roles';

import { server } from '../../mocks/server';

function servePage(page: object) {
  server.use(http.get('*/api/pipeline', () => HttpResponse.json(page)));
}

/** The page of an install that serves the Neon extract: the national corpus's, as saved where it was built. */
function showSnapshot() {
  servePage({ corpus: 'data', steps: [], snapshot: { built: '2026-11-01' } });
  render(<PipelineBrowser onBack={vi.fn()} />);
}

/** A page with one numbered step and the costs card beside it. */
function showCosts() {
  const card = (id: string, title: string, step?: number) => ({
    id, ...(step ? { step } : {}), title, what: '', measure: '', status: { level: 'info', label: 'ok' },
    flow: { value: 1, caption: '' }, tiles: [], sections: [],
  });
  servePage({
    corpus: 'data', steps: [card('crawl', 'Crawl the sites', 1)], costs: card('costs', 'Whole pipeline: time and cost'),
  });
  render(<PipelineBrowser onBack={vi.fn()} />);
}

const TOOLS_STEP = {
  id: 'tools', step: 6, title: 'Search: the tools', what: '', measure: '',
  status: { level: 'info', label: 'ok', note: '' }, flow: { value: 1, caption: '' }, tiles: [],
  sections: [
    { title: 'Time per tool (seconds)', summary: '' },
    { title: 'Search quality (retrieval evaluation)', summary: '', search_test: true },
  ],
};

/** The view as `role` sees it, with the search step opened. */
async function openSearchStep(role?: Role) {
  servePage({ corpus: 'data', steps: [TOOLS_STEP] });
  const user = userEvent.setup();
  render(<PipelineBrowser onBack={vi.fn()} role={role} />);
  await user.click(await screen.findByRole('heading', { name: 'Search: the tools' }));
  return user;
}

/** The server has no search test run yet. */
function serveNoRun() {
  server.use(http.get('*/api/pipeline/search-test', () => HttpResponse.json(null)));
}

const startButton = () => screen.queryByRole('button', { name: 'Run search test' });

describe('PipelineBrowser', () => {
  it('says the numbers are the national corpus when this install serves the Neon extract', async () => {
    /** The other developers have no corpus: the backend sends the national page, measured where it is built. */
    showSnapshot();

    expect(await screen.findByText('national corpus, measured on 2026-11-01')).toBeInTheDocument();
  });

  it('says the searches of such an install run on the extract', async () => {
    showSnapshot();

    expect(await screen.findByText(/searches an extract of it hosted on Neon/)).toBeInTheDocument();
  });

  it('names the corpus it measures live otherwise', async () => {
    servePage({ corpus: 'data', steps: [] });
    render(<PipelineBrowser onBack={vi.fn()} />);

    expect(await screen.findByText('corpus: data')).toBeInTheDocument();
  });

  it('speaks of no extract on a corpus it measures live', async () => {
    servePage({ corpus: 'data', steps: [] });
    render(<PipelineBrowser onBack={vi.fn()} />);

    await screen.findByText('corpus: data');
    expect(screen.queryByText(/hosted on Neon/)).not.toBeInTheDocument();
  });

  it('shows the rebuild costs under their own heading', async () => {
    showCosts();

    expect(await screen.findByText('Running the whole pipeline')).toBeInTheDocument();
  });

  it('shows the costs card', async () => {
    showCosts();

    expect(await screen.findByText('Whole pipeline: time and cost')).toBeInTheDocument();
  });

  it('keeps the costs out of the strip of steps', async () => {
    /** The costs cover running every step: a 7th numbered step would read as a step after the tools. */
    showCosts();

    await screen.findByLabelText('All steps');
    expect(screen.getAllByRole('listitem')).toHaveLength(1);
  });

  it.each(['owner', 'developer'] as const)('has the search test in the search quality section for the %s', async (role) => {
    serveNoRun();
    const user = await openSearchStep(role);
    await user.click(screen.getByRole('button', { name: /Search quality/ }));

    expect(startButton()).toBeInTheDocument();
  });

  it.each(['user', undefined] as const)('has no search test for the role %s', async (role) => {
    /** Nothing is asked of its routes either: a request without a handler would fail this test. */
    const user = await openSearchStep(role);
    await user.click(screen.getByRole('button', { name: /Search quality/ }));

    expect(startButton()).not.toBeInTheDocument();
  });

  it('puts no search test in another section', async () => {
    const user = await openSearchStep('developer');
    await user.click(screen.getByRole('button', { name: /Time per tool/ }));

    expect(startButton()).not.toBeInTheDocument();
  });

  it('shows one search test when every section is open', async () => {
    serveNoRun();
    const user = await openSearchStep('developer');
    await user.click(screen.getByRole('button', { name: /Time per tool/ }));
    await user.click(screen.getByRole('button', { name: /Search quality/ }));

    expect(screen.getAllByRole('button', { name: 'Run search test' })).toHaveLength(1);
  });
});
