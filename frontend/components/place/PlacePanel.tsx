'use client';

import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Layers, Loader2, X } from 'lucide-react';

import PlaceCard from '@/components/place/PlaceCard';
import { GLASS } from '@/components/place/glass';
import PlaceMap, { type MapView, type PlaceOutline, type ReviewLayers } from '@/components/place/PlaceMap';
import PlaceSearch from '@/components/place/PlaceSearch';
import {
  COVERAGE_COLOURS, MATCH_COLOURS, fetchPlaceProfile, fetchPlansInView, fetchReviewCoverage,
  type BBox, type Pin, type PlaceProfile, type PlaceSearchResult, type ReviewCoverage, type ReviewPlans,
} from '@/lib/place';
import { fill, useLanguage } from '@/lib/i18n';

export interface PlacePanelProps {
  pin: Pin | null;
  onPinChange: (pin: Pin) => void;
  onClose: () => void;
  onProfile?: (profile: PlaceProfile) => void; // the profile of the pin, once it is looked up
  footer?: ReactNode; // shown at the foot of the place sheet, under the card (the chat's confirm bar, #151)
}

type Lookup = { pin: Pin; profile: PlaceProfile | null; error: string | null };

// The zoom from which the review mode fetches the plans in view (about a kommun's size, see ADR-0008); below it the
// map shows the kommuner coloured by coverage only
export const REVIEW_PLANS_ZOOM = 10;

// The map's first view without a pin: central Uppsala, the pilot kommun
export const FIRST_VIEW: BBox = [17.58, 59.83, 17.7, 59.89];

// The system font (SF Pro on Apple devices), as in Apple Maps
const SYSTEM_FONT = '[font-family:-apple-system,BlinkMacSystemFont,system-ui,sans-serif]';

function outlinesOf(profile: PlaceProfile | null): PlaceOutline[] {
  if (!profile) return [];
  return [
    ...(profile.property ? [{ id: 'property', kind: 'property' as const, geometry: profile.property.geometry }] : []),
    ...profile.plans.map((plan, i) => ({ id: `plan-${i}`, kind: 'plan' as const, geometry: plan.geometry })),
    ...profile.zones.map((zone, i) => ({ id: `zone-${i}`, kind: 'zone' as const, geometry: zone.geometry })),
  ];
}

// The share of the panel the card covers: expanded from 38 % of the height, collapsed or empty a strip (a wider one
// with a footer)
function sheetCover(hasCard: boolean, expanded: boolean, hasFooter: boolean): number {
  if (hasCard && expanded) return 0.6;
  const strip = hasCard ? 0.16 : 0.1;
  return hasFooter ? strip + 0.08 : strip;
}

// Where the sheet's top sits: from 38 % of the height expanded, else a strip; with a footer and no card, as tall as
// the footer needs
function sheetTop(hasCard: boolean, expanded: boolean, hasFooter: boolean): string {
  if (hasCard && expanded) return 'top-[38%]';
  if (hasCard) return hasFooter ? 'top-[calc(100%-11.5rem)]' : 'top-[calc(100%-7.5rem)]';
  return hasFooter ? '' : 'top-[calc(100%-4.25rem)]';
}

// A search match on the map, waiting for "Pin here" before the pin moves
function ProposalCard({ proposal, onCancel, onConfirm }: {
  proposal: PlaceSearchResult; onCancel: () => void; onConfirm: () => void;
}) {
  const { t } = useLanguage();
  return (
    <div className={`flex items-center gap-2 rounded-xl px-3 py-2 ${GLASS}`}>
      <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-zinc-900 dark:text-zinc-50">
        {proposal.label}
      </span>
      <button
        type="button"
        onClick={onCancel}
        className="rounded-lg px-2 py-1 text-[13px] text-zinc-600 transition-transform duration-100 hover:bg-black/5 active:scale-95 dark:text-zinc-300"
      >
        {t('place.cancel')}
      </button>
      <button
        type="button"
        onClick={onConfirm}
        className="rounded-lg bg-blue-500 px-3 py-1 text-[13px] font-semibold text-white shadow-sm transition-transform duration-100 hover:bg-blue-600 active:scale-95"
      >
        {t('place.pinHere')}
      </button>
    </div>
  );
}

function LegendRow({ colour, label }: { colour: string; label: string }) {
  return (
    <li className="flex items-center gap-1.5">
      <span className="size-2.5 shrink-0 rounded-sm" style={{ backgroundColor: colour }} aria-hidden />
      {label}
    </li>
  );
}

