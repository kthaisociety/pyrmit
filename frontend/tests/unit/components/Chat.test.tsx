// Unit tests for components/Chat.tsx.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createElement } from 'react';
import { describe, expect, it, vi } from 'vitest';

import Chat from '@/components/Chat';
import type { PlaceMapProps } from '@/components/place/PlaceMap';
import { LANGUAGE_STORAGE_KEY, LanguageProvider } from '@/lib/i18n';

import { server } from '../../mocks/server';

// jsdom has no layout: the chat scrolls to its last message on render
Element.prototype.scrollIntoView = vi.fn();

// An answer being written holds each word in an element of its own (the words fade in): match its whole paragraph
const written = (text: string | RegExp) => (_content: string, element: Element | null) =>
  element?.tagName === 'P'
  && (typeof text === 'string' ? element.textContent === text : text.test(element.textContent ?? ''));

vi.mock('@/components/place/PlaceMap', () => ({
  default: (props: PlaceMapProps) =>
    createElement(
      'div',
      { 'data-testid': 'map', 'data-outlines': String(props.outlines.length),
        'data-pin': props.pin ? `${props.pin.lat},${props.pin.lon}` : '' },
      createElement('button', { onClick: () => props.onMapClick({ lat: 59.8505, lon: 17.641 }) }, 'Click Kungsängen'),
      createElement('button', { onClick: () => props.onMapClick({ lat: 59.88, lon: 17.68 }) }, 'Click Kåbo'),
    ),
}));

describe('map panel', () => {
  it('opens beside the conversation from the chat', async () => {
    /** The chat has a button that opens the map panel next to the messages. */
    render(createElement(Chat, { sessionId: null, onSessionCreated: () => undefined }), { wrapper: LanguageProvider });

    await userEvent.click(screen.getByRole('button', { name: 'Open map' }));

    expect(screen.getByRole('complementary', { name: 'Map' })).toBeInTheDocument();
    expect(screen.getByPlaceholderText('Ask about building permits...')).toBeInTheDocument();
  });

});

const PLACE_EVENT = {
  stage: 'place',
  data: { pin: { lat: 59.8505, lon: 17.641, label: 'Uppsala Kungsängen 7:8' }, profile: { property: null } },
};

function chat(sessionId: string | null = null) {
  return render(createElement(Chat, { sessionId, onSessionCreated: () => undefined }), { wrapper: LanguageProvider });
}

async function pinKungsangen() {
  await userEvent.click(screen.getByRole('button', { name: 'Open map' }));
  await userEvent.click(screen.getByRole('button', { name: 'Click Kungsängen' }));
  await screen.findByRole('heading', { name: 'Uppsala Kungsängen 7:8' });
}

function sse(...events: object[]) {
  return new HttpResponse(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(''), {
    headers: { 'Content-Type': 'text/event-stream' },
  });
}

describe('the pinned place in the chat', () => {
  it('shows the pinned place as a chip above the message input', async () => {
    /** Once a place is pinned, a chip names its property and kommun. */
    chat();
    await pinKungsangen();

    expect(screen.getByRole('button', { name: /Uppsala Kungsängen 7:8/ })).toBeInTheDocument();
  });

  it('opens the map from the chip', async () => {
    /** Clicking the chip opens the map panel. */
    chat();
    await pinKungsangen();
    await userEvent.click(screen.getByRole('button', { name: 'Close map' }));
    expect(screen.queryByRole('complementary', { name: 'Map' })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /Uppsala Kungsängen 7:8/ }));

    expect(screen.getByRole('complementary', { name: 'Map' })).toBeInTheDocument();
  });

  it('clears the pin from the chip', async () => {
    /** The chip's clear button removes the pin. */
    chat();
    await pinKungsangen();

    await userEvent.click(screen.getByRole('button', { name: 'Clear pin' }));

    expect(screen.queryByRole('button', { name: /Uppsala Kungsängen 7:8/ })).not.toBeInTheDocument();
  });

  it('sends the pinned place with the question', async () => {
    /** A question asked with a pin carries the pin and its label. */
    let sent: Record<string, unknown> | null = null;
    server.use(
      http.post('*/api/chat/stream', async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return sse({ type: 'session_id', session_id: 's9' }, { type: 'done', session_id: 's9' });
      }),
    );
    chat();
    await pinKungsangen();

    await userEvent.type(screen.getByPlaceholderText('Ask about building permits...'), 'What can I build here?');
    await userEvent.click(screen.getByRole('button', { name: 'Send' }));

    await waitFor(() => expect(sent).not.toBeNull());
    expect(sent!.place).toEqual({ lat: 59.8505, lon: 17.641, label: 'Uppsala Kungsängen 7:8' });
  });

  it('says why the server refused the question', async () => {
    /** No API key (or any refusal before the answer): the reply shows the server's reason instead of vanishing. */
    server.use(
      http.post('*/api/chat/stream', () =>
        HttpResponse.json({ detail: 'No OpenRouter API key: add yours in Settings to chat.' }, { status: 400 }),
      ),
    );
    chat();

    await userEvent.type(screen.getByPlaceholderText('Ask about building permits...'), 'Hello');
    await userEvent.click(screen.getByRole('button', { name: 'Send' }));

    expect(await screen.findByText(/No OpenRouter API key: add yours in Settings to chat\./)).toBeInTheDocument();
    expect(screen.getByText('Hello')).toBeInTheDocument();
  });

  it('sends no place when nothing is pinned', async () => {
    /** Without a pin the question goes as today. */
    let sent: Record<string, unknown> | null = null;
    server.use(
      http.post('*/api/chat/stream', async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return sse({ type: 'session_id', session_id: 's9' }, { type: 'done', session_id: 's9' });
      }),
    );
    chat();

    await userEvent.type(screen.getByPlaceholderText('Ask about building permits...'), 'Hello');
    await userEvent.click(screen.getByRole('button', { name: 'Send' }));

    await waitFor(() => expect(sent).not.toBeNull());
    expect(sent!.place ?? null).toBeNull();
  });

  it('restores the chip when the chat is reopened', async () => {
    /** Reopening a chat shows the place its latest answer was about. */
    server.use(
      http.get('*/api/sessions/s1', () =>
        HttpResponse.json([
          { id: 1, role: 'user', content: 'What can I build here?', session_id: 's1', created_at: '2026-10-25T10:00:00Z' },
          { id: 2, role: 'assistant', content: 'An answer.', session_id: 's1', created_at: '2026-10-25T10:00:05Z',
            status: 'done', trace: [PLACE_EVENT] },
        ]),
      ),
    );
    chat('s1');

    expect(await screen.findByRole('button', { name: /Uppsala Kungsängen 7:8/ })).toBeInTheDocument();
  });

  it('starts a new chat without the previous pin', async () => {
    /** The pin belongs to its chat session: a new chat has none. */
    server.use(
      http.get('*/api/sessions/s1', () =>
        HttpResponse.json([{ id: 2, role: 'assistant', content: 'An answer.', session_id: 's1',
                             created_at: '2026-10-25T10:00:05Z', status: 'done', trace: [PLACE_EVENT] }]),
      ),
    );
    const view = chat('s1');
    await screen.findByRole('button', { name: /Uppsala Kungsängen 7:8/ });

    view.rerender(createElement(Chat, { sessionId: null, onSessionCreated: () => undefined }));

    await waitFor(() => expect(screen.queryByRole('button', { name: /Uppsala Kungsängen 7:8/ })).not.toBeInTheDocument());
  });

});

const INPUT_PLACEHOLDER = 'Ask about building permits...';
const HEADLINE = { level: 1, name: 'What would you like to build?' };
const SUGGESTION = 'How is Uppsala planning the new southeastern districts around Bergsbrunna and its future station, and where can a developer get involved?';

describe('a new chat after a conversation', () => {
  it('shows the start screen again, without the conversation', async () => {
    /** New chat brings the headline and the suggested questions back, and the question and its answer are gone. */
    server.use(http.post('*/api/chat/stream', () =>
      sse({ type: 'session_id', session_id: 's9' }, { type: 'response.output_text.delta', delta: 'An answer.' },
          { type: 'done', session_id: 's9' })));
    const view = chat();
    await userEvent.type(screen.getByPlaceholderText(INPUT_PLACEHOLDER), 'A question');
    await userEvent.click(screen.getByRole('button', { name: 'Send' }));
    await screen.findByText(written('An answer.'));
    expect(screen.queryByRole('heading', HEADLINE)).not.toBeInTheDocument();

    const open = (sessionId: string | null) =>
      view.rerender(createElement(Chat, { sessionId, onSessionCreated: () => undefined }));
    open('s9'); // the page follows the chat the answer created
    open(null); // New chat

    expect(await screen.findByRole('heading', HEADLINE)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: SUGGESTION })).toBeInTheDocument();
    expect(screen.queryByText('A question')).not.toBeInTheDocument();
    expect(screen.queryByText(written('An answer.'))).not.toBeInTheDocument();
  });
});

describe('questions with options', () => {
  const ASKED = [
    { id: 1, role: 'user', content: 'Can I build 20 apartments in Södermalm?', session_id: 's2',
      created_at: '2026-10-25T10:00:00Z' },
    { id: 2, role: 'assistant', content: 'Which place do you mean?', session_id: 's2',
      created_at: '2026-10-25T10:00:05Z', status: 'done',
      trace: [{ type: 'pipeline', stage: 'choices',
                data: { options: ['The pinned Uppsala property', 'A site in Södermalm'] } }] },
  ];

  it('shows the options of the last answer as buttons', async () => {
    /** When the agent asks the user to choose, each option is a button under its question. */
    server.use(http.get('*/api/sessions/s2', () => HttpResponse.json(ASKED)));
    chat('s2');

    expect(await screen.findByRole('button', { name: 'The pinned Uppsala property' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'A site in Södermalm' })).toBeInTheDocument();
  });

  it('sends the clicked option as the next message', async () => {
    /** Clicking an option answers with that option, as if the user had typed it. */
    let sent: { messages: { role: string; content: string }[] } | null = null;
    server.use(
      http.get('*/api/sessions/s2', () => HttpResponse.json(ASKED)),
      http.post('*/api/chat/stream', async ({ request }) => {
        sent = (await request.json()) as typeof sent;
        return sse({ type: 'session_id', session_id: 's2' }, { type: 'done', session_id: 's2' });
      }),
    );
    chat('s2');

    await userEvent.click(await screen.findByRole('button', { name: 'A site in Södermalm' }));

    await waitFor(() => expect(sent).not.toBeNull());
    expect(sent!.messages.at(-1)).toEqual({ role: 'user', content: 'A site in Södermalm' });
    expect((sent as unknown as { answer_to_question?: boolean }).answer_to_question).toBe(true);
  });

  it('offers to pin the place on the map, which opens the map', async () => {
    /** A question that needs a place can come with a button that opens the map. */
    server.use(http.get('*/api/sessions/s3', () => HttpResponse.json([
      ASKED[0],
      { ...ASKED[1], session_id: 's3',
        trace: [{ type: 'pipeline', stage: 'choices', data: { options: ['Answer generally'], offer_pin: true } }] },
    ])));
    chat('s3');

    await userEvent.click(await screen.findByRole('button', { name: 'Pin it on the map' }));

    expect(await screen.findByTestId('map')).toBeInTheDocument();
  });

  it('shows no options under an earlier answer', async () => {
    /** Once the user has answered, the old question's buttons are gone. */
    server.use(http.get('*/api/sessions/s2', () => HttpResponse.json([
      ...ASKED,
      { id: 3, role: 'user', content: 'A site in Södermalm', session_id: 's2', created_at: '2026-10-25T10:01:00Z' },
      { id: 4, role: 'assistant', content: 'In Södermalm ...', session_id: 's2', created_at: '2026-10-25T10:01:30Z',
        status: 'done', trace: [] },
    ])));
    chat('s2');

    await screen.findByText(/In Södermalm/);
    expect(screen.queryByRole('button', { name: 'The pinned Uppsala property' })).not.toBeInTheDocument();
  });
});

