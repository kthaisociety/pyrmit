// Unit tests for components/Settings.tsx.
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, vi } from 'vitest';

import Settings from '@/components/Settings';
import { LanguageProvider } from '@/lib/i18n';
import type { Role } from '@/lib/roles';

import { server } from '../../mocks/server';
import { rawColourClasses } from '../../look';

function renderSettings(role: Role) {
  server.use(
    http.get('*/api/users', () =>
      HttpResponse.json([{ id: 'me', name: 'Me', email: 'me@kth.se', role, from_owner_emails: false }]),
    ),
  );
  render(
    <Settings
      user={{ id: 'me', name: 'Me', email: 'me@kth.se', role }}
      onBack={vi.fn()}
      onLogout={vi.fn()}
      logoutLoading={false}
      logoutError=""
      onUserUpdated={vi.fn()}
      onAllChatsCleared={vi.fn()}
    />,
    { wrapper: LanguageProvider },
  );
}

describe('Settings', () => {
  it('shows the user their role', () => {
    renderSettings('developer');
    expect(screen.getByText('Role: Developer')).toBeInTheDocument();
  });

  it('shows the users and roles section to owners', async () => {
    renderSettings('owner');
    expect(await screen.findByText('Users and roles')).toBeInTheDocument();
    expect(await screen.findByLabelText('Role of me@kth.se')).toBeInTheDocument();
  });

  it.each<Role>(['developer', 'user'])('hides the users and roles section from a %s', (role) => {
    renderSettings(role);
    expect(screen.queryByText('Users and roles')).not.toBeInTheDocument();
  });

  it('has a language section', () => {
    /** The settings view carries a Language heading. */
    renderSettings('developer');

    expect(screen.getByRole('heading', { name: 'Language' })).toBeInTheDocument();
  });

  it('places the language section first', () => {
    /** Language is the first section heading of the settings view. */
    renderSettings('developer');

    expect(screen.getAllByRole('heading', { level: 2 })[0]).toHaveTextContent('Language');
  });

  it('switches the page to Swedish from settings', async () => {
    /** Choosing Svenska in settings turns the settings texts Swedish at once. */
    renderSettings('developer');

    await userEvent.click(screen.getByRole('button', { name: 'Svenska' }));

    expect(await screen.findByRole('heading', { name: 'Inställningar' })).toBeInTheDocument();
  });

  it('names the language section in Swedish once Svenska is chosen', async () => {
    /** The section's own heading reads Språk on the Swedish page. */
    renderSettings('developer');

    await userEvent.click(screen.getByRole('button', { name: 'Svenska' }));

    expect(await screen.findByRole('heading', { name: 'Språk' })).toBeInTheDocument();
  });

  describe('in the new look (#162)', () => {
    it('sets the title in the display font', () => {
      /** The page title uses the display font of the wordmark and the start screen. */
      renderSettings('developer');

      expect(screen.getByRole('heading', { level: 1 })).toHaveClass('font-display');
    });

    it('makes the back button an icon button', () => {
      /** The back button is named and styled like the source panel's close button. */
      renderSettings('developer');

      expect(screen.getByRole('button', { name: 'Back' })).toHaveClass('ui-icon-button');
    });

    it('shows each section as a card, standing still', async () => {
      /** Every section holds its content in a card of the app's surface, and nothing rolls in when the page opens. */
      renderSettings('owner');
      await screen.findByLabelText('Role of me@kth.se');

      const sections = document.querySelectorAll('section');
      expect(sections.length).toBeGreaterThan(5);
      sections.forEach((section) => expect(section.querySelector('.ui-card')).not.toBeNull());
      expect(document.querySelector('.ui-rise')).toBeNull();
    });

    it('gives the primary actions the brand button', () => {
      /** Updating the name and changing the password are brand buttons. */
      renderSettings('developer');

      expect(screen.getByRole('button', { name: 'Update Name' })).toHaveClass('ui-primary');
      expect(screen.getByRole('button', { name: 'Change Password' })).toHaveClass('ui-primary');
    });

    it('gives the secondary actions the pill style', () => {
      /** Clearing the chats and signing out are pills, as the buttons under an answer. */
      renderSettings('developer');

      expect(screen.getByRole('button', { name: /Clear All/ })).toHaveClass('ui-pill');
      expect(screen.getByRole('button', { name: /Sign Out/ })).toHaveClass('ui-pill');
    });

    it('gives the text fields the brand focus ring', () => {
      /** Every text field of the page gets the message box's focus ring. */
      renderSettings('developer');

      const fields = document.querySelectorAll('input');
      expect(fields.length).toBeGreaterThan(2);
      fields.forEach((field) => expect(field).toHaveClass('ui-field'));
    });

    it('shows a failed name change in the danger colour', async () => {
      /** The error of a name change that failed is written in the danger colour. */
      server.use(http.patch('*/api/auth/me', () => HttpResponse.json({ detail: 'Name taken' }, { status: 400 })));
      renderSettings('developer');

      const field = screen.getByDisplayValue('Me');
      await userEvent.clear(field);
      await userEvent.type(field, 'Someone');
      await userEvent.click(screen.getByRole('button', { name: 'Update Name' }));

      expect(await screen.findByText('Name taken')).toHaveClass('text-danger');
    });

    it('heads the danger zone in the danger colour', () => {
      /** The danger zone's heading uses the danger colour. */
      renderSettings('developer');

      expect(screen.getByRole('heading', { name: 'Danger Zone' })).toHaveClass('text-danger');
    });

    it('takes every colour from the app palette', async () => {
      /** No element of the page paints with a raw Tailwind colour, so the dark colours follow the app's. */
      renderSettings('owner');
      await screen.findByLabelText('Role of me@kth.se');
      await screen.findByText('Using the shared key');

      expect(rawColourClasses(document.body)).toEqual([]);
    });
  });
});
