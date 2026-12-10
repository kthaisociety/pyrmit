// Unit tests for lib/chatMarkdown.ts (AID-79).
import { describe, expect, it } from 'vitest';

import { answerMarkdown, conversationMarkdown } from '@/lib/chatMarkdown';

const LABELS = { title: 'Pyrmit chat', you: 'You', assistant: 'Pyrmit', sources: 'Sources', stopped: 'Stopped' };

describe('answerMarkdown', () => {
  it('lists the plain sources of an answer without citations', () => {
    /** RAG answers carry "- label" sources and no numbered citations. */
    const content = 'Bygglov krävs.\n\n---\n**Sources**\n- PBL\n- PBF';
    expect(answerMarkdown(content, [], true, 'Sources')).toBe('Bygglov krävs.\n\n**Sources**\n- PBL\n- PBF');
  });

  it('is the text alone for an answer without sources', () => {
    expect(answerMarkdown('Hej!', [], true, 'Sources')).toBe('Hej!');
  });
});

describe('conversationMarkdown', () => {
  it('marks a stopped answer, also one stopped before it wrote anything', () => {
    const text = conversationMarkdown([
      { role: 'user', content: 'Hur söker man bygglov?', citations: [] },
      { role: 'assistant', content: '', citations: [], stopped: true },
    ], LABELS);
    expect(text).toBe('# Pyrmit chat\n\n## You\n\nHur söker man bygglov?\n\n## Pyrmit\n\n_Stopped_\n');
  });

  it('leaves out an empty answer that was not stopped', () => {
    const text = conversationMarkdown([{ role: 'assistant', content: '', citations: [] }], LABELS);
    expect(text).toBe('# Pyrmit chat\n');
  });
});