// --- confirming the pin that answers a question card (#151) ----------------------------------------

describe('confirming the pin that answers a question card', () => {
  const PIN_CARD = [
    { id: 1, role: 'user', content: 'Can I build a house on my plot?', session_id: 's5',
      created_at: '2026-10-25T10:00:00Z' },
    { id: 2, role: 'assistant', content: 'Which plot do you mean?', session_id: 's5',
      created_at: '2026-10-25T10:00:05Z', status: 'done',
      trace: [{ type: 'pipeline', stage: 'choices',
                data: { questions: [{ question: 'Which plot do you mean?', options: [] }], offer_pin: true } }] },
  ];
  const KUNGSANGEN = 'Uppsala Kungsängen 7:8';
  type Sent = { messages: { role: string; content: string }[]; place?: unknown; answer_to_question?: boolean };
  let view: ReturnType<typeof chat> | null = null;

  // The chat on the card, the stream recorded: `sent` holds every question the chat sent
  function onCard(history: object[] = PIN_CARD) {
    const sent: Sent[] = [];
    server.use(
      http.get('*/api/sessions/s5', () => HttpResponse.json(history)),
      http.post('*/api/chat/stream', async ({ request }) => {
        sent.push((await request.json()) as Sent);
        return sse({ type: 'session_id', session_id: 's5' }, { type: 'done', session_id: 's5' });
      }),
    );
    view = chat('s5');
    return sent;
  }

  async function askForPin() {
    await userEvent.click(await screen.findByRole('button', { name: 'Pin it on the map' }));
  }

  async function clickKungsangen() {
    await userEvent.click(screen.getByRole('button', { name: 'Click Kungsängen' }));
    await screen.findByRole('heading', { name: KUNGSANGEN });
  }

  it('sends nothing when the map is clicked', async () => {
    /** A map click after "Pin it on the map" moves the pin and sends nothing. */
    const sent = onCard();
    await askForPin();

    await clickKungsangen();
    await userEvent.click(screen.getByRole('button', { name: 'Click Kåbo' }));
    await screen.findByRole('heading', { name: 'Uppsala Kåbo 1:1' });

    expect(screen.queryByText(/I pinned the place on the map/)).not.toBeInTheDocument();
    expect(sent).toEqual([]);
    expect(screen.getByTestId('map')).toHaveAttribute('data-pin', '59.88,17.68');
  });

  it('sends nothing when a search match is pinned', async () => {
    /** "Pin here" from the search moves the pin and sends nothing. */
    const sent = onCard();
    server.use(http.get('*/api/place/search', () => HttpResponse.json([
      { label: 'Kåbovägen 1, Uppsala', lat: 59.88, lon: 17.68, kind: 'house', kommun: 'Uppsala kommun', in_pilot: true },
    ])));
    await askForPin();

    await userEvent.type(screen.getByRole('searchbox', { name: 'Search for a place' }), 'kåbovägen 1{Enter}');
    await userEvent.click(await screen.findByRole('button', { name: /Kåbovägen 1, Uppsala/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Pin here' }));
    await screen.findByRole('heading', { name: 'Uppsala Kåbo 1:1' });

    expect(screen.queryByText(/I pinned the place on the map/)).not.toBeInTheDocument();
    expect(sent).toEqual([]);
  });

  it('enables Confirm only once a pin is placed after the request', async () => {
    /** The pin already on the map does not answer the card: Confirm waits for a new one. */
    onCard();
    await userEvent.click(await screen.findByRole('button', { name: 'Open map' }));
    await clickKungsangen();
    await askForPin();

    expect(screen.getByRole('button', { name: 'Confirm place' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'Click Kåbo' }));

    expect(screen.getByRole('button', { name: 'Confirm place' })).toBeEnabled();
  });

  it('sends the pinned place as the answer when Confirm is clicked', async () => {
    /** Confirm sends the place, with its name, as the answer to the card, and the wait ends. */
    const sent = onCard();
    await askForPin();
    await clickKungsangen();

    await userEvent.click(screen.getByRole('button', { name: 'Confirm place' }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].messages.at(-1)!.content).toMatch(/Uppsala Kungsängen 7:8/);
    expect(sent[0].place).toEqual({ lat: 59.8505, lon: 17.641, label: KUNGSANGEN });
    expect(sent[0].answer_to_question).toBe(true);
    expect(screen.queryByRole('button', { name: 'Confirm place' })).not.toBeInTheDocument();
  });

  it('confirms on Enter outside a text field', async () => {
    /** Enter pressed while no text field has the focus confirms the pin. */
    const sent = onCard();
    await askForPin();
    await clickKungsangen();

    (document.activeElement as HTMLElement).blur();
    await userEvent.keyboard('{Enter}');

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].messages.at(-1)!.content).toMatch(/Uppsala Kungsängen 7:8/);
  });

  it('does not confirm on Enter in a text field', async () => {
    /** Enter in the map's search field searches, it does not confirm the pin. */
    const sent = onCard();
    await askForPin();
    await clickKungsangen();

    await userEvent.type(screen.getByRole('searchbox', { name: 'Search for a place' }), 'kåbo{Enter}');

    expect(sent).toEqual([]);
    expect(screen.getByRole('button', { name: 'Confirm place' })).toBeInTheDocument();
  });

  it('sends the coordinates when the place could not be looked up', async () => {
    /** A failed lookup does not block Confirm: the place is named by its coordinates. */
    const sent = onCard();
    server.use(http.get('*/api/place/profile', () =>
      HttpResponse.json({ detail: 'The place lookup is unavailable.' }, { status: 503 })));
    await askForPin();
    await userEvent.click(screen.getByRole('button', { name: 'Click Kungsängen' }));
    await screen.findByText(/Could not look up this place/);

    expect(within(screen.getByRole('group', { name: 'Place to send as your answer' }))
      .getByText('59.85050, 17.64100')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Confirm place' }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].messages.at(-1)!.content).toMatch(/59\.85050, 17\.64100/);
    expect(sent[0].answer_to_question).toBe(true);
  });

  it('ends the wait without sending when the map is closed', async () => {
    /** Closing the map before confirming sends nothing and keeps the pin; the card's button asks again. */
    const sent = onCard();
    await askForPin();
    await userEvent.click(screen.getByRole('button', { name: 'Click Kungsängen' }));

    await userEvent.click(screen.getByRole('button', { name: 'Close map' }));

    expect(sent).toEqual([]);
    expect(screen.queryByText(/then confirm/i)).not.toBeInTheDocument();
    expect(await screen.findByRole('button', { name: /Uppsala Kungsängen 7:8/ })).toBeInTheDocument();
    await askForPin();
    expect(screen.getByRole('button', { name: 'Confirm place' })).toBeDisabled();
  });

  it('ends the wait when the card is answered another way', async () => {
    /** An answer typed in the chat answers the card: the pin no longer waits to be confirmed. */
    const sent = onCard();
    await askForPin();
    await clickKungsangen();

    await userEvent.type(screen.getByPlaceholderText('Ask about building permits...'), 'The plot by the river{Enter}');

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(screen.queryByRole('group', { name: 'Place to send as your answer' })).not.toBeInTheDocument();
  });

  it('ends the wait when another chat is opened', async () => {
    /** The wait belongs to its chat: opening another chat leaves no Confirm that would answer there. */
    onCard();
    await askForPin();
    await clickKungsangen();

    view!.rerender(createElement(Chat, { sessionId: null, onSessionCreated: () => undefined, }));

    await waitFor(() =>
      expect(screen.queryByRole('group', { name: 'Place to send as your answer' })).not.toBeInTheDocument());
  });

  it('holds Confirm while an answer is still being written', async () => {
    /** Confirm is disabled while an answer is on its way, so the pin is not lost. */
    onCard([
      { id: 9, role: 'assistant', content: 'An earlier answer', session_id: 's5', created_at: '2026-10-25T09:59:00Z',
        status: 'streaming' },
      ...PIN_CARD,
    ]);
    await askForPin();
    await clickKungsangen();

    expect(screen.getByRole('button', { name: 'Confirm place' })).toBeDisabled();
  });
});

// --- the claim check of an answer -------------------------------------------------------------------

const A = 'a'.repeat(16);
const B = 'b'.repeat(16);
const HOUSE = 'Bygglov is needed for a new house';
const FEE = 'The fee is 12 000 kr';
const SOURCES = '\n\n---\n**Sources**\n- [1] PBL, 9 kap. 4 §\n- [2] Ydre – Bygglovstaxa';
const ANSWER = `${HOUSE} [1]. ${FEE} [2].${SOURCES}`;
const MAY_NOT_BACK = 'The sources may not back this claim';
const NO_SOURCE = 'No source cited';
const NOTICE = 'The claims in this answer could not be checked.';

const CITATIONS = {
  stage: 'citations',
  data: {
    items: [
      { n: 1, label: 'PBL, 9 kap. 4 §', chunks: [{ source: 'PBL, 9 kap. 4 §', chunk_id: A, content: 'Bygglov krävs.' }] },
      { n: 2, label: 'Ydre – Bygglovstaxa', chunks: [{ source: 'Ydre – Bygglovstaxa', chunk_id: B, content: 'Taxa.' }] },
    ],
  },
};

const HOUSE_SUPPORTED = {
  text: HOUSE, verdict: 'supported', chunk_ids: [A],
  supporting: [{ chunk_id: A, sentence: 'Bygglov krävs.' }],
};

function checked(...claims: object[]) {
  return { stage: 'claim_check', data: { status: 'checked', claims } };
}

function answer(id: number, trace: object[], extra: object = {}) {
  return { id, role: 'assistant', content: ANSWER, session_id: 's1', created_at: '2026-11-12T10:00:05Z',
           status: 'done', trace, ...extra };
}

function history(...messages: object[]) {
  server.use(http.get('*/api/sessions/s1', () => HttpResponse.json([
    { id: 1, role: 'user', content: 'Do I need bygglov in Ydre?', session_id: 's1', created_at: '2026-11-12T10:00:00Z' },
    ...messages,
  ])));
}



// A stream that sends its events and then stays open, as while the claims are being checked
function openStream(...events: object[]) {
  const body = new ReadableStream({
    start(controller) {
      for (const event of events) controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
    },
  });
  return new HttpResponse(body, { headers: { 'Content-Type': 'text/event-stream' } });
}

async function ask() {
  await userEvent.type(screen.getByPlaceholderText('Ask about building permits...'), 'Do I need bygglov in Ydre?');
  await userEvent.click(screen.getByRole('button', { name: 'Send' }));
}

// The text a flag is about: tinted while the flag is hovered, or while its sources are open
const tinted = () => [...document.querySelectorAll('[data-tinted="true"]')].map((element) => element.textContent);

describe('claims the sources do not back', () => {
  const FEE_FLAGGED = { text: FEE, verdict: 'unsupported', chunk_ids: [B], supporting: [], unbacked: [FEE] };
  const FEE_UNCITED = { text: FEE, verdict: 'uncited', chunk_ids: [], supporting: [], unbacked: [] };
  const flags = () => [...screen.queryAllByRole('button', { name: MAY_NOT_BACK }),
                       ...screen.queryAllByRole('button', { name: NO_SOURCE })];
  it('puts a red flag after a claim its sources do not back', async () => {
    /** A claim the check found unsupported gets a flag saying the sources may not back it. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_FLAGGED)]));
    chat('s1');

    expect(await screen.findByRole('button', { name: MAY_NOT_BACK })).toBeInTheDocument();
  });

  it('puts a flag with its own text after a claim with no source', async () => {
    /** A claim with no source cited gets a flag saying so. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_UNCITED)]));
    chat('s1');

    expect(await screen.findByRole('button', { name: NO_SOURCE })).toBeInTheDocument();
  });

  it('flags only the claims the sources do not back', async () => {
    /** A supported claim gets no flag beside a flagged one. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_FLAGGED)]));
    chat('s1');

    await screen.findByRole('button', { name: MAY_NOT_BACK });
    expect(flags()).toHaveLength(1);
  });

  it('leaves the flagged text without an underline', async () => {
    /** The answer text is unmarked: only the flag shows. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_FLAGGED)]));
    chat('s1');

    await screen.findByRole('button', { name: MAY_NOT_BACK });
    expect(screen.getByText(FEE).className).not.toContain('underline');
    expect(tinted()).toEqual([]);
  });

  it('tints the text a flag is about while the flag is hovered', async () => {
    /** Hovering a flag shows which text it concerns. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_FLAGGED)]));
    chat('s1');

    await userEvent.hover(await screen.findByRole('button', { name: MAY_NOT_BACK }));
    expect(tinted()).toEqual([FEE]);
  });

  it('puts the flag after the sentence that lacks backing, not after the whole claim', async () => {
    /** When only part of a claim lacks backing, the flag is about that sentence alone. */
    const LATE = 'It is paid in advance';
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED,
      { text: `${FEE}. ${LATE}`, verdict: 'unsupported', chunk_ids: [B], supporting: [], unbacked: [LATE] })],
      { content: `${HOUSE} [1]. ${FEE}. ${LATE} [2].${SOURCES}` }));
    chat('s1');

    await userEvent.hover(await screen.findByRole('button', { name: MAY_NOT_BACK }));
    expect(tinted()).toEqual([LATE]);
  });

  it('puts the flag after the whole claim when the result names no sentence', async () => {
    /** A check result saved before it named the sentences lacking backing flags the whole claim. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED,
      { text: FEE, verdict: 'unsupported', chunk_ids: [B], supporting: [] })]));
    chat('s1');

    await userEvent.hover(await screen.findByRole('button', { name: MAY_NOT_BACK }));
    expect(tinted()).toEqual([FEE]);
  });

  it('lists a flagged claim below the answer when its text is not in the answer', async () => {
    /** A flag whose text cannot be found in the answer is still shown, under the answer, with its flag. */
    history(answer(2, [CITATIONS, checked(
      { text: 'Bygglov takes ten weeks', verdict: 'unsupported', chunk_ids: [B], supporting: [], unbacked: [] })]));
    chat('s1');

    expect(await screen.findByText('Bygglov takes ten weeks')).toBeInTheDocument();
    expect(flags()).toHaveLength(1);
  });

  it('gives the hover text in Swedish on the Swedish page', async () => {
    /** The flag's text follows the page language. */
    window.localStorage.setItem(LANGUAGE_STORAGE_KEY, 'sv');
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_FLAGGED)]));
    chat('s1');

    expect(await screen.findByRole('button', { name: 'Källorna stöder kanske inte det här påståendet' }))
      .toBeInTheDocument();
    expect(screen.getByText('1 påstående kunde inte bekräftas av källorna.')).toBeInTheDocument();
  });
});

