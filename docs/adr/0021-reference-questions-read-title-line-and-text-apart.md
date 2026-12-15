# ADR-0021: Reference questions read a chunk's title line and text apart

**Decision:** `reference_questions` MUST search a chunk's header and its text for references separately, never as one joined string.

**Reason:** Unknown. Found as a comment in `backend/src/localrag/search_modes.py`, quoted:

> # apart: no name runs from the header into the text

**Consequence:** Joined, the last word of the header could be read as the property name of a label that opens the text.

**Scope:** `backend/src/localrag/search_modes.py`, `reference_questions`

**Status:** found

**Date:** 2026-11-30
