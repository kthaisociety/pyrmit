// Unit tests for components/StartScreen.tsx: what a new chat shows before its first question.
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import StartScreen from '@/components/StartScreen';
import { LanguageProvider } from '@/lib/i18n';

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

    await userEvent.click(screen.getByRole('button', { name: 'What does PBL say about building height restrictions?' }));

    expect(onAsk).toHaveBeenCalledExactlyOnceWith('What does PBL say about building height restrictions?');
  });
});