describe('the count of claims that could not be confirmed', () => {
  const flagged = (text: string) => ({ text, verdict: 'unsupported', chunk_ids: [B], supporting: [], unbacked: [] });

  it('says that one claim could not be confirmed', async () => {
    /** One line under the answer counts the flagged claims. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, flagged(FEE))]));
    chat('s1');

    expect(await screen.findByText('1 claim could not be confirmed by the sources.')).toBeInTheDocument();
  });

  it('counts every flagged claim', async () => {
    /** Two flagged claims give a count of two. */
    history(answer(2, [CITATIONS, checked(flagged(HOUSE), flagged(FEE))]));
    chat('s1');

    expect(await screen.findByText('2 claims could not be confirmed by the sources.')).toBeInTheDocument();
  });

  it('shows no count and no flag when nothing is flagged', async () => {
    /** An answer whose claims are all supported carries neither. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED)]));
    chat('s1');

    await screen.findByText(new RegExp(HOUSE));
    expect(screen.queryByText(/could not be confirmed/)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: MAY_NOT_BACK })).not.toBeInTheDocument();
  });

  it('shows no count and no flag on an answer saved before the check', async () => {
    /** An answer without a check result is shown as it was. */
    history(answer(2, [CITATIONS]));
    chat('s1');

    await screen.findByText(new RegExp(HOUSE));
    expect(screen.queryByText(/could not be confirmed/)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: MAY_NOT_BACK })).not.toBeInTheDocument();
  });
});

describe('a flag opens the claim with its sources', () => {
  const CLAIM_VIEW = { name: 'Claim that could not be confirmed' };
  const FEE_FLAGGED = { text: FEE, verdict: 'unsupported', chunk_ids: [B], supporting: [], unbacked: [FEE] };
  const FEE_UNCITED = { text: FEE, verdict: 'uncited', chunk_ids: [], supporting: [], unbacked: [] };

  it('shows the claim and why it is flagged', async () => {
    /** Clicking a flag opens the source panel with the claim and its reason on top. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_FLAGGED)]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: MAY_NOT_BACK }));
    const view = within(screen.getByRole('region', CLAIM_VIEW));
    expect(view.getByText(FEE)).toBeInTheDocument();
    expect(view.getByText('The cited sources do not say this.')).toBeInTheDocument();
  });

  it('shows the source texts the claim cites', async () => {
    /** The cited chunks follow the claim, so the reader can compare. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_FLAGGED)]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: MAY_NOT_BACK }));
    const panel = within(screen.getByRole('dialog'));
    expect(panel.getAllByText('Taxa.').length).toBeGreaterThan(0);
    expect(panel.queryByText('Bygglov krävs.')).not.toBeInTheDocument();
  });

  it('shows a claim with no source without a source part', async () => {
    /** An uncited claim opens the panel with the claim and the reason only. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_UNCITED)]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: NO_SOURCE }));
    const panel = within(screen.getByRole('dialog'));
    expect(panel.getByText('No source is cited for this claim.')).toBeInTheDocument();
    expect(panel.queryByText('Taxa.')).not.toBeInTheDocument();
    expect(panel.queryByText('Bygglov krävs.')).not.toBeInTheDocument();
  });

  it('shows the other claim when another flag is clicked', async () => {
    /** The panel follows the flag clicked last. */
    history(answer(2, [CITATIONS, checked(
      { text: HOUSE, verdict: 'unsupported', chunk_ids: [A], supporting: [], unbacked: [HOUSE] }, FEE_UNCITED)]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: MAY_NOT_BACK }));
    await userEvent.click(screen.getByRole('button', { name: NO_SOURCE }));
    const view = within(screen.getByRole('region', CLAIM_VIEW));
    expect(view.getByText(FEE)).toBeInTheDocument();
    expect(view.queryByText(HOUSE)).not.toBeInTheDocument();
  });

  it('opens a claim listed under the answer', async () => {
    /** A flagged claim whose text is not in the answer opens the same panel from its line under the answer. */
    history(answer(2, [CITATIONS, checked(
      { text: 'Bygglov takes ten weeks', verdict: 'unsupported', chunk_ids: [B], supporting: [], unbacked: [] })]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: MAY_NOT_BACK }));
    expect(within(screen.getByRole('region', CLAIM_VIEW)).getByText('Bygglov takes ten weeks')).toBeInTheDocument();
  });

  it('opens a citation number without a claim view', async () => {
    /** A citation chip still opens its source alone. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_FLAGGED)]));
    chat('s1');

    await screen.findByRole('button', { name: MAY_NOT_BACK });
    await userEvent.click(screen.getByRole('button', { name: '1' }));
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.queryByRole('region', CLAIM_VIEW)).not.toBeInTheDocument();
  });

  it('gives the reason in Swedish on the Swedish page', async () => {
    /** The claim view follows the page language. */
    window.localStorage.setItem(LANGUAGE_STORAGE_KEY, 'sv');
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, FEE_UNCITED)]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: 'Ingen källa angiven' }));
    expect(screen.getByText('Ingen källa anges för det här påståendet.')).toBeInTheDocument();
  });
});

describe('an answer while the next question is typed', () => {
  it('keeps its citation numbers and flags as they are', async () => {
    /** Typing draws the chat again at every key: the numbers and flags of the answers stay the same elements, so
     *  they neither flicker nor play their entrance again. */
    history(answer(2, [CITATIONS, checked(HOUSE_SUPPORTED, { text: FEE, verdict: 'unsupported', chunk_ids: [B], unbacked: [FEE] })]));
    chat('s1');
    const number = (await screen.findAllByRole('button', { name: '1' }))[0];
    const flag = screen.getByRole('button', { name: MAY_NOT_BACK });

    await userEvent.type(screen.getByPlaceholderText('Ask about building permits...'), 'And the fee?');

    expect(screen.getAllByRole('button', { name: '1' })[0]).toBe(number);
    expect(screen.getByRole('button', { name: MAY_NOT_BACK })).toBe(flag);
  });
});

