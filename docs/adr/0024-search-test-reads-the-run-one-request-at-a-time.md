# ADR-0024: The search test polls the run one request at a time

**Decision:** `SearchTest` MUST start the next read of a running search test only after the one before it has answered.

**Reason:** Unknown. Found as a comment in `frontend/components/SearchTest.tsx`, quoted:

> // The next read waits for the one before. Leaving the page stops the reading, never the run

**Consequence:** The reads are chained timeouts, not a fixed interval. Leaving the page clears the timeout and sends nothing that would stop the run.

**Scope:** `frontend/components/SearchTest.tsx`, `useSearchTestRun`

**Status:** found

**Date:** 2026-11-30
