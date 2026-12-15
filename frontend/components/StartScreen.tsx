'use client';

import { type MouseEvent, type Ref } from 'react';
import Image from 'next/image';
import { useLanguage } from '@/lib/i18n';

const EXAMPLE_PROMPTS = [
  'chat.example.apartments',
  'chat.example.height',
  'chat.example.detaljplan',
  'chat.example.setback',
] as const;

// The pointer's place on a suggestion card, for the light that follows it
function lightCard(event: MouseEvent<HTMLButtonElement>) {
  const box = event.currentTarget.getBoundingClientRect();
  event.currentTarget.style.setProperty('--mx', `${event.clientX - box.left}px`);
  event.currentTarget.style.setProperty('--my', `${event.clientY - box.top}px`);
}

// The start screen of a new chat: the frog, a headline and four questions to start from, each asked when clicked.
// slotRef: the room kept under the cards for the chat's message box, which the chat sizes and lifts its box into.
export default function StartScreen({ onAsk, slotRef }: {
  onAsk: (question: string) => void;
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
        {EXAMPLE_PROMPTS.map((prompt, index) => (
          <button
            key={prompt}
            type="button"
            onClick={() => onAsk(t(prompt))}
            onMouseMove={lightCard}
            className="ui-suggestion flex min-h-[72px] items-center rounded-2xl px-4 py-3.5 text-left text-sm leading-[1.45]"
          >
            <span className="relative">{t(prompt)}</span>
          </button>
        ))}
      </div>
      <div ref={slotRef} className="w-full shrink-0" />
    </div>
  );
}
