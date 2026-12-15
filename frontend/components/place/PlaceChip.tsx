'use client';

import { MapPin, X } from 'lucide-react';

import { pointLabel, type PinnedPlace } from '@/lib/place';
import { useLanguage } from '@/lib/i18n';

export interface PlaceChipProps {
  place: PinnedPlace;
  onOpen: () => void; // opens the map panel
  onClear: () => void; // removes the pin from the chat
}

/** The pinned place above the message input: its label (or the point), a tap opens the map, × clears the pin. */
export default function PlaceChip({ place, onOpen, onClear }: PlaceChipProps) {
  const { t } = useLanguage();
  const label = place.label ?? pointLabel(place);
  return (
    <div className="ui-chip inline-flex h-8 max-w-full items-center rounded-full bg-brand-tint pl-1 pr-1.5 text-[13px] font-medium text-brand-ink transition-[background-color,box-shadow] duration-200 hover:bg-[#dbe6f5] hover:shadow-[0_0_0_3px_rgb(44_90_160/0.08)] dark:hover:bg-[#223758]">
      <button
        type="button"
        onClick={onOpen}
        className="flex min-w-0 items-center gap-[7px] rounded-full py-1 pl-2 pr-1.5"
      >
        <MapPin size={14} strokeWidth={2.25} className="shrink-0" aria-hidden />
        <span className="truncate">{label}</span>
      </button>
      <button
        type="button"
        onClick={onClear}
        aria-label={t('place.clearPin')}
        className="grid size-5 shrink-0 place-items-center rounded-full transition-colors duration-150 hover:bg-brand/15 dark:hover:bg-white/15"
      >
        <X size={12} strokeWidth={2.5} />
      </button>
    </div>
  );
}
