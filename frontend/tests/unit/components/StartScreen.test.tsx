// Unit tests for components/StartScreen.tsx: what a new chat shows before its first question.
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import StartScreen from '@/components/StartScreen';
import { LanguageProvider } from '@/lib/i18n';

const NEW_DISTRICT = 'How is Uppsala planning the new southeastern districts around Bergsbrunna and its future station, and where can a developer get involved?';
const PINNED = 'We want to build an eco-district of about 500 homes here in Ulleråker. What do the plans and the water protection allow?';

describe('StartScreen', () => {
  it('asks what the reader would like to build', () => {
    /** The start screen is headed by its question. */
    render(<StartScreen onAsk={vi.fn()} slotRef={null} />, { wrapper: LanguageProvider });

    expect(screen.getByRole('heading', { name: 'What would you like to build?' })).toBeInTheDocument();
  });

  it('asks a suggested question when its card is clicked', async () => {
    /** A click on a suggestion sends it: the reader does not have to press Send as well. */
    const onAsk = vi.fn();
    render(<StartScreen onAsk={onAsk} slotRef={null} />, { wrapper: LanguageProvider });

    await userEvent.click(screen.getByRole('button', { name: NEW_DISTRICT }));

    expect(onAsk).toHaveBeenCalledOnce();
    expect(onAsk.mock.calls[0][0]).toBe(NEW_DISTRICT);
  });

  it('suggests neighbourhood-scale projects in Uppsala', () => {
    /** The four suggestions are whole districts in Uppsala, the kommun the corpus covers best, not single houses. */
    render(<StartScreen onAsk={vi.fn()} slotRef={null} />, { wrapper: LanguageProvider });

    expect(screen.getAllByRole('button')).toHaveLength(4);
    expect(screen.getByRole('button', { name: NEW_DISTRICT })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Östra Sala backe/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Boländerna/ })).toBeInTheDocument();
  });

  it('shows the place a pinned suggestion asks about', () => {
    /** The suggestion that comes with a pin names its place on the card. */
    render(<StartScreen onAsk={vi.fn()} slotRef={null} />, { wrapper: LanguageProvider });

    expect(screen.getByRole('button', { name: /eco-district/ })).toHaveTextContent('Ulleråker, Uppsala');
  });

  it('asks a pinned suggestion with its place', async () => {
    /** Clicking the pinned suggestion hands its question and its point in Ulleråker to the chat. */
    const onAsk = vi.fn();
    render(<StartScreen onAsk={onAsk} slotRef={null} />, { wrapper: LanguageProvider });

    await userEvent.click(screen.getByRole('button', { name: /eco-district/ }));

    expect(onAsk).toHaveBeenCalledExactlyOnceWith(PINNED, {
      lat: expect.closeTo(59.833, 2), lon: expect.closeTo(17.649, 2), label: 'Ulleråker, Uppsala',
    });
  });
});