describe('one source panel for the whole chat', () => {
  const SOURCE = (name: string) => ({ name, level: 2 });
  const twoAnswers = () => history(
    answer(2, [CITATIONS]),
    { id: 3, role: 'user', content: 'And the fee?', session_id: 's1', created_at: '2026-11-12T10:01:00Z' },
    answer(4, [CITATIONS]),
  );

  it('shows the source clicked last, also when it belongs to another answer', async () => {
    /** A number clicked in a second answer replaces the source of the first: one panel, never two. */
    twoAnswers();
    chat('s1');

    await userEvent.click((await screen.findAllByRole('button', { name: '1' }))[0]);
    expect(screen.getByRole('heading', SOURCE('PBL, 9 kap. 4 §'))).toBeInTheDocument();

    await userEvent.click(screen.getAllByRole('button', { name: '2' })[1]);
    expect(screen.getByRole('heading', SOURCE('Ydre – Bygglovstaxa'))).toBeInTheDocument();
    expect(screen.queryByRole('heading', SOURCE('PBL, 9 kap. 4 §'))).not.toBeInTheDocument();
  });

  it('gives its place to the map when the map is opened', async () => {
    /** The map button shows the map, so the source panel that had its place closes. */
    twoAnswers();
    chat('s1');
    await userEvent.click((await screen.findAllByRole('button', { name: '1' }))[0]);

    await userEvent.click(screen.getByRole('button', { name: 'Open map' }));

    expect(screen.getByRole('complementary', { name: 'Map' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', SOURCE('PBL, 9 kap. 4 §'))).not.toBeInTheDocument();
  });

  it('closes when another chat is opened', async () => {
    /** The panel showed a source of the chat that was open. */
    twoAnswers();
    server.use(http.get('*/api/sessions/s2', () => HttpResponse.json([])));
    const view = chat('s1');
    await userEvent.click((await screen.findAllByRole('button', { name: '1' }))[0]);

    view.rerender(createElement(Chat, { sessionId: 's2', onSessionCreated: () => undefined }));

    await waitFor(() => expect(screen.queryByRole('heading', SOURCE('PBL, 9 kap. 4 §'))).not.toBeInTheDocument());
  });
});

describe('an answer whose check could not run', () => {
  it('says that its claims could not be checked', async () => {
    /** A failed check leaves the answer with a one-line notice. */
    history(answer(2, [CITATIONS, { stage: 'claim_check', data: { status: 'failed', claims: [] } }]));
    chat('s1');

    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
  });

  it('keeps the answer itself', async () => {
    /** The answer of a failed check is shown in full beside the notice. */
    history(answer(2, [CITATIONS, { stage: 'claim_check', data: { status: 'failed', claims: [] } }]));
    chat('s1');

    await screen.findByText(NOTICE);
    expect(screen.getByText(new RegExp(FEE))).toBeInTheDocument();
  });

  it('gives no notice to an answer saved before the check existed', async () => {
    /** Of an old answer without a check and a failed one, only the failed one has the notice. */
    history(answer(2, [CITATIONS]), answer(4, [CITATIONS, { stage: 'claim_check', data: { status: 'failed', claims: [] } }]));
    chat('s1');

    await screen.findByText(NOTICE);
    expect(screen.getAllByText(NOTICE)).toHaveLength(1);
  });
});

describe('the source panel of a checked answer', () => {
  const UNDERLINED = 'Supports a claim in the answer';
  const NEEDED = 'Bygglov krävs för en ny byggnad.';
  const FEE_RULE = 'Avgiften är 12 000 kr.';
  const PANEL_CITATIONS = {
    stage: 'citations',
    data: {
      items: [
        { n: 1, label: 'PBL, 9 kap. 4 §', chunks: [{ source: 'PBL, 9 kap. 4 §', chunk_id: A,
          content: `${NEEDED} Ansökan lämnas till byggnadsnämnden. ${FEE_RULE}` }] },
        { n: 2, label: 'Ydre – Bygglovstaxa', chunks: [{ source: 'Ydre – Bygglovstaxa', chunk_id: B, content: 'Taxa.' }] },
      ],
    },
  };

  function supportedBy(text: string, sentence: string) {
    return { text, verdict: 'supported', chunk_ids: [A], supporting: [{ chunk_id: A, sentence }] };
  }

  async function openFirstChip() {
    chat('s1');
    await userEvent.click((await screen.findAllByRole('button', { name: '1' }))[0]);
  }

  function underlined(): (string | null)[] {
    return screen.queryAllByTitle(UNDERLINED).map((element) => element.textContent);
  }

  it('underlines the sentence of the cited chunk that backs a claim', async () => {
    /** After the check, the chip's panel underlines the chunk sentence that supports the claim. */
    history(answer(2, [PANEL_CITATIONS, checked(supportedBy(HOUSE, NEEDED))]));
    await openFirstChip();

    expect(underlined()).toEqual([NEEDED]);
  });

  it('underlines the sentences of every claim that cites the chunk', async () => {
    /** A chunk cited by two claims underlines the supporting sentence of each. */
    history(answer(2, [PANEL_CITATIONS, checked(supportedBy(HOUSE, NEEDED), supportedBy(FEE, FEE_RULE))]));
    await openFirstChip();

    expect(underlined()).toEqual([NEEDED, FEE_RULE]);
  });

  it('underlines the supporting sentence in a panel opened before the check arrived', async () => {
    /** A source opened while the claims are checked gets its underline when the result comes, without reopening. */
    const stream = fedStream(...UNTIL_CHECK);
    answerWith(stream);
    chat();
    await ask();
    await screen.findByText(CHECKING);
    await userEvent.click(screen.getByRole('button', { name: '1' }));
    expect(within(screen.getByRole('dialog')).getByText('Bygglov krävs.')).toBeInTheDocument();
    expect(underlined()).toEqual([]);

    stream.push(...result(CHECK_FLAGGED));
    stream.close();

    await waitFor(() => expect(underlined()).toEqual(['Bygglov krävs.']));
  });

  it('shows the chunk without underline for an answer saved before the check', async () => {
    /** An old message with no check result opens its chunk with nothing underlined. */
    history(answer(2, [PANEL_CITATIONS]));
    await openFirstChip();

    expect(underlined()).toEqual([]);
  });

  it('shows the chunk without underline when the check failed', async () => {
    /** A failed check has no supporting sentences, so nothing in the chunk is underlined. */
    history(answer(2, [PANEL_CITATIONS, { stage: 'claim_check', data: { status: 'failed', claims: [] } }]));
    await openFirstChip();

    expect(underlined()).toEqual([]);
  });
});

// A stream whose deltas the test sends one at a time; `null` ends it
function liveStream() {
  let push: (event: object | null) => void = () => {};
  server.use(http.post('*/api/chat/stream', () => {
    const body = new ReadableStream({
      start(controller) {
        push = (event) => (event === null ? controller.close()
          : controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`)));
      },
    });
    return new HttpResponse(body, { headers: { 'Content-Type': 'text/event-stream' } });
  }));
  return (event: object | null) => push(event);
}

describe('the history after a question', () => {
  it('tells the page when the server has named a new chat', async () => {
    /** After the first answer the server names the chat with a short summary (AID-122): the page refreshes the
     *  history, so the sidebar shows the new title without a reload. */
    const onTitled = vi.fn();
    server.use(http.post('*/api/chat/stream', () => sse(
      { type: 'session_id', session_id: 's1' },
      { type: 'response.output_text.delta', delta: 'Yes.' },
      { type: 'done', session_id: 's1' },
      { type: 'title', session_id: 's1', title: 'Bygglov för garage' },
    )));
    render(createElement(Chat, { sessionId: null, onSessionCreated: () => undefined, onTitled }), { wrapper: LanguageProvider });

    await ask();

    await waitFor(() => expect(onTitled).toHaveBeenCalledTimes(1));
  });

  it('tells the page when a question is sent in a chat of the history', async () => {
    /** The server notes the chat as written in when it takes the question: the page refreshes the history, where
     *  the chat now belongs under today, without waiting for the answer. */
    const onAsked = vi.fn();
    history();
    server.use(http.post('*/api/chat/stream', () => openStream({ type: 'session_id', session_id: 's1' })));
    render(createElement(Chat, { sessionId: 's1', onSessionCreated: () => undefined, onAsked }), { wrapper: LanguageProvider });
    await screen.findByText('Do I need bygglov in Ydre?');

    await ask();

    await waitFor(() => expect(onAsked).toHaveBeenCalledTimes(1));
  });

  it('does not tell the page when the server refused the question', async () => {
    /** A question the server did not take was not written in the chat. */
    const onAsked = vi.fn();
    history();
    server.use(http.post('*/api/chat/stream', () => HttpResponse.json({ detail: 'No API key' }, { status: 400 })));
    render(createElement(Chat, { sessionId: 's1', onSessionCreated: () => undefined, onAsked }), { wrapper: LanguageProvider });
    await screen.findByText('Do I need bygglov in Ydre?');

    await ask();

    await screen.findByText(/No API key/);
    expect(onAsked).not.toHaveBeenCalled();
  });

  it('leaves a new chat to the announcement of its session', async () => {
    /** A chat that did not exist reaches the history through onSessionCreated, not through onAsked as well. */
    const onAsked = vi.fn();
    const onSessionCreated = vi.fn();
    server.use(http.post('*/api/chat/stream', () => sse(
      { type: 'session_id', session_id: 's1' },
      { type: 'response.output_text.delta', delta: 'Yes.' },
      { type: 'done', session_id: 's1' },
    )));
    render(createElement(Chat, { sessionId: null, onSessionCreated, onAsked }), { wrapper: LanguageProvider });

    await ask();

    await waitFor(() => expect(onSessionCreated).toHaveBeenCalledWith('s1'));
    expect(onAsked).not.toHaveBeenCalled();
  });
});

describe('typing while an answer is on its way', () => {
  const INPUT = 'Ask about building permits...';

  async function streaming() {
    const push = liveStream();
    const view = chat();
    await ask();
    push({ type: 'session_id', session_id: 's9' });
    push({ type: 'response.output_text.delta', delta: 'The first part.' });
    await screen.findByText(written(/The first part/));
    return Object.assign(push, { view });
  }

  it('takes the next question while the answer streams', async () => {
    /** The input stays open while an answer streams, so the next question can be written. */
    await streaming();

    await userEvent.type(screen.getByPlaceholderText(INPUT), 'And in Uppsala?');

    expect(screen.getByPlaceholderText(INPUT)).toHaveValue('And in Uppsala?');
  });

  it('does not send the next question before the answer is done', async () => {
    /** Stop stands in for Send and Enter does nothing until the answer is finished; the typed question is kept. */
    let posts = 0;
    await streaming();
    server.use(http.post('*/api/chat/stream', () => {
      posts += 1;
      return sse({ type: 'done', session_id: 's9' });
    }));

    await userEvent.type(screen.getByPlaceholderText(INPUT), 'And in Uppsala?{Enter}');

    expect(screen.queryByRole('button', { name: 'Send' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Stop' })).toBeInTheDocument();
    expect(posts).toBe(0);
    expect(screen.getByPlaceholderText(INPUT)).toHaveValue('And in Uppsala?');
  });

  it('sends the typed question once the answer is done, in the same new chat', async () => {
    /** The question written meanwhile goes out as it stands, in the session the first answer created, with it. */
    server.use(http.get('*/api/sessions/s9', () => HttpResponse.json([])));
    const push = await streaming();
    await userEvent.type(screen.getByPlaceholderText(INPUT), 'And in Uppsala?');
    push({ type: 'response.completed' });
    push({ type: 'done', session_id: 's9' });
    push(null);
    // The page passes the new session back, as onSessionCreated makes it do
    push.view.rerender(createElement(Chat, { sessionId: 's9', onSessionCreated: () => undefined }));
    const sent: { session_id?: string; messages?: { role: string; content: string }[] }[] = [];
    server.use(http.post('*/api/chat/stream', async ({ request }) => {
      sent.push(await request.json() as (typeof sent)[number]);
      return sse({ type: 'done', session_id: 's9' });
    }));

    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    await userEvent.click(screen.getByRole('button', { name: 'Send' }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].session_id).toBe('s9');
    expect(sent[0].messages?.at(-1)).toEqual({ role: 'user', content: 'And in Uppsala?' });
    expect(sent[0].messages?.some((m) => m.content.includes('The first part.'))).toBe(true);
  });

  it('does not send while a reopened answer is still being checked', async () => {
    /** An answer left to finish in the background (saved as streaming) keeps Send off until it is done. */
    history(answer(2, [CITATIONS], { status: 'streaming' }));
    chat('s1');
    await screen.findByText(CHECKING);

    await userEvent.type(screen.getByPlaceholderText(INPUT), 'And in Uppsala?');

    expect(screen.queryByRole('button', { name: 'Send' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Stop' })).toBeInTheDocument();
  });
});

describe('scrolling while an answer streams', () => {
  const scrolled = vi.mocked(Element.prototype.scrollIntoView);

  // The reader's place in the conversation: `fromBottom` px above its end (jsdom has no layout)
  function scrollTo(fromBottom: number) {
    const conversation = screen.getByRole('region', { name: 'Conversation' });
    Object.defineProperty(conversation, 'scrollHeight', { configurable: true, value: 3000 });
    Object.defineProperty(conversation, 'clientHeight', { configurable: true, value: 600 });
    conversation.scrollTop = 3000 - 600 - fromBottom;
    fireEvent.scroll(conversation);
  }

  async function streamFirstPart() {
    const push = liveStream();
    chat();
    await ask();
    push({ type: 'session_id', session_id: 's9' });
    scrolled.mockClear();
    push({ type: 'response.output_text.delta', delta: 'The first part.' });
    await screen.findByText(written(/The first part/));
    // The scroll runs in an effect after the text is in the DOM: let it run before the test scrolls
    await waitFor(() => expect(scrolled).toHaveBeenCalled());
    return push;
  }

  async function nextPart(push: (event: object) => void, text: string) {
    scrolled.mockClear();
    push({ type: 'response.output_text.delta', delta: ` ${text}` });
    await screen.findByText(written(new RegExp(text)));
  }

  it('leaves the view where the reader scrolled up to', async () => {
    /** Scrolling up during streaming is not undone by the next piece of text. */
    const push = await streamFirstPart();
    scrollTo(1500);

    await nextPart(push, 'The second part.');

    expect(scrolled).not.toHaveBeenCalled();
  });

  it('follows the new text while the reader is at the bottom', async () => {
    /** A reader at the bottom of the conversation sees each new piece of the answer. */
    const push = await streamFirstPart();
    scrollTo(0);

    await nextPart(push, 'The second part.');

    await waitFor(() => expect(scrolled).toHaveBeenCalled());
  });

  it('follows again once the reader is back at the bottom', async () => {
    /** Scrolling back down to the end makes the chat follow the new text again. */
    const push = await streamFirstPart();
    scrollTo(1500);
    await nextPart(push, 'The second part.');
    scrollTo(0);

    await nextPart(push, 'The third part.');

    await waitFor(() => expect(scrolled).toHaveBeenCalled());
  });

  it('scrolls down to a question sent while scrolled up', async () => {
    /** Sending a question brings the reader to it even after scrolling up. */
    server.use(
      http.post('*/api/chat/stream', () => sse(
        { type: 'session_id', session_id: 's9' },
        { type: 'response.output_text.delta', delta: 'The first answer.' },
        { type: 'response.completed' },
        { type: 'done', session_id: 's9' },
      )),
      http.get('*/api/sessions/s9', () => HttpResponse.json([])),
    );
    chat();
    await ask();
    await waitFor(() => expect(screen.getByPlaceholderText('Ask about building permits...').closest('form')).toHaveAttribute('aria-busy', 'false'));
    scrollTo(1500);
    liveStream();
    scrolled.mockClear();

    await ask();

    expect(scrolled).toHaveBeenCalled();
  });

  it('opens another saved chat at its latest message after scrolling up', async () => {
    /** A saved chat opened after scrolling up elsewhere still shows its latest message. */
    history(answer(2, []));
    const view = chat('s1');
    await screen.findByText('Do I need bygglov in Ydre?');
    scrollTo(1500);
    server.use(http.get('*/api/sessions/s2', () => HttpResponse.json([
      { id: 5, role: 'user', content: 'Another question', session_id: 's2', created_at: '2026-11-12T11:00:00Z' },
    ])));
    scrolled.mockClear();

    view.rerender(createElement(Chat, { sessionId: 's2', onSessionCreated: () => undefined }));
    await screen.findByText('Another question');

    expect(scrolled).toHaveBeenCalled();
  });
});

// The agent's question card (#91)
const USE = 'What will the building be used for?';
const SIZE = 'Roughly how large will it be?';

const QUESTION = { id: 1, role: 'user', content: 'Can I build a house on my plot?', session_id: 's1',
                   created_at: '2026-11-12T10:00:00Z' };

function card(data: object, content = `${USE}\n${SIZE}`) {
  return { id: 2, role: 'assistant', content, session_id: 's1', created_at: '2026-11-12T10:00:05Z', status: 'done',
           trace: [{ type: 'pipeline', stage: 'choices', data }] };
}

const TWO = card({ questions: [{ question: USE, options: ['A permanent home', 'A holiday home'] },
                               { question: SIZE, options: [] }], offer_pin: false });
const ONE = card({ questions: [{ question: USE, options: ['A permanent home', 'A holiday home'] }], offer_pin: false },
                 USE);

type Sent = { messages: { role: string; content: string }[]; answer_to_question?: boolean };

/** The chat with `history`, recording the next message it sends. */
function chatWith(history: object[]) {
  const sent: { body: Sent | null } = { body: null };
  server.use(
    http.get('*/api/sessions/s1', () => HttpResponse.json(history)),
    http.post('*/api/chat/stream', async ({ request }) => {
      sent.body = (await request.json()) as Sent;
      return sse({ type: 'session_id', session_id: 's1' }, { type: 'done', session_id: 's1' });
    }),
  );
  chat('s1');
  return sent;
}

async function sentReply(sent: { body: Sent | null }) {
  await waitFor(() => expect(sent.body).not.toBeNull());
  return sent.body!;
}

describe('the question card', () => {
  it('shows each question with its own options', async () => {
    chatWith([QUESTION, TWO]);
    const use = await screen.findByRole('group', { name: USE });
    expect(within(use).getByRole('button', { name: 'A permanent home' })).toBeInTheDocument();
    expect(within(use).getByRole('button', { name: 'A holiday home' })).toBeInTheDocument();
  });

  it('shows an open question with only a text field', async () => {
    /** Where a few likely answers do not exist, the question has no option buttons. */
    chatWith([QUESTION, TWO]);
    const size = await screen.findByRole('group', { name: SIZE });
    expect(within(size).queryAllByRole('button')).toHaveLength(0);
    expect(within(size).getByRole('textbox', { name: 'Other' })).toBeInTheDocument();
  });

  it('gives a question with options an "Other" field too', async () => {
    chatWith([QUESTION, TWO]);
    const use = await screen.findByRole('group', { name: USE });
    expect(within(use).getByRole('textbox', { name: 'Other' })).toBeInTheDocument();
  });

  it('sends a clicked option of a single question at once, as the answer to the card', async () => {
    const sent = chatWith([QUESTION, ONE]);
    await userEvent.click(await screen.findByRole('button', { name: 'A permanent home' }));
    const body = await sentReply(sent);
    expect(body.messages.at(-1)).toEqual({ role: 'user', content: 'A permanent home' });
    expect(body.answer_to_question).toBe(true);
  });

  it('sends what is typed in "Other" of a single question', async () => {
    const sent = chatWith([QUESTION, ONE]);
    const use = await screen.findByRole('group', { name: USE });
    await userEvent.type(within(use).getByRole('textbox', { name: 'Other' }), 'A studio for my pottery{Enter}');
    expect((await sentReply(sent)).messages.at(-1)!.content).toBe('A studio for my pottery');
  });

  it('sends the answers to several questions together, one line per question', async () => {
    /** All missing facts go back to the agent in one message. */
    const sent = chatWith([QUESTION, TWO]);
    const use = await screen.findByRole('group', { name: USE });
    await userEvent.click(within(use).getByRole('button', { name: 'A permanent home' }));
    await userEvent.type(within(screen.getByRole('group', { name: SIZE })).getByRole('textbox', { name: 'Other' }),
                         'About 120 m²');
    await userEvent.click(screen.getByRole('button', { name: 'Send answer' }));
    const body = await sentReply(sent);
    expect(body.messages.at(-1)!.content).toBe(`${USE} A permanent home\n${SIZE} About 120 m²`);
    expect(body.answer_to_question).toBe(true);
  });

  it('does not send several questions on the first click', async () => {
    /** With more than one question, picking an option only selects it. */
    const sent = chatWith([QUESTION, TWO]);
    const use = await screen.findByRole('group', { name: USE });
    await userEvent.click(within(use).getByRole('button', { name: 'A permanent home' }));
    expect(sent.body).toBeNull();
  });

  it('cannot send the card before any question has an answer', async () => {
    chatWith([QUESTION, TWO]);
    await screen.findByRole('group', { name: USE });
    expect(screen.getByRole('button', { name: 'Send answer' })).toBeDisabled();
  });

  it('leaves an unanswered question out of the reply', async () => {
    /** The user may answer only part of the card; the agent then states assumptions for the rest. */
    const sent = chatWith([QUESTION, TWO]);
    const use = await screen.findByRole('group', { name: USE });
    await userEvent.click(within(use).getByRole('button', { name: 'A holiday home' }));
    await userEvent.click(screen.getByRole('button', { name: 'Send answer' }));
    expect((await sentReply(sent)).messages.at(-1)!.content).toBe(`${USE} A holiday home`);
  });

  it('counts a message typed in the chat input as the answer to an open card', async () => {
    /** "Just answer" typed below the card must not get the same question again. */
    const sent = chatWith([QUESTION, TWO]);
    await screen.findByRole('group', { name: USE });
    await userEvent.type(screen.getByPlaceholderText('Ask about building permits...'), 'Just answer{Enter}');
    expect((await sentReply(sent)).answer_to_question).toBe(true);
  });

  it('offers to pin the place from a card that asks for it', async () => {
    chatWith([QUESTION, card({ questions: [{ question: 'Which plot do you mean?', options: [] }], offer_pin: true },
                             'Which plot do you mean?')]);
    await screen.findByRole('group', { name: 'Which plot do you mean?' });
    expect(screen.getByRole('button', { name: 'Pin it on the map' })).toBeInTheDocument();
  });

  it('keeps an answered card, locked, with the reply', async () => {
    /** Once answered, the card still shows its questions and what the user replied, and takes no input. */
    chatWith([QUESTION, TWO,
              { id: 3, role: 'user', content: `${USE} A holiday home`, session_id: 's1',
                created_at: '2026-11-12T10:01:00Z' },
              { id: 4, role: 'assistant', content: 'A holiday home needs bygglov.', session_id: 's1',
                created_at: '2026-11-12T10:01:30Z', status: 'done', trace: [] }]);
    const use = await screen.findByRole('group', { name: USE });
    expect(within(use).queryAllByRole('button')).toHaveLength(0);
    expect(within(use).queryAllByRole('textbox')).toHaveLength(0);
    expect(within(screen.getByRole('region', { name: 'Questions for you' })).getByText(/A holiday home/))
      .toBeInTheDocument();
  });

  it('still shows a question saved before the card, as one question', async () => {
    /** Older chats saved only the options; the message itself is the question. */
    chatWith([QUESTION, card({ options: ['A permanent home', 'A holiday home'] }, USE)]);
    const use = await screen.findByRole('group', { name: USE });
    expect(within(use).getByRole('button', { name: 'A permanent home' })).toBeInTheDocument();
  });
});

// --- the claim check runs while the reader carries on (#137) ----------------------------------------

const CHECKING = 'Checking the claims';
const CHECK_FLAGGED = { status: 'checked', claims: [
  HOUSE_SUPPORTED, { text: FEE, verdict: 'unsupported', chunk_ids: [B], supporting: [], unbacked: [FEE] }] };
const CHECK_FAILED = { status: 'failed', claims: [] };

// The events of an answer up to the start of its check: the text is complete, the check result is still to come
const UNTIL_CHECK = [
  { type: 'session_id', session_id: 's1' },
  { type: 'response.output_text.delta', delta: ANSWER },
  { type: 'pipeline', ...CITATIONS },
  { type: 'thinking', label: CHECKING },
];
const result = (data: object) => [
  { type: 'pipeline', stage: 'claim_check', data },
  { type: 'response.completed' },
  { type: 'done', session_id: 's1' },
];

// A stream the test feeds as it goes: the events given first, more with push, the end with push(..., close)
function fedStream(...first: object[]) {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const encode = (event: object) => new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`);
  const body = new ReadableStream<Uint8Array>({
    start(started) {
      controller = started;
      first.forEach((event) => controller.enqueue(encode(event)));
    },
  });
  return {
    response: () => new HttpResponse(body, { headers: { 'Content-Type': 'text/event-stream' } }),
    push: (...events: object[]) => events.forEach((event) => controller.enqueue(encode(event))),
    close: () => controller.close(),
  };
}

// Each question sent gets the next of `streams`
function answerWith(...streams: ReturnType<typeof fedStream>[]) {
  let sent = 0;
  server.use(http.post('*/api/chat/stream', () => streams[sent++].response()));
  return () => sent;
}

describe('sending while an answer is checked', () => {
  it('lets the finished text be copied while its claims are checked', async () => {
    /** The text is complete once the check starts: the copy button does not wait for the verdicts. */
    const user = userEvent.setup(); // gives the page a clipboard
    answerWith(fedStream(...UNTIL_CHECK));
    chat();
    await ask();
    await screen.findByText(CHECKING);

    await user.click(screen.getByRole('button', { name: 'Copy to clipboard' }));

    expect(await screen.findByText('Copied')).toBeInTheDocument();
    expect(await navigator.clipboard.readText()).toBe(`${HOUSE} [1]. ${FEE} [2].`);
  });

  it('lets the next question be sent once the answer text is finished', async () => {
    /** The check of an answer does not hold the next question back. */
    answerWith(fedStream(...UNTIL_CHECK));
    chat();
    await ask();
    await screen.findByText(CHECKING);

    await userEvent.type(screen.getByPlaceholderText('Ask about building permits...'), 'And the fee?');
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
  });

  it('sends the next question while the earlier answer is checked', async () => {
    /** A question sent during the check reaches the server. */
    const sent = answerWith(fedStream(...UNTIL_CHECK), fedStream({ type: 'session_id', session_id: 's1' }));
    chat();
    await ask();
    await screen.findByText(CHECKING);

    await ask();
    await waitFor(() => expect(sent()).toBe(2));
  });

  it('puts the check result on the earlier answer when a later one is streaming', async () => {
    /** A result that arrives after the next question was sent lands on the answer it checked. */
    const first = fedStream(...UNTIL_CHECK);
    const second = fedStream({ type: 'session_id', session_id: 's1' },
                              { type: 'response.output_text.delta', delta: 'The second answer' });
    answerWith(first, second);
    chat();
    await ask();
    await screen.findByText(CHECKING);
    await ask();
    await screen.findByText(written('The second answer'));

    first.push(...result(CHECK_FLAGGED));
    first.close();

    await userEvent.hover(await screen.findByRole('button', { name: MAY_NOT_BACK }));
    expect(tinted()).toEqual([FEE]);
    expect(screen.getByText(written('The second answer'))).toBeInTheDocument();
  });

  it('keeps writing the later answer after the earlier check has landed', async () => {
    /** The later answer goes on streaming into its own message once the earlier result is in. */
    const first = fedStream(...UNTIL_CHECK);
    const second = fedStream({ type: 'session_id', session_id: 's1' },
                              { type: 'response.output_text.delta', delta: 'The second' });
    answerWith(first, second);
    chat();
    await ask();
    await screen.findByText(CHECKING);
    await ask();
    await screen.findByText(written('The second'));

    first.push(...result(CHECK_FLAGGED));
    first.close();
    await screen.findByRole('button', { name: MAY_NOT_BACK });
    second.push({ type: 'response.output_text.delta', delta: ' answer goes on' });

    expect(await screen.findByText(written('The second answer goes on'))).toBeInTheDocument();
    expect(screen.getAllByText(new RegExp(FEE))).toHaveLength(1);
  });
});

describe('the status line of an answer being checked', () => {
  it('shows on the answer while its claims are checked', async () => {
    /** A discreet line under the finished text says the check is running. */
    answerWith(fedStream(...UNTIL_CHECK));
    chat();
    await ask();

    expect(await screen.findByText(CHECKING)).toBeInTheDocument();
    expect(screen.getByText(new RegExp(FEE))).toBeInTheDocument();
  });

  it('is in Swedish on the Swedish page', async () => {
    /** The status line follows the page language. */
    window.localStorage.setItem(LANGUAGE_STORAGE_KEY, 'sv');
    answerWith(fedStream(...UNTIL_CHECK));
    chat();
    await userEvent.type(screen.getByRole('textbox'), 'Behöver jag bygglov i Ydre?');
    await userEvent.click(screen.getByRole('button', { name: 'Skicka' }));

    expect(await screen.findByText('Kontrollerar påståendena')).toBeInTheDocument();
  });

  it('goes away when the check is done and its result shows', async () => {
    /** With nothing sent meanwhile, the result replaces the status line. */
    const stream = fedStream(...UNTIL_CHECK);
    answerWith(stream);
    chat();
    await ask();
    await screen.findByText(CHECKING);

    stream.push(...result(CHECK_FLAGGED));
    stream.close();

    expect(await screen.findByRole('button', { name: MAY_NOT_BACK })).toBeInTheDocument();
    expect(screen.queryByText(CHECKING)).not.toBeInTheDocument();
  });

  it('stays on the earlier answer while a later one streams', async () => {
    /** Sending the next question does not end the earlier answer's status line. */
    answerWith(fedStream(...UNTIL_CHECK), fedStream({ type: 'session_id', session_id: 's1' },
                                                       { type: 'response.output_text.delta', delta: 'The second answer' }));
    chat();
    await ask();
    await screen.findByText(CHECKING);
    await ask();
    await screen.findByText(written('The second answer'));

    expect(screen.getByText(CHECKING)).toBeInTheDocument();
  });

  it('shows on an answer still being checked when its chat is reopened', async () => {
    /** A chat reopened during the check shows the status line on that answer. */
    history(answer(2, [CITATIONS], { status: 'streaming' }));
    chat('s1');

    expect(await screen.findByText(CHECKING)).toBeInTheDocument();
  });

  it('gives way to the result of a reopened answer once its check is done', async () => {
    /** The reopened answer gets its result without a reload by the reader. */
    history(answer(2, [CITATIONS], { status: 'streaming' }));
    chat('s1');
    await screen.findByText(CHECKING);

    history(answer(2, [CITATIONS, { stage: 'claim_check', data: CHECK_FLAGGED }]));

    expect(await screen.findByRole('button', { name: MAY_NOT_BACK }, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.queryByText(CHECKING)).not.toBeInTheDocument();
  });

  it('is absent from an answer saved before the check existed', async () => {
    /** An old answer without a check result shows no status line. */
    history(answer(2, [CITATIONS]));
    chat('s1');

    await screen.findByText(new RegExp(FEE));
    expect(screen.queryByText(CHECKING)).not.toBeInTheDocument();
    expect(screen.queryByText('Checking claims…')).not.toBeInTheDocument();
  });
});

describe('a check that could not run', () => {
  it('leaves a grey line in place of the status line', async () => {
    /** A failed check says so in grey, not amber, and the status line goes away. */
    const stream = fedStream(...UNTIL_CHECK);
    answerWith(stream);
    chat();
    await ask();
    await screen.findByText(CHECKING);

    stream.push(...result(CHECK_FAILED));
    stream.close();

    const notice = await screen.findByText(NOTICE);
    expect(notice.className).not.toContain('amber');
    expect(notice.className).toContain('zinc');
    expect(screen.queryByText(CHECKING)).not.toBeInTheDocument();
  });
});

// --- retrying a claim check that could not run (#139) -----------------------------------------------

describe('retrying a check that could not run', () => {
  const RETRY = { name: 'Try again' };
  // A failed check saved with what a retry needs, and one saved before retries existed
  const failed = { stage: 'claim_check', data: { ...CHECK_FAILED, message_id: 2, retry: { answer: 'raw' } } };
  const failedBefore = { stage: 'claim_check', data: CHECK_FAILED };
  // The retry of message 2 answers with `data`, once `release` is called when given `held`
  const retryAnswers = (data: object, held?: Promise<void>) => {
    const asked: string[] = [];
    server.use(http.post('*/api/chat/messages/:id/claim-check', async ({ params }) => {
      asked.push(String(params.id));
      await held;
      return HttpResponse.json(data);
    }));
    return asked;
  };

  it('offers to try again on an answer whose check could not run', async () => {
    /** The grey line of a failed check carries a retry button. */
    history(answer(2, [CITATIONS, failed]));
    chat('s1');

    await screen.findByText(NOTICE);
    expect(screen.getByRole('button', RETRY)).toBeInTheDocument();
  });

  it('asks the server to check that answer again', async () => {
    /** The button asks for the check of the answer it sits on. */
    history(answer(2, [CITATIONS, failed]));
    const asked = retryAnswers(CHECK_FLAGGED);
    chat('s1');

    await userEvent.click(await screen.findByRole('button', RETRY));
    await waitFor(() => expect(asked).toEqual(['2']));
  });

  it('shows the status line while the retry runs', async () => {
    /** During a retry the grey line and its button give way to the status line. */
    history(answer(2, [CITATIONS, failed]));
    let release: () => void = () => {};
    retryAnswers(CHECK_FLAGGED, new Promise<void>((resolve) => { release = resolve; }));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', RETRY));
    expect(await screen.findByText(CHECKING)).toBeInTheDocument();
    expect(screen.queryByText(NOTICE)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', RETRY)).not.toBeInTheDocument();
    release();
  });

  it('shows the flags once the retry has run', async () => {
    /** A retry that ran replaces the grey line by the result. */
    history(answer(2, [CITATIONS, failed]));
    retryAnswers(CHECK_FLAGGED);
    chat('s1');

    await userEvent.click(await screen.findByRole('button', RETRY));
    expect(await screen.findByRole('button', { name: MAY_NOT_BACK })).toBeInTheDocument();
    expect(screen.getByText('1 claim could not be confirmed by the sources.')).toBeInTheDocument();
    expect(screen.queryByText(NOTICE)).not.toBeInTheDocument();
    expect(screen.queryByText(CHECKING)).not.toBeInTheDocument();
  });

  it('brings the grey line and the button back when the retry could not run either', async () => {
    /** A retry that fails again leaves the answer as it was, to be retried once more. */
    history(answer(2, [CITATIONS, failed]));
    const asked = retryAnswers(failed.data);
    chat('s1');

    await userEvent.click(await screen.findByRole('button', RETRY));
    await waitFor(() => expect(asked).toHaveLength(1));
    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
    expect(screen.getByRole('button', RETRY)).toBeInTheDocument();
  });

  it('brings the grey line and the button back when the server cannot be reached', async () => {
    /** A retry the server refuses or drops is no result: the answer stays retryable. */
    history(answer(2, [CITATIONS, failed]));
    server.use(http.post('*/api/chat/messages/:id/claim-check', () => HttpResponse.json({ detail: 'down' }, { status: 500 })));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', RETRY));
    expect(await screen.findByRole('button', RETRY)).toBeInTheDocument();
    expect(screen.getByText(NOTICE)).toBeInTheDocument();
  });

  it('lets the next question be sent while a retry runs', async () => {
    /** A retry holds nothing back. */
    history(answer(2, [CITATIONS, failed]));
    let release: () => void = () => {};
    retryAnswers(CHECK_FLAGGED, new Promise<void>((resolve) => { release = resolve; }));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', RETRY));
    await screen.findByText(CHECKING);
    await userEvent.type(screen.getByPlaceholderText('Ask about building permits...'), 'And the fee?');
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
    release();
  });

  it('offers no retry on a failed check saved without what a retry needs', async () => {
    /** A check that failed before retries existed keeps its grey line alone. */
    history(answer(2, [CITATIONS, failedBefore]));
    chat('s1');

    await screen.findByText(NOTICE);
    expect(screen.queryByRole('button', RETRY)).not.toBeInTheDocument();
  });

  it('offers no retry on an answer whose check ran', async () => {
    /** A check that ran, whatever it found, is not offered again. */
    history(answer(2, [CITATIONS, { stage: 'claim_check', data: CHECK_FLAGGED }]));
    chat('s1');

    await screen.findByRole('button', { name: MAY_NOT_BACK });
    expect(screen.queryByRole('button', RETRY)).not.toBeInTheDocument();
  });

  it('offers no retry on an answer saved before the check existed', async () => {
    /** An answer that was never checked has no retry. */
    history(answer(2, [CITATIONS]));
    chat('s1');

    await screen.findByText(new RegExp(FEE));
    expect(screen.queryByRole('button', RETRY)).not.toBeInTheDocument();
  });

  it('names the button in Swedish on the Swedish page', async () => {
    /** The button follows the page language. */
    window.localStorage.setItem(LANGUAGE_STORAGE_KEY, 'sv');
    history(answer(2, [CITATIONS, failed]));
    chat('s1');

    expect(await screen.findByRole('button', { name: 'Försök igen' })).toBeInTheDocument();
  });
});

describe('the message box', () => {
  function asked(): { messages: { content: string }[] }[] {
    const sent: { messages: { content: string }[] }[] = [];
    server.use(http.post('*/api/chat/stream', async ({ request }) => {
      sent.push((await request.json()) as (typeof sent)[number]);
      return sse({ type: 'done', session_id: 's9' });
    }));
    return sent;
  }

  it('sends the question on Enter', async () => {
    /** Enter in the message box sends what was typed, as the Send button does. */
    const sent = asked();
    chat();

    await userEvent.type(screen.getByPlaceholderText('Ask about building permits...'), 'What can I build here?{Enter}');

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].messages.at(-1)!.content).toBe('What can I build here?');
  });

  it('starts a new line on Shift+Enter and keeps every line of a long question', async () => {
    /** Shift+Enter breaks the line without sending; the question is sent whole, both lines, once Send is pressed. */
    const sent = asked();
    chat();
    const field = screen.getByPlaceholderText('Ask about building permits...');

    await userEvent.type(field, 'A long question,{Shift>}{Enter}{/Shift}on two lines');
    expect(field).toHaveValue('A long question,\non two lines');
    expect(sent).toHaveLength(0);

    await userEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].messages.at(-1)!.content).toBe('A long question,\non two lines');
  });
});

// --- what an answer carries besides its text: copy, steps, sources -----------------------------------

describe('copying an answer', () => {
  const COPY = { name: 'Copy to clipboard' };

  it('copies the answer and says so', async () => {
    /** The copy button puts the answer's text on the clipboard, without its source list, and a notice says
     *  "Copied". */
    const user = userEvent.setup(); // gives the page a clipboard
    history(answer(2, [CITATIONS]));
    chat('s1');

    await user.click(await screen.findByRole('button', COPY));

    expect(await screen.findByText('Copied')).toBeInTheDocument();
    expect(await navigator.clipboard.readText()).toBe(`${HOUSE} [1]. ${FEE} [2].`);
  });

  it('takes the notice away after two seconds', async () => {
    /** "Copied" shows for two seconds, then goes. */
    userEvent.setup(); // gives the page a clipboard
    history(answer(2, [CITATIONS]));
    chat('s1');
    const copy = await screen.findByRole('button', COPY);
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      fireEvent.click(copy);
      await act(async () => {}); // the clipboard has taken the text
      expect(screen.getByText('Copied')).toBeInTheDocument();

      act(() => { vi.advanceTimersByTime(1900); });
      expect(screen.getByText('Copied')).toBeInTheDocument();

      act(() => { vi.advanceTimersByTime(200); });
      expect(screen.queryByText('Copied')).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('offers no copy button while the text is still being written', async () => {
    /** A half-written answer cannot be copied; the button comes once its text is finished. */
    const push = liveStream();
    chat();
    await ask();
    push({ type: 'session_id', session_id: 's9' });
    push({ type: 'response.output_text.delta', delta: 'The first part.' });
    await screen.findByText(written(/The first part/));

    expect(screen.queryByRole('button', COPY)).not.toBeInTheDocument();

    push({ type: 'done', session_id: 's9' });
    push(null);
    expect(await screen.findByRole('button', COPY)).toBeInTheDocument();
  });
});

describe('the start screen of a new chat', () => {
  it('asks a suggested question when its card is clicked', async () => {
    /** Clicking a suggestion sends it as the chat's first question. */
    let sent: { messages: { role: string; content: string }[] } | null = null;
    server.use(http.post('*/api/chat/stream', async ({ request }) => {
      sent = (await request.json()) as typeof sent;
      return sse({ type: 'session_id', session_id: 's9' }, { type: 'done', session_id: 's9' });
    }));
    chat();

    await userEvent.click(screen.getByRole('button', { name: SUGGESTION }));

    await waitFor(() => expect(sent).not.toBeNull());
    expect(sent!.messages).toEqual([{ role: 'user', content: SUGGESTION }]);
  });

  it('asks a pinned suggestion with its place and opens the map', async () => {
    /** The suggestion that comes with a pin sends its point as the chat's place and shows it on the map. */
    let sent: { messages: { role: string; content: string }[]; place: Record<string, unknown> | null } | null = null;
    server.use(http.post('*/api/chat/stream', async ({ request }) => {
      sent = (await request.json()) as typeof sent;
      return sse({ type: 'session_id', session_id: 's9' }, { type: 'done', session_id: 's9' });
    }));
    chat();

    await userEvent.click(screen.getByRole('button', { name: /eco-district/ }));

    await waitFor(() => expect(sent).not.toBeNull());
    expect(sent!.messages).toEqual([{ role: 'user', content: 'We want to build an eco-district of about 500 homes here in Ulleråker. What do the plans and the water protection allow?' }]);
    expect(sent!.place).toEqual({ lat: expect.closeTo(59.833, 2), lon: expect.closeTo(17.649, 2), label: 'Ulleråker, Uppsala' });
    expect(await screen.findByRole('complementary', { name: 'Map' })).toBeInTheDocument();
  });

  it('leaves the start screen once a question is asked', async () => {
    /** With the first question the headline and the suggestions give way to the conversation. */
    liveStream();
    chat();
    expect(screen.getByRole('heading', HEADLINE)).toBeInTheDocument();

    await ask();

    expect(screen.getByText('Do I need bygglov in Ydre?')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 1 })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: SUGGESTION })).not.toBeInTheDocument();
  });

  it('shows no start screen in a saved chat', async () => {
    /** A chat of the history is not a new chat, also when it holds no message. */
    server.use(http.get('*/api/sessions/s2', () => HttpResponse.json([])));
    chat('s2');

    await waitFor(() =>
      expect(screen.getByPlaceholderText(INPUT_PLACEHOLDER).closest('form')).toHaveAttribute('aria-busy', 'false'));
    expect(screen.queryByRole('heading', { level: 1 })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: SUGGESTION })).not.toBeInTheDocument();
  });
});

describe('the work log of an answer', () => {
  const SEARCH = JSON.stringify({ query: 'bygglov Ydre' });
  const ASKED = '“bygglov Ydre”';
  const FOUND = { type: 'tool_result', name: 'search', result: 'Three passages', chunks: 3, ms: 4200 };

  // A question whose agent has made one search that has not answered yet
  async function working() {
    const push = liveStream();
    chat();
    await ask();
    push({ type: 'session_id', session_id: 's9' });
    push({ type: 'tool_call', name: 'search', input: SEARCH });
    await screen.findByText(ASKED);
    return push;
  }

  it("lists the agent's steps while it works", async () => {
    /** Before the text starts the answer says "Working" and has one row per tool call: the tool and what it
     *  asked, then what it got and how long that took. */
    const push = await working();
    expect(screen.getByText('Working')).toBeInTheDocument();
    expect(screen.getByText('Search')).toBeInTheDocument();
    expect(screen.queryByText('3 passages')).not.toBeInTheDocument();

    push(FOUND);

    expect(await screen.findByText('3 passages')).toBeInTheDocument();
    expect(screen.getByText('4.2 s')).toBeInTheDocument();
  });

  it('folds the steps to one line once the text starts', async () => {
    /** With the first words of the answer the rows give way to one line, the time worked and the number of tool
     *  calls, which opens them again. */
    const push = await working();
    push(FOUND);
    push({ type: 'response.output_text.delta', delta: 'Yes, you do.' });

    const line = await screen.findByRole('button', { name: /Worked for \d+ s/ });
    expect(line).toHaveTextContent('1 tool call');
    expect(screen.queryByText('Working')).not.toBeInTheDocument();
    expect(screen.queryByText(ASKED)).not.toBeInTheDocument();

    await userEvent.click(line);
    expect(screen.getByText(ASKED)).toBeInTheDocument();
  });

  it('shows the saved steps of a reopened answer', async () => {
    /** An answer of the history keeps its steps, from its saved trace, behind a "Steps" line. */
    history(answer(2, [{ stage: 'call', data: { kind: 'tool', tool: 'search', name: 'search(bygglov Ydre)',
                                                 input: SEARCH, output: 'Three passages', matches: 3,
                                                 duration_ms: 4200 } }]));
    chat('s1');

    const line = await screen.findByRole('button', { name: /^Steps/ });
    expect(line).toHaveTextContent('1 tool call');
    expect(screen.queryByText(ASKED)).not.toBeInTheDocument();

    await userEvent.click(line);
    expect(screen.getByText('Search')).toBeInTheDocument();
    expect(screen.getByText(ASKED)).toBeInTheDocument();
    expect(screen.getByText('3 passages')).toBeInTheDocument();
    expect(screen.getByText('4.2 s')).toBeInTheDocument();
  });
});

describe('the pills under an answer', () => {
  const SOURCES_PILL = { name: /^Sources/ };
  const PIPELINE_PILL = { name: /^Inspect pipeline/ };
  const LISTED = (label: string) => ({ name: new RegExp(`${label}.*1 passage`) });
  // What the plain RAG found, for an answer without numbered citations
  const RETRIEVAL = { stage: 'retrieval', data: { agent: 'law', matches: [
    { source: 'PBL, 9 kap. 4 §', chunk_index: 3, distance: 0.42, content: 'Bygglov krävs för nybyggnad.' }] } };

  it('lists the numbered sources under Sources', async () => {
    /** The Sources pill opens the answer's numbered sources, each with its number of passages; one of them
     *  opens the source panel. */
    history(answer(2, [CITATIONS]));
    chat('s1');
    const pill = await screen.findByRole('button', SOURCES_PILL);
    expect(pill).toHaveTextContent('2');
    expect(screen.queryByRole('button', LISTED('Ydre – Bygglovstaxa'))).not.toBeInTheDocument();

    await userEvent.click(pill);
    expect(screen.getByRole('button', LISTED('Ydre – Bygglovstaxa'))).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', LISTED('PBL, 9 kap. 4 §')));
    expect(screen.getByRole('heading', { name: 'PBL, 9 kap. 4 §', level: 2 })).toBeInTheDocument();
  });

  it('opens one of the two at a time', async () => {
    /** Opening the pipeline inspector closes the source list. */
    history(answer(2, [CITATIONS]));
    chat('s1');
    const sources = await screen.findByRole('button', SOURCES_PILL);
    const pipeline = screen.getByRole('button', PIPELINE_PILL);

    await userEvent.click(sources);
    expect(sources).toHaveAttribute('aria-expanded', 'true');
    expect(pipeline).toHaveAttribute('aria-expanded', 'false');

    await userEvent.click(pipeline);
    expect(sources).toHaveAttribute('aria-expanded', 'false');
    expect(pipeline).toHaveAttribute('aria-expanded', 'true');
    expect(screen.queryByRole('button', LISTED('PBL, 9 kap. 4 §'))).not.toBeInTheDocument();
  });

  it('shows no pills while the answer is written', async () => {
    /** The pills come with the finished answer, not while its text streams. */
    const push = liveStream();
    chat();
    await ask();
    push({ type: 'session_id', session_id: 's9' });
    push({ type: 'pipeline', ...CITATIONS });
    push({ type: 'response.output_text.delta', delta: ANSWER });
    await screen.findByText(written(new RegExp(HOUSE)));

    expect(screen.queryByRole('button', SOURCES_PILL)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', PIPELINE_PILL)).not.toBeInTheDocument();

    push({ type: 'done', session_id: 's9' });
    push(null);
    expect(await screen.findByRole('button', SOURCES_PILL)).toBeInTheDocument();
    expect(screen.getByRole('button', PIPELINE_PILL)).toBeInTheDocument();
  });

  it('shows the retrieved chunks of a source', async () => {
    /** An answer without numbered citations lists the sources named under it; one of them shows the chunks
     *  that were retrieved from it. */
    history(answer(2, [RETRIEVAL]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', SOURCES_PILL));
    await userEvent.click(screen.getByRole('button', { name: /^PBL, 9 kap\. 4 §/ }));

    expect(screen.getByText('Bygglov krävs för nybyggnad.')).toBeInTheDocument();
    expect(screen.getByText('Law')).toBeInTheDocument();
  });

  it('says so when no chunk was recorded for a source', async () => {
    /** A source the trace holds no chunk of says that none was recorded. */
    history(answer(2, [RETRIEVAL]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', SOURCES_PILL));
    await userEvent.click(screen.getByRole('button', { name: /^Ydre – Bygglovstaxa/ }));

    expect(screen.getByText(/No chunk details were recorded for this answer/)).toBeInTheDocument();
    expect(screen.queryByText('Bygglov krävs för nybyggnad.')).not.toBeInTheDocument();
  });
});

describe('the source panel beside the map and the answers', () => {
  const PANEL_TITLE = { name: 'PBL, 9 kap. 4 §', level: 2 };
  const closePanel = () => userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Close' }));

  it('closes from its button', async () => {
    /** The panel's Close button takes the panel away. */
    history(answer(2, [CITATIONS]));
    chat('s1');
    await userEvent.click(await screen.findByRole('button', { name: '1' }));
    expect(screen.getByRole('heading', PANEL_TITLE)).toBeInTheDocument();

    await closePanel();

    expect(screen.queryByRole('heading', PANEL_TITLE)).not.toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('gives the map back when the source closes', async () => {
    /** A source opened over an open map takes its place: the map button offers the map again, and once the
     *  source is closed the map is shown as before. */
    history(answer(2, [CITATIONS]));
    chat('s1');
    const number = await screen.findByRole('button', { name: '1' });
    await userEvent.click(screen.getByRole('button', { name: 'Open map' }));
    expect(screen.getByRole('button', { name: 'Hide map' })).toHaveAttribute('aria-pressed', 'true');

    await userEvent.click(number);
    expect(screen.getByRole('button', { name: 'Open map' })).toHaveAttribute('aria-pressed', 'false');

    await closePanel();
    expect(screen.getByRole('button', { name: 'Hide map' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('complementary', { name: 'Map' })).toBeInTheDocument();
  });

  it('tints a flagged claim only in the answer it belongs to', async () => {
    /** Two answers flag the same claim, each for another sentence: the flag clicked in the second answer tints
     *  that answer's sentence alone. */
    const LATE = 'It is paid in advance';
    const lacking = (sentence: string) => answer(sentence === FEE ? 2 : 4, [CITATIONS, checked(HOUSE_SUPPORTED,
      { text: `${FEE}. ${LATE}`, verdict: 'unsupported', chunk_ids: [B], supporting: [], unbacked: [sentence] })],
      { content: `${HOUSE} [1]. ${FEE}. ${LATE} [2].${SOURCES}` });
    history(
      lacking(FEE),
      { id: 3, role: 'user', content: 'And the fee?', session_id: 's1', created_at: '2026-11-12T10:01:00Z' },
      lacking(LATE),
    );
    chat('s1');

    await userEvent.click((await screen.findAllByRole('button', { name: MAY_NOT_BACK }))[1]);

    expect(screen.getByRole('region', { name: 'Claim that could not be confirmed' })).toBeInTheDocument();
    expect(tinted()).toEqual([LATE]);
  });
});

// --- message actions (AID-79) -----------------------------------------------------------------------------------------

describe('answer actions', () => {
  const PBL_URL = 'https://www.riksdagen.se/pbl#9-4';
  const LINKED = {
    stage: 'citations',
    data: {
      items: [
        { n: 1, label: 'PBL, 9 kap. 4 §', chunks: [{ source: 'PBL', chunk_id: A, content: 'Bygglov krävs.', url: PBL_URL }] },
        { n: 2, label: 'Ydre – Bygglovstaxa', chunks: [{ source: 'Ydre', chunk_id: B, content: 'Taxa.' }] },
      ],
    },
  };
  const BODY = `${HOUSE} [1]. ${FEE} [2].`;

  function clipboard() {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    return writeText;
  }

  function ratings() {
    const sent: unknown[] = [];
    let status = 200;
    server.use(http.put('*/api/chat/messages/:id/rating', async ({ request, params }) => {
      const body = (await request.json()) as { rating: number | null };
      sent.push({ id: Number(params.id), ...body });
      return status === 200 ? HttpResponse.json({ id: Number(params.id), rating: body.rating })
        : HttpResponse.json({ detail: 'Only a finished answer can be rated' }, { status });
    }));
    return { sent, refuse: (code: number) => { status = code; } };
  }

  function streams() {
    const sent: { regenerate?: boolean; session_id?: string; messages: { role: string; content: string }[] }[] = [];
    server.use(http.post('*/api/chat/stream', async ({ request }) => {
      sent.push(await request.json() as (typeof sent)[number]);
      return sse({ type: 'message_ids', user_message_id: 1, assistant_message_id: 9 },
                 { type: 'response.output_text.delta', delta: 'A fresh answer.' },
                 { type: 'response.completed' }, { type: 'done', session_id: 's1' });
    }));
    return sent;
  }

  it('copies the answer without its sources', async () => {
    /** Copy puts the answer's text on the clipboard, citation numbers kept, source list left out. */
    const writeText = clipboard();
    history(answer(2, [LINKED]));
    chat('s1');

    fireEvent.click(await screen.findByRole('button', { name: 'Copy to clipboard' }));

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(BODY));
  });

  it('copies the answer with its sources, linked to their pages', async () => {
    /** "Copy with sources" adds the numbered sources, each linked to its page when it has one. */
    const writeText = clipboard();
    history(answer(2, [LINKED]));
    chat('s1');

    fireEvent.click(await screen.findByRole('button', { name: 'Copy with sources' }));

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(
      `${BODY}\n\n**Sources**\n- [1] [PBL, 9 kap. 4 §](${PBL_URL})\n- [2] Ydre – Bygglovstaxa`));
  });

  it('shows the saved rating of an answer', async () => {
    /** A rating made earlier, on this device or another, comes back with the chat. */
    history(answer(2, [CITATIONS], { rating: -1 }));
    chat('s1');

    expect(await screen.findByRole('button', { name: 'Bad answer' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: 'Good answer' })).toHaveAttribute('aria-pressed', 'false');
  });

  it('rates an answer, changes the rating and clears it', async () => {
    /** Thumbs up, then down, then down again to clear: each is saved on the answer. */
    const { sent } = ratings();
    history(answer(2, [CITATIONS]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: 'Good answer' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Good answer' })).toHaveAttribute('aria-pressed', 'true'));
    await userEvent.click(screen.getByRole('button', { name: 'Bad answer' }));
    await userEvent.click(screen.getByRole('button', { name: 'Bad answer' }));

    await waitFor(() => expect(sent).toEqual([{ id: 2, rating: 1 }, { id: 2, rating: -1 }, { id: 2, rating: null }]));
    expect(screen.getByRole('button', { name: 'Bad answer' })).toHaveAttribute('aria-pressed', 'false');
  });

  it('takes the rating back when the server refuses it', async () => {
    /** A refused rating does not stay on screen as if it were saved. */
    ratings().refuse(409);
    history(answer(2, [CITATIONS]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: 'Good answer' }));

    await waitFor(() => expect(screen.getByRole('button', { name: 'Good answer' })).toHaveAttribute('aria-pressed', 'false'));
  });

  it('does not offer to rate a failed answer', async () => {
    history(answer(2, [], { status: 'error', content: 'Error: the model failed' }));
    chat('s1');

    await screen.findByText('Error: the model failed');
    expect(screen.queryByRole('button', { name: 'Good answer' })).not.toBeInTheDocument();
  });

  it('regenerates the last answer in its place', async () => {
    /** The last question is asked again, not saved twice, and the new answer replaces the old one. */
    const sent = streams();
    history(answer(2, [CITATIONS]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: 'Regenerate' }));

    expect(await screen.findByText('A fresh answer.')).toBeInTheDocument();
    expect(screen.queryByText(new RegExp(FEE))).not.toBeInTheDocument();
    expect(sent).toHaveLength(1);
    expect(sent[0].regenerate).toBe(true);
    expect(sent[0].session_id).toBe('s1');
    expect(sent[0].messages.map((m) => m.content)).toEqual(['Do I need bygglov in Ydre?']);
    expect(screen.getAllByText('Do I need bygglov in Ydre?')).toHaveLength(1);
  });

  it('offers to regenerate the last answer only', async () => {
    history(answer(2, [CITATIONS]),
            { id: 3, role: 'user', content: 'And the fee?', session_id: 's1', created_at: '2026-11-12T10:01:00Z' },
            answer(4, [CITATIONS], { content: 'It is 12 000 kr.' }));
    chat('s1');

    await screen.findByText('It is 12 000 kr.');
    expect(screen.getAllByRole('button', { name: 'Regenerate' })).toHaveLength(1);
  });

  it('shows Retry on a failed answer, which asks again in its place', async () => {
    /** An answer that failed is retried with the same question. */
    const sent = streams();
    history(answer(2, [], { status: 'error', content: 'Error: the model failed' }));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: 'Retry' }));

    expect(await screen.findByText('A fresh answer.')).toBeInTheDocument();
    expect(sent[0].regenerate).toBe(true);
  });

  it('retries a refused question as a new one', async () => {
    /** Nothing was saved for a refused question: Retry sends it again as a question, once. */
    server.use(http.post('*/api/chat/stream', () =>
      HttpResponse.json({ detail: 'No OpenRouter API key: add yours in Settings to chat.' }, { status: 400 }), { once: true }));
    chat();
    await ask();
    await screen.findByText(/No OpenRouter API key/);
    const sent = streams();

    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));

    expect(await screen.findByText('A fresh answer.')).toBeInTheDocument();
    expect(sent[0].regenerate).toBeUndefined();
    expect(sent[0].messages.map((m) => m.content)).toEqual(['Do I need bygglov in Ydre?']);
  });

  it('stops the answer being written and keeps what it wrote', async () => {
    /** Stop asks the server to stop the answer by its id; the partial text stays, marked as stopped. */
    const stops: string[] = [];
    server.use(http.post('*/api/chat/messages/:id/stop', ({ params }) => {
      stops.push(String(params.id));
      return HttpResponse.json({ id: Number(params.id), status: 'stopping' });
    }));
    const push = liveStream();
    chat();
    await ask();
    push({ type: 'session_id', session_id: 's9' });
    push({ type: 'message_ids', user_message_id: 6, assistant_message_id: 7 });
    push({ type: 'response.output_text.delta', delta: 'The first part.' });
    await screen.findByText(written(/The first part/));

    await userEvent.click(screen.getByRole('button', { name: 'Stop' }));
    await waitFor(() => expect(stops).toEqual(['7']));
    push({ type: 'stopped', session_id: 's9' });
    push(null);

    expect(await screen.findByText('Stopped')).toBeInTheDocument();
    expect(screen.getByText(/The first part/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Send' })).toBeInTheDocument();
  });

  it('stops an answer the server is still generating after the chat was reopened', async () => {
    const stops: string[] = [];
    server.use(http.post('*/api/chat/messages/:id/stop', ({ params }) => {
      stops.push(String(params.id));
      return HttpResponse.json({ id: Number(params.id), status: 'stopping' });
    }));
    history(answer(2, [], { status: 'streaming', content: '' }));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: 'Stop' }));

    await waitFor(() => expect(stops).toEqual(['2']));
    expect(screen.getByRole('button', { name: 'Stop' })).toBeDisabled();
  });

  it('exports the chat as a Markdown file with each answer\'s sources', async () => {
    /** The whole conversation is downloaded as Markdown: questions, answers, numbered sources. No link is made. */
    let file: Blob | null = null;
    vi.stubGlobal('URL', Object.assign(URL, {
      createObjectURL: (blob: Blob) => { file = blob; return 'blob:chat'; },
      revokeObjectURL: () => {},
    }));
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    history(answer(2, [LINKED]));
    chat('s1');

    await userEvent.click(await screen.findByRole('button', { name: 'Export the chat as Markdown' }));

    expect(clicked).toHaveBeenCalled();
    const text = await file!.text();
    expect(text).toBe('# Pyrmit chat\n\n## You\n\nDo I need bygglov in Ydre?\n\n## Pyrmit\n\n'
      + `${BODY}\n\n**Sources**\n- [1] [PBL, 9 kap. 4 §](${PBL_URL})\n- [2] Ydre – Bygglovstaxa\n`);
    clicked.mockRestore();
    vi.unstubAllGlobals();
  });
});
