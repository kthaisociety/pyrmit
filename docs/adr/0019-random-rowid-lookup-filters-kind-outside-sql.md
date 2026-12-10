# ADR-0019: The random rowid lookup filters the chunk kind outside SQL

**Decision:** `_municipal_rowids` MUST NOT filter its lookup of random rowids by chunk kind in SQL.

**Reason:** Unknown. Found as a comment in `backend/src/localrag/search_modes.py`, quoted:

> # The kind is filtered here, not in SQL, so that the lookup goes by rowid and not through the kind index

**Consequence:** The kind is checked in Python on the rows the lookup returns. With the filter in the query, the database would go through the kind index instead of by rowid.

**Scope:** `backend/src/localrag/search_modes.py`, `_municipal_rowids`

**Status:** found

**Date:** 2026-11-30