// What the review mode's colours mean, how far the coverage goes and what could not be shown
function ReviewCard({ coverage, plans, zoomedIn, error }: {
  coverage: ReviewCoverage | null; plans: ReviewPlans | null; zoomedIn: boolean; error: string | null;
}) {
  const { t } = useLanguage();
  const covered = coverage?.features.filter((kommun) => kommun.properties.covered).length ?? 0;
  return (
    <div className={`space-y-1 rounded-xl px-3 py-2 text-[12px] text-zinc-700 dark:text-zinc-200 ${GLASS}`}>
      {coverage && (
        <p className="font-semibold text-zinc-900 dark:text-zinc-50">
          {fill(t('place.kommunerWithPolygons'), { covered: String(covered), total: String(coverage.features.length) })}
        </p>
      )}
      {error && <p role="alert" className="text-red-600 dark:text-red-400">{error}</p>}
      {zoomedIn ? (
        <ul aria-label={t('place.matchLevels')} className="flex flex-wrap gap-x-3">
          <LegendRow colour={MATCH_COLOURS.link} label={t('place.matchLink')} />
          <LegendRow colour={MATCH_COLOURS.akt} label={t('place.matchAkt')} />
          <LegendRow colour={MATCH_COLOURS.name} label={t('place.matchName')} />
          <LegendRow colour={MATCH_COLOURS.none} label={t('place.matchNone')} />
        </ul>
      ) : (
        <ul aria-label={t('place.coverage')} className="flex flex-wrap gap-x-3">
          <LegendRow colour={COVERAGE_COLOURS.covered} label={t('place.hasPolygons')} />
          <LegendRow colour={COVERAGE_COLOURS.not_covered} label={t('place.coverageNone')} />
        </ul>
      )}
      {!zoomedIn && <p className="text-zinc-500 dark:text-zinc-400">{t('place.zoomInOnKommun')}</p>}
      {zoomedIn && plans?.truncated && (
        <p className="text-amber-700 dark:text-amber-400">{t('place.plansTruncated')}</p>
      )}
    </div>
  );
}

/**
 * The map panel beside the conversation (labelled "Map"): a click on the map moves the pin, and the place card of
 * the pin is fetched and shown in a sheet over the map, with the property, plans and zones outlined on it.
 */
