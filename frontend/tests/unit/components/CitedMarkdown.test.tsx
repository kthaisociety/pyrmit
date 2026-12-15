// Unit tests for components/CitedMarkdown.tsx: an answer's markdown with its citation numbers as buttons.
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import CitedMarkdown, { type ClaimFlag } from '@/components/CitedMarkdown';
import type { Citation } from '@/components/SourceViewer';
import { LanguageProvider } from '@/lib/i18n';

const CITATIONS: Citation[] = [
  { n: 1, label: 'PBL, 9 kap. 4 §', chunks: [{ chunk_id: 'c1', source: 'PBL, 9 kap. 4 §', chunk_index: 0, content: 'Bygglov krävs.' }] },
];

describe('CitedMarkdown', () => {
  it('opens the cited source when its number is clicked', async () => {
    /** "[1]" in the answer is a button that hands its source to onOpen. */
    const onOpen = vi.fn();
    render(<CitedMarkdown body="Bygglov is needed [1]." citations={CITATIONS} onOpen={onOpen} />, { wrapper: LanguageProvider });

    await userEvent.click(screen.getByRole('button', { name: '1' }));

    expect(onOpen).toHaveBeenCalledExactlyOnceWith(CITATIONS[0]);
  });

  it('keeps a citation number in place when the answer is drawn again', () => {
    /** Drawing the answer again (the reader types the next question) leaves each number as it is: built anew, it
     *  would play its entrance again and lose the keyboard focus. */
    const draw = () => <CitedMarkdown body="Bygglov is needed [1]." citations={CITATIONS} onOpen={() => undefined} />;
    const view = render(draw(), { wrapper: LanguageProvider });
    const number = screen.getByRole('button', { name: '1' });

    view.rerender(draw());

    expect(screen.getByRole('button', { name: '1' })).toBe(number);
  });

  it('keeps a citation number in place when a flag is put before it', () => {
    /** The claim check arrives after the text: the flag it puts after a sentence leaves the numbers that follow in
     *  the same paragraph as they are. */
    const draw = (flags: ClaimFlag[]) => (
      <CitedMarkdown body="The fee is 12 000 kr. Bygglov is needed [1]." citations={CITATIONS} onOpen={() => undefined} flags={flags} />
    );
    const view = render(draw([]), { wrapper: LanguageProvider });
    const number = screen.getByRole('button', { name: '1' });

    view.rerender(draw([{ text: 'The fee is 12 000 kr.', verdict: 'uncited' }]));

    expect(screen.getByRole('button', { name: 'No source cited' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '1' })).toBe(number);
  });

  it('keeps every word and space of an answer being written', () => {
    /** While the text is still coming each word fades in on its own; the answer still reads the same, in bold,
     *  in a list and around a citation number, with no word or space lost. */
    const body = 'Bygglov **krävs inte** för en liten byggnad [1].\n\n- högst 30 kvadratmeter\n- minst 4,5 meter från gränsen';
    render(<CitedMarkdown body={body} citations={CITATIONS} onOpen={vi.fn()} writing />, { wrapper: LanguageProvider });

    expect(screen.getByRole('paragraph').textContent).toBe('Bygglov krävs inte för en liten byggnad 1.');
    expect(screen.getByRole('strong').textContent).toBe('krävs inte');
    expect(screen.getAllByRole('listitem').map((item) => item.textContent))
      .toEqual(['högst 30 kvadratmeter', 'minst 4,5 meter från gränsen']);
    expect(screen.getByRole('button', { name: '1' })).toBeEnabled();
  });

  it('reads the same while it is written as once it is finished', () => {
    /** The finished answer and the one still being written hold the same text. */
    const body = 'Bygglov **krävs inte** för en liten byggnad [1].\n\n- högst 30 kvadratmeter\n- minst 4,5 meter från gränsen';
    const draw = (writing: boolean) => <CitedMarkdown body={body} citations={CITATIONS} onOpen={vi.fn()} writing={writing} />;
    const view = render(draw(true), { wrapper: LanguageProvider });
    const written = view.container.textContent;

    view.rerender(draw(false));

    expect(written).toBe(view.container.textContent);
    expect(written).toContain('Bygglov krävs inte för en liten byggnad 1.');
  });

  it('keeps a word already written in place when the next ones arrive', () => {
    /** More text coming leaves the words that are there as they are: built anew, they would fade in again. */
    const draw = (body: string) => <CitedMarkdown body={body} citations={[]} onOpen={vi.fn()} writing />;
    const view = render(draw('Bygglov krävs'), { wrapper: LanguageProvider });
    const word = screen.getByText('Bygglov');

    view.rerender(draw('Bygglov krävs inte'));

    expect(screen.getByText('Bygglov')).toBe(word);
    expect(screen.getByText('inte')).toBeInTheDocument();
  });

  it('leaves code as it is while writing', () => {
    /** Code is not cut into words: a reference in code and a block of code each stay one unbroken text, line
     *  breaks and indentation kept. */
    const body = 'Se `9 kap. 4 §` nedan.\n\n```\nförsta raden\n  andra raden\n```';
    render(<CitedMarkdown body={body} citations={[]} onOpen={vi.fn()} writing />, { wrapper: LanguageProvider });

    expect(screen.getByText('9 kap. 4 §')).toBeInTheDocument();
    expect(screen.getByText('första raden\n  andra raden\n', { normalizer: (text) => text })).toBeInTheDocument();
    expect(screen.getByRole('paragraph').textContent).toBe('Se 9 kap. 4 § nedan.');
  });

  it('gives a number with no known source a button that cannot be clicked', () => {
    /** A number the answer cites without a source in the list opens nothing. */
    render(<CitedMarkdown body="The fee is 12 000 kr [2]." citations={CITATIONS} onOpen={vi.fn()} />, { wrapper: LanguageProvider });

    expect(screen.getByRole('button', { name: '2' })).toBeDisabled();
  });

  it('counts the red flags it shows, one per sentence not backed', () => {
    /** A claim judged sentence by sentence gets a flag on each sentence its sources do not back: the line under the
     *  answer counts those flags, not the claims (it said "3 claims" under 4 flags). */
    const body = 'The fee is 12 000 kr. A permit takes ten weeks. A shed needs no permit [1].';
    const flags: ClaimFlag[] = [
      { text: 'The fee is 12 000 kr. A permit takes ten weeks.', verdict: 'unsupported',
        unbacked: ['The fee is 12 000 kr.', 'A permit takes ten weeks.'], chunk_ids: [] },
      { text: 'A shed needs no permit', verdict: 'uncited' },
    ];
    render(<CitedMarkdown body={body} citations={CITATIONS} onOpen={vi.fn()} flags={flags} />, { wrapper: LanguageProvider });

    expect(screen.getByText('3 claims could not be confirmed by the sources.')).toBeInTheDocument();
  });
});
