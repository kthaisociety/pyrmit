# ADR-0022: The search test's thread sets the caller's key itself

**Decision:** `_run_search_test` MUST enter `llm.openrouter_key` with the caller's key inside the run's own thread.

**Reason:** Unknown. Found as a comment in `backend/src/routers/pipeline.py`, quoted:

> # this thread starts with an empty context

**Consequence:** A key set only by the request that starts the run does not reach the thread, and the shared key pays for the run.

**Scope:** `backend/src/routers/pipeline.py`, `_run_search_test`

**Status:** found

**Date:** 2026-11-30