export default function PlacePanel({ pin, onPinChange, onClose, onProfile, footer }: PlacePanelProps) {
  const { language, t } = useLanguage();
  const [lookup, setLookup] = useState<Lookup | null>(null);
  const onProfileRef = useRef(onProfile);
  const [expanded, setExpanded] = useState(true);
  // A search match waiting for the user's confirmation: the current pin and card stay until then
  const [proposal, setProposal] = useState<PlaceSearchResult | null>(null);
  // The review mode, off until asked for (ADR-0008): the coverage once on, the plans of the view once zoomed in
  const [reviewOn, setReviewOn] = useState(false);
  const [view, setView] = useState<MapView | null>(null);
  const [coverage, setCoverage] = useState<ReviewCoverage | null>(null);
  const [plans, setPlans] = useState<ReviewPlans | null>(null);
  // The backend's error messages; the panel words them in the page language when it shows them
  const [coverageError, setCoverageError] = useState<string | null>(null);
  const [plansError, setPlansError] = useState<string | null>(null);

  useEffect(() => {
    onProfileRef.current = onProfile;
  }, [onProfile]);

  // A late answer for a pin the user has already moved is dropped
  useEffect(() => {
    if (!pin) return;
    let current = true;
    fetchPlaceProfile(pin, language)
      .then((profile) => {
        if (!current) return;
        setLookup({ pin, profile, error: null });
        onProfileRef.current?.(profile);
      })
      .catch((err: Error) => current && setLookup({ pin, profile: null, error: err.message }));
    return () => {
      current = false;
    };
  }, [pin, language]);

  useEffect(() => {
    if (!reviewOn) return;
    let current = true;
    fetchReviewCoverage()
      .then((found) => {
        if (!current) return;
        setCoverage(found);
        setCoverageError(null);
      })
      .catch((err: Error) => current && setCoverageError(err.message));
    return () => {
      current = false;
    };
  }, [reviewOn]);

  const plansBox = reviewOn && view && view.zoom >= REVIEW_PLANS_ZOOM ? view.bbox : null;
  // A late answer for a view the user has already left is dropped
  useEffect(() => {
    if (!plansBox) return;
    let current = true;
    fetchPlansInView(plansBox)
      .then((found) => {
        if (!current) return;
        setPlans(found);
        setPlansError(null);
      })
      .catch((err: Error) => current && setPlansError(err.message));
    return () => {
      current = false;
    };
  }, [plansBox]);

  const review = useMemo<ReviewLayers | null>(
    () => (reviewOn ? { coverage, plans: plansBox ? plans : null } : null), [reviewOn, coverage, plans, plansBox]);

  const settled = lookup !== null && pin !== null && lookup.pin === pin;
  const shown = pin ? lookup : null; // keep the previous card, dimmed, while the next one loads
  const outlines = useMemo(() => outlinesOf(shown?.profile ?? null), [shown]);
  const hasCard = Boolean(pin);
  let reviewError: string | null = null;
  if (coverageError !== null) reviewError = fill(t('place.coverageError'), { error: coverageError });
  else if (plansBox && plansError !== null) reviewError = fill(t('place.plansError'), { error: plansError });

  return (
    <aside
      aria-label={t('place.map')}
      className={`place-map relative h-full w-[440px] shrink-0 overflow-hidden border-l border-zinc-200 bg-zinc-100 ${SYSTEM_FONT} motion-safe:animate-[slide-in-right_280ms_cubic-bezier(0.32,0.72,0,1)] dark:border-zinc-800 dark:bg-zinc-900`}
    >
      <div className="absolute inset-0">
        <PlaceMap pin={pin} outlines={outlines} bounds={FIRST_VIEW}
                  bottomInset={sheetCover(hasCard, expanded, Boolean(footer))}
                  proposal={proposal} review={review} onMapClick={onPinChange} onViewChange={setView} />
      </div>

      <div className="absolute left-3 right-14 top-3 z-20 space-y-1.5">
        <PlaceSearch onPropose={setProposal} />
        {proposal && (
          <ProposalCard
            proposal={proposal}
            onCancel={() => setProposal(null)}
            onConfirm={() => {
              onPinChange({ lat: proposal.lat, lon: proposal.lon });
              setProposal(null);
            }}
          />
        )}
      </div>

      {reviewOn && (
        <div className={`absolute left-3 right-14 z-10 ${proposal ? 'top-[112px]' : 'top-[84px]'}`}>
          <ReviewCard coverage={coverage} plans={plans} zoomedIn={plansBox !== null}
                      error={reviewError} />
        </div>
      )}

      <button
        type="button"
        onClick={() => setReviewOn((on) => !on)}
        aria-label={t('place.reviewCoverage')}
        aria-pressed={reviewOn}
        title={t('place.reviewCoverage')}
        className={`absolute right-3 top-[132px] z-10 grid size-8 place-items-center rounded-full transition-transform duration-100 active:scale-90 ${
          reviewOn ? 'bg-blue-500 text-white shadow-sm' : `text-zinc-600 dark:text-zinc-300 ${GLASS}`
        }`}
      >
        <Layers size={15} aria-hidden />
      </button>

      <button
        type="button"
        onClick={onClose}
        aria-label={t('place.closeMap')}
        className={`absolute right-3 top-3 z-10 grid size-8 place-items-center rounded-full text-zinc-600 transition-transform duration-100 active:scale-90 dark:text-zinc-300 ${GLASS}`}
      >
        <X size={16} strokeWidth={2.5} />
      </button>

      <div
        className={`absolute inset-x-2 bottom-2 z-10 flex flex-col overflow-hidden rounded-[22px] transition-[top] duration-300 ease-[cubic-bezier(0.32,0.72,0,1)] motion-reduce:transition-none ${GLASS} ${
          sheetTop(hasCard, expanded, Boolean(footer))
        }`}
      >
        <button
          type="button"
          onClick={() => setExpanded((open) => !open)}
          disabled={!hasCard}
          aria-label={expanded ? t('place.collapseCard') : t('place.expandCard')}
          aria-expanded={expanded}
          className="flex shrink-0 justify-center pb-1 pt-2 disabled:cursor-default"
        >
          <span className="h-[5px] w-9 rounded-full bg-zinc-400/60 dark:bg-zinc-500/60" />
        </button>
        <div className="flex-1 overflow-y-auto overscroll-contain px-4 pb-4">
          {!pin && !footer && (
            <p className="py-1 text-[13px] text-zinc-500 dark:text-zinc-400">{t('place.clickToPin')}</p>
          )}
          {pin && !settled && (
            <p role="status" className="mb-3 flex items-center gap-2 text-xs text-zinc-500 dark:text-zinc-400">
              <Loader2 size={12} className="animate-spin" aria-hidden /> {t('place.lookingUp')}
            </p>
          )}
          {shown?.error && settled && (
            <p role="alert" className="text-[13px] text-red-600 dark:text-red-400">{fill(t('place.lookupError'), { error: shown.error })}</p>
          )}
          {shown?.profile && (
            <div className={settled ? '' : 'opacity-50 transition-opacity'}>
              <PlaceCard profile={shown.profile} />
            </div>
          )}
        </div>
        {footer && (
          <div className="shrink-0 border-t border-black/5 px-3 pb-3 pt-2.5 dark:border-white/10">{footer}</div>
        )}
      </div>
    </aside>
  );
}
