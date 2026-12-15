# ADR-0020: A failed test search blames the corpus only when the embedding cannot explain it

**Decision:** `search_question` MUST report a failed search as an unavailable corpus only when the question's embedding cannot explain the failure.

**Reason:** Unknown. Found as two comments in `backend/src/localrag/search_modes.py`, quoted:

> # Keyword first: it needs no embedding, so its failure can only be the corpus

> # the question embeds after all: once more before blaming the corpus

**Consequence:** Keyword search runs before the modes that embed the question. A semantic or hybrid search that fails while the question does embed is tried once more before `CorpusUnavailable` is raised. Reordering the modes or dropping the second try can stop a run, or let it go on, for the wrong reason.

**Scope:** `backend/src/localrag/search_modes.py`, `search_question` and `_search_unless_unembeddable`

**Status:** found

**Date:** 2026-11-30
