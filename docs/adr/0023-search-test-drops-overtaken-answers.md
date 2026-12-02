# ADR-0023: The search test drops an answer overtaken by a later request

**Decision:** `SearchTest` MUST NOT set the run from the answer of a request that a later one has overtaken.

**Reason:** Unknown. Found as two comments in `frontend/components/SearchTest.tsx`, quoted:

> // Counts the requests that set the run: an answer overtaken by a later request is dropped

> // a read still on its way may predate this run: drop its answer

**Consequence:** Every request that sets the run is counted, a start included. Without the count, a read sent before a start and answered after it would replace the new run with the old one.

**Scope:** `frontend/components/SearchTest.tsx`, `useSearchTestRun`

**Status:** found

**Date:** 2026-11-30
