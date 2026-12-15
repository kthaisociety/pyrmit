'use client';

// The page language switch: a segmented control of two equal buttons, "Svenska" and "English", each named in its
// own language, the current one pressed (aria-pressed). A pill slides under the chosen one on the app's spring (app/globals.css). Clicking one sets the
// language through useLanguage. Needs a LanguageProvider.
import type { ReactNode } from 'react';

import { type Language, useLanguage } from '@/lib/i18n';

const OPTIONS: { language: Language; label: string; short: string }[] = [
  { language: 'sv', label: 'Svenska', short: 'SV' },
  { language: 'en', label: 'English', short: 'EN' },
];

export default function LanguageSwitch(): ReactNode {
  const { language, setLanguage, t } = useLanguage();
  const index = Math.max(0, OPTIONS.findIndex((option) => option.language === language));
  return (
    <div role="group" aria-label={t('language.switch')}
         className="relative inline-grid grid-cols-2 rounded-[10px] bg-[var(--mist2)] p-0.5 text-xs font-medium">
      <span aria-hidden
            className="absolute inset-y-0.5 left-0.5 w-[calc(50%-2px)] rounded-[8px] bg-[var(--paper)] shadow-[var(--shadow)] ring-1 ring-[var(--line)] transition-transform duration-500 ease-[var(--spring)] dark:bg-[var(--line2)]"
            style={{ transform: `translateX(${index * 100}%)` }} />
      {OPTIONS.map((option) => (
        <button key={option.language} type="button" aria-label={option.label} lang={option.language}
                aria-pressed={language === option.language} onClick={() => setLanguage(option.language)}
                className={`relative z-10 w-10 py-1 text-center transition-colors duration-300 ${language === option.language
                  ? 'text-[var(--ink)]'
                  : 'text-[var(--ink3)] hover:text-[var(--ink2)]'}`}>
          {option.short}
        </button>
      ))}
    </div>
  );
}
