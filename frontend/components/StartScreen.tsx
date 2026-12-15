'use client';

import { type MouseEvent, type Ref } from 'react';
import Image from 'next/image';
import { MapPin } from 'lucide-react';
import { useLanguage } from '@/lib/i18n';
import type { MessageKey } from '@/lib/messages';
import type { PinnedPlace } from '@/lib/place';

// A suggested question; with a place, it is asked about that point and the chat pins it on the map
interface Suggestion {
  question: MessageKey;
  place?: PinnedPlace;
}

// Ulleråker in southern Uppsala: the former hospital grounds the kommun is turning into a district, with plans in
// progress (Tallstråket, Norra Ulleråker) on the Uppsala esker's water protection area, so the answer has much to weigh
const ULLERAKER: PinnedPlace = { lat: 59.8333, lon: 17.6490, label: 'Ulleråker, Uppsala' };

// Neighbourhood-scale projects in Uppsala, the kommun the corpus covers best (99 % of its plans in force with their
// documents): the questions testers and planners ask, a whole district rather than one house
const SUGGESTIONS: Suggestion[] = [
  { question: 'chat.example.ecoDistrict', place: ULLERAKER },
  { question: 'chat.example.newDistrict' },
  { question: 'chat.example.landAllocation' },
  { question: 'chat.example.transformIndustrial' },
];

// The pointer's place on a suggestion card, for the light that follows it
function lightCard(event: MouseEvent<HTMLButtonElement>) {
  const box = event.currentTarget.getBoundingClientRect();
  event.currentTarget.style.setProperty('--mx', `${event.clientX - box.left}px`);
  event.currentTarget.style.setProperty('--my', `${event.clientY - box.top}px`);
}

// The start screen of a new chat: the frog, a headline and four questions to start from, each asked when clicked,
// one of them with its place (onAsk's second argument), which the card names.
// slotRef: the room kept under the cards for the chat's message box, which the chat sizes and lifts its box into.
export default function StartScreen({ onAsk, slotRef }: {
  onAsk: (question: string, place?: PinnedPlace) => void;
  slotRef: Ref<HTMLDivElement>;
}) {
  const { t } = useLanguage();
  return (
    <div className="ui-hero pointer-events-none absolute inset-0 flex flex-col items-center justify-center px-6 pb-8 text-center">
      <div className="ui-frog pointer-events-auto relative mb-5 size-[76px]">
        <Image src="/pyrmit-frog.png" alt={t('chat.logoAlt')} width={76} height={76} priority />
      </div>
      <h1 className="relative mb-2.5 font-display text-[38px] font-bold leading-[1.15] tracking-[-0.02em]">
        {t('chat.heroTitle')}
      </h1>
      <p className="relative mb-7 text-[15.5px] text-zinc-600 dark:text-zinc-300">
        {t('chat.intro')}
      </p>
      {/* In a low window the cards give way: the headline and the message box are what must fit */}
      <div className="pointer-events-auto relative grid w-full max-w-3xl grid-cols-1 gap-2.5 sm:grid-cols-2 [@media(max-height:620px)]:hidden">
        {SUGGESTIONS.map(({ question, place }) => (
          <button
            key={question}
            type="button"
            onClick={() => (place ? onAsk(t(question), place) : onAsk(t(question)))}
            onMouseMove={lightCard}
            className="ui-suggestion flex min-h-[72px] flex-col items-start justify-center gap-1 rounded-2xl px-4 py-3.5 text-left text-sm leading-[1.45]"
          >
            {place && (
              <span className="relative flex items-center gap-1 text-xs font-medium text-brand-ink">
                <MapPin size={13} aria-hidden />
                {place.label}
              </span>
            )}
            <span className="relative">{t(question)}</span>
          </button>
        ))}
      </div>
      <div ref={slotRef} className="w-full shrink-0" />
    </div>
  );
}
