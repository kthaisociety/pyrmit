'use client';

import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Layers, MapPin, X } from 'lucide-react';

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
  action?: ReactNode; // shown at the top of the place sheet, above the card (the chat's Confirm, #151)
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

// The share of the panel the sheet covers: expanded from 38 % of the height, collapsed a strip; without a pin only
// the hint at the bottom; a wider strip with an action
function sheetCover(hasCard: boolean, expanded: boolean, hasAction: boolean): number {
  if (hasCard && expanded) return 0.6;
  const strip = hasCard ? 0.16 : 0.1;
  return hasAction ? strip + 0.1 : strip;
}

// Where the sheet's top sits: from 38 % of the height expanded, else a strip; with an action and no card, as tall as
// the action needs
function sheetTop(hasCard: boolean, expanded: boolean, hasAction: boolean): string {
  if (hasCard && expanded) return 'top-[38%]';
  if (hasCard) return hasAction ? 'top-[calc(100%-12rem)]' : 'top-[calc(100%-7.5rem)]';
  return '';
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
        className="rounded-lg px-2 py-1 text-[13px] text-zinc-600 hover:bg-black/5 dark:text-zinc-300"
      >
        {t('place.cancel')}
      </button>
      <button
        type="button"
        onClick={onConfirm}
        className="rounded-lg bg-brand px-3 py-1 text-[13px] font-semibold text-white shadow-sm hover:bg-brand-dark"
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

// What the sheet shows while the first place is looked up: the shape of a card, in grey
function CardSkeleton() {
  return (
    <div aria-hidden className="space-y-2.5 pt-1">
      <div className="ui-skeleton h-[18px] w-[55%]" />
      <div className="ui-skeleton h-[13px] w-[80%]" />
      <div className="ui-skeleton h-11 w-full !rounded-xl" />
      <div className="ui-skeleton h-11 w-full !rounded-xl" />
    </div>
  );
}

/**
 * The map panel beside the conversation (labelled "Map"): a click on the map moves the pin, and the place card of
 * the pin is fetched and shown in a sheet over the map, with the property, plans and zones outlined on it.
 */
export default function PlacePanel({ pin, onPinChange, onClose, onProfile, action }: PlacePanelProps) {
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
      className={`place-map relative h-full w-[440px] shrink-0 overflow-hidden border-l border-zinc-200 bg-zinc-100 ${SYSTEM_FONT} animate-[slide-in-right_240ms_var(--out)] dark:border-zinc-800 dark:bg-zinc-900`}
    >
      <div className="absolute inset-0">
        <PlaceMap pin={pin} outlines={outlines} bounds={FIRST_VIEW}
                  bottomInset={sheetCover(hasCard, expanded, Boolean(action))}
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
        className={`absolute right-3 top-[132px] z-10 grid size-8 place-items-center rounded-full ${
          reviewOn ? 'bg-brand text-white shadow-sm' : `text-zinc-600 dark:text-zinc-300 ${GLASS}`
        }`}
      >
        <Layers size={15} aria-hidden />
      </button>

      <button
        type="button"
        onClick={onClose}
        aria-label={t('place.closeMap')}
        className={`ui-close absolute right-3 top-3 z-10 grid size-9 place-items-center rounded-xl text-zinc-600 transition-[background-color,transform] duration-150 hover:bg-white dark:text-zinc-300 dark:hover:bg-zinc-800 ${GLASS}`}
      >
        <X size={16} strokeWidth={2.5} />
      </button>

      {!hasCard && !action && (
        <p className={`ui-fade absolute inset-x-3 bottom-3 z-10 flex items-center gap-3 rounded-[18px] p-3 text-sm text-zinc-800 dark:text-zinc-100 ${GLASS}`}>
          <span className="grid size-9 shrink-0 place-items-center rounded-[11px] bg-brand-tint text-brand-ink">
            <MapPin size={17} aria-hidden />
          </span>
          {t('place.clickToPin')}
        </p>
      )}

      {(hasCard || action) && (
        <div
          className={`ui-sheet-up absolute inset-x-3 bottom-3 z-10 flex flex-col overflow-hidden rounded-[22px] transition-[top] duration-300 ease-[var(--out)] ${GLASS} ${
            sheetTop(hasCard, expanded, Boolean(action))
          }`}
        >
          {/* Without a card there is nothing to fold: the sheet holds the action alone */}
          <button
            type="button"
            onClick={() => setExpanded((open) => !open)}
            disabled={!hasCard}
            aria-label={expanded ? t('place.collapseCard') : t('place.expandCard')}
            aria-expanded={expanded}
            className="flex shrink-0 justify-center pb-2 pt-2 disabled:cursor-default"
          >
            <span className="h-1 w-9 rounded-full bg-zinc-900/15 dark:bg-zinc-500/60" />
          </button>
          {action && <div className="shrink-0 px-4 pb-3">{action}</div>}
          <div className={`flex-1 overflow-y-auto overscroll-contain px-4 ${hasCard ? 'pb-4' : ''}`}>
            {hasCard && !settled && (
              <p role="status" className={shown?.profile ? 'mb-3 text-xs text-zinc-500 dark:text-zinc-400' : 'sr-only'}>
                {t('place.lookingUp')}
              </p>
            )}
            {hasCard && !settled && !shown?.profile && <CardSkeleton />}
            {shown?.error && settled && (
              <p role="alert" className="text-[13px] text-red-600 dark:text-red-400">{fill(t('place.lookupError'), { error: shown.error })}</p>
            )}
            {shown?.profile && (
              <div className={settled ? 'ui-fade' : 'opacity-50 transition-opacity'}>
                <PlaceCard profile={shown.profile} />
              </div>
            )}
          </div>
        </div>
      )}
    </aside>
  );
}
