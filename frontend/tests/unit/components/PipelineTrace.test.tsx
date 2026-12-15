// Unit tests for components/PipelineTrace.tsx.
import { render, screen } from '@testing-library/react';
import { createElement } from 'react';
import { describe, expect, it } from 'vitest';

import PipelineTrace from '@/components/PipelineTrace';

import { kungsangen } from '../../mocks/place';

const PLACE_EVENT = {
  stage: 'place',
  data: { pin: { lat: 59.8505, lon: 17.641, label: 'Uppsala Kungsängen 7:8' }, profile: { property: null } },
};

describe('pipeline inspector', () => {
  it('shows the place an answer used in the pipeline inspector', () => {
    /** The inspector has a Place step naming the pinned property. */
    render(createElement(PipelineTrace, {
      events: [{ stage: 'place', data: { pin: PLACE_EVENT.data.pin, profile: kungsangen } }],
    }));

    expect(screen.getByText('Place')).toBeInTheDocument();
    expect(screen.getByText(/Uppsala Kungsängen 7:8/)).toBeInTheDocument();
  });

  it('shows the claim check of an answer, claim by claim', () => {
    /** The inspector has a Check claims step: how many claims the check backed, its decision model and time, and each
     *  claim with its verdict and the sentences the sources do not back. */
    render(createElement(PipelineTrace, {
      events: [{ stage: 'claim_check', data: {
        status: 'checked', model: 'typesafe/jev-1.14', ms: 3200,
        claims: [
          { text: 'Bygglov is needed.', verdict: 'supported', chunk_ids: ['a'.repeat(16)], unbacked: [] },
          { text: 'The fee is 12 000 kr.', verdict: 'unsupported', chunk_ids: ['b'.repeat(16)], unbacked: ['The fee is 12 000 kr.'] },
          { text: 'It takes ten weeks.', verdict: 'uncited', chunk_ids: [], unbacked: [] },
        ],
      } }],
    }));

    expect(screen.getByText('Check claims')).toBeInTheDocument();
    expect(screen.getByText('3 claims · 1 backed · 1 not backed · 1 without a source · 3.2 s')).toBeInTheDocument();
  });

  it('says when the claim check could not run', () => {
    render(createElement(PipelineTrace, { events: [{ stage: 'claim_check', data: { status: 'failed', claims: [] } }] }));

    expect(screen.getByText('could not run')).toBeInTheDocument();
  });
});

