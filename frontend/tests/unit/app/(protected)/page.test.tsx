// Unit tests for app/(protected)/page.tsx: the main page.
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, vi } from 'vitest';

import Home from '@/app/(protected)/page';
import { storeAccessToken } from '@/lib/auth';
import { LanguageProvider } from '@/lib/i18n';

import { server } from '../../../mocks/server';

// One router object for every render: the main page reads the signed-in user again whenever it changes
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }));
vi.mock('next/navigation', () => ({ useRouter: () => router }));

const STEP = {
  id: 'tools', step: 6, title: 'Search: the tools', what: '', measure: '',
  status: { level: 'info', label: 'ok', note: '' }, flow: { value: 1, caption: '' }, tiles: [],
  sections: [{ title: 'Search quality (retrieval evaluation)', summary: '', search_test: true }],
};

describe('main page', () => {
  it.each(['owner', 'developer'])('gives the %s the search test in the Pipeline view', async (role) => {
    /** From the sidebar: the page hands the signed-in user's role to the Pipeline view. */
    Element.prototype.scrollIntoView = vi.fn(); // the page opens on the chat, and jsdom cannot scroll
    storeAccessToken('token');
    server.use(
      http.get('*/api/auth/me', () => HttpResponse.json({ id: 'u1', name: 'Astrid', email: 'astrid@kth.se', role })),
      http.get('*/api/pipeline', () => HttpResponse.json({ corpus: 'data', steps: [STEP] })),
      http.get('*/api/pipeline/search-test', () => HttpResponse.json(null)),
    );
    const user = userEvent.setup();
    render(<Home />, { wrapper: LanguageProvider });

    await user.click(await screen.findByRole('button', { name: 'Pipeline' }));
    await user.click(await screen.findByRole('heading', { name: 'Search: the tools' }));
    await user.click(screen.getByRole('button', { name: /Search quality/ }));

    expect(await screen.findByRole('button', { name: 'Run search test' })).toBeInTheDocument();
  });
});
