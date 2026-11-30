# ADR-0018: The search test builds the API's result schemas itself

**Decision:** `localrag.search_modes` MUST return its results as the `SearchTest*` models of `backend/src/schemas.py`, and MUST NOT define a second set of result types for the router to convert.

**Reason:** Result types of its own in `localrag`, converted to API schemas in `routers/pipeline.py`, were chosen against: the same six shapes would exist twice with only copying between them. The price is that this module depends on the API's schemas, which no other module outside `routers/` does.

**Consequence:** A field of the result is added to `schemas.py`, filled in `search_modes` and mirrored in `frontend/components/SearchTest.tsx`; the router passes the result through. A change to those schemas changes what the module returns. This record covers the search test only: it does not let other `localrag` modules import `schemas`.

**Scope:** `backend/src/localrag/search_modes.py`, `build_report` and `run_search_test`

**Date:** 2026-11-30
