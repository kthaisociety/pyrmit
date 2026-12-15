// Unit tests for components/StartScreen.tsx: what a new chat shows before its first question.
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import StartScreen from '@/components/StartScreen';
import { LanguageProvider } from '@/lib/i18n';

const JETTY = 'Can I build a jetty on the Fyris River in Uppsala?';
const PINNED = 'Can I add a storey to the house here in Fjärdingen?';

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

    await userEvent.click(screen.getByRole('button', { name: JETTY }));

    expect(onAsk).toHaveBeenCalledOnce();
    expect(onAsk.mock.calls[0][0]).toBe(JETTY);
  });

  it('suggests questions about Uppsala and Swedish law', () => {
    /** The four suggestions are about Uppsala and a recent Swedish rule, not generic planning terms. */
    render(<StartScreen onAsk={vi.fn()} slotRef={null} />, { wrapper: LanguageProvider });

    expect(screen.getAllByRole('button')).toHaveLength(4);
    expect(screen.getByRole('button', { name: JETTY })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /attefallshus after the 2025 law change/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Sunnersta/ })).toBeInTheDocument();
  });

  it('shows the place a pinned suggestion asks about', () => {
    /** The suggestion that comes with a pin names its place on the card. */
    render(<StartScreen onAsk={vi.fn()} slotRef={null} />, { wrapper: LanguageProvider });

    expect(screen.getByRole('button', { name: /storey/ })).toHaveTextContent('Fjärdingen, Uppsala');
  });

  it('asks a pinned suggestion with its place', async () => {
    /** Clicking the pinned suggestion hands its question and its point in central Uppsala to the chat. */
    const onAsk = vi.fn();
    render(<StartScreen onAsk={onAsk} slotRef={null} />, { wrapper: LanguageProvider });

    await userEvent.click(screen.getByRole('button', { name: /storey/ }));

    expect(onAsk).toHaveBeenCalledExactlyOnceWith(PINNED, {
      lat: expect.closeTo(59.856, 2), lon: expect.closeTo(17.632, 2), label: 'Fjärdingen, Uppsala',
    });
  });
});
