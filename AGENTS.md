# AGENTS.md

## Project Knowledge

Load these only when the task needs them:

- `max` plugin -- The project skills (`/max:new-ticket` and friends), use these first hand. Enabled by `.claude/settings.json`.
- `CONTEXT.md` -- domain language: what a detaljplan, chunk, verdict etc. mean and how they connect
- `docs/source-chunk-schema.md` -- the labels every source and chunk of the corpus carries (required / optional per kind, where each lives today)
- `docs/pcr/` -- project-wide conventions (stack, model calls, embeddings, answer language). Binding. Read before changing code.
- `docs/adr/` -- decisions scoped to one part of the codebase. Binding inside their scope.

---

## Project Overview

Pyrmit is a Swedish legal RAG (Retrieval-Augmented Generation) chat assistant focused on Swedish land law and urban planning regulations (*fastighetsrätt*, *Plan- och bygglagen*). Planning documents (detaljplaner as PDF) are OCR-processed (Mistral), chunked, and embedded into a PostgreSQL+pgvector database alongside chunked Swedish law texts. The chat translates the user's question to English, retrieves relevant law and document chunks, and calls an OpenAI model (directly or via Vercel AI Gateway) to answer **in the question's language** (Swedish or English, English for any other), quoting Swedish source text verbatim (PCR-0006). When a question contains both a location and a number of units, a multi-agent feasibility analysis runs instead of plain RAG.

---

## System Topology

```
User (browser)
    |
    | fetch('/api/...') with Authorization: Bearer <JWT> (token kept in localStorage)
    v
Next.js Frontend (frontend/ -- port 3000)
    |
    | next.config.js rewrite: /api/* -> API_PROXY_TARGET (default http://localhost:8000)
    v
FastAPI Backend (backend/ -- port 8000)
    |
    |--- Access-gate middleware (main.py + dev_access.py) -- global password, cookie
    |--- Access gate router (/api/access-gate/unlock)
    |--- Auth router   (/api/auth/*)      -- signup, signin, token, signout, me, password
    |--- Chat router   (/api/chat, /api/chat/stream, /api/sessions/*, /api/history)
    |--- Chunks router (/api/chunks/*)    -- ingest detaljplan PDF/markdown, ingest data folder
    |--- Agents router (/api/analyze)     -- multi-agent feasibility analysis
    |--- DB browser    (/api/db/*)        -- read-only browse/search of law_chunks & document_chunks
    |
    |--- Agents (agents/)
    |       |--- BaseRAGAgent: embed (direct OpenAI) + pgvector cosine search + LLM call
    |       |--- LawAgent -> law_chunks, DocumentAgent -> document_chunks
    |       |--- Orchestrator: runs both in parallel, rule-based feasibility verdict
    |
    |--- Chunking pipeline (chunking/ + ocr/)
    |       |--- PDF -> Mistral OCR -> Markdown
    |       |--- Markdown/TXT -> DetaljplanChunker / LawChunker
    |       |--- OpenAI text-embedding-3-large (3072-dim)
    |       |--- PushDB (psycopg2 on DATABASE_URL) -> document_chunks / law_chunks
    |
    |--- Observability (observability.py) -- optional Langfuse tracing of LLM calls & retrieval
    |
    v
PostgreSQL + pgvector (hosted on Neon; DATABASE_URL in backend/.env)
    Tables: users, accounts, sessions (login sessions, ADR-0001), chat_sessions, chat_messages,
            document_chunks (Vector 3072), law_chunks (Vector 3072)
```

Note: `docker-compose.yml` still defines a local `db` pgvector container (seeded with `backend/src/db/init.sql`), but the backend talks to whatever `DATABASE_URL` points at — normally Neon, so the local container sits unused.

---

## Package Map

| Name       | Location          | Type                 | Purpose                                                      |
| ---------- | ----------------- | -------------------- | ------------------------------------------------------------ |
| `backend`  | `backend/`        | Python (FastAPI)     | REST API, auth, chat with RAG, ingestion, DB models          |
| `frontend` | `frontend/`       | TypeScript (Next.js) | Chat UI with sidebar session list, auth page, access gate    |
| `agents`   | `backend/src/agents/` | Python               | Multi-agent RAG: LawAgent + DocumentAgent + Orchestrator     |
| `localrag` | `backend/src/localrag/` | Python             | Local retrieval: GPU embeddings, Swedish BM25, hybrid + rerank, kommun gazetteer, disk store, hosted corpus store, eval |
| `agentic`  | `backend/src/agentic/` | Python              | Tool-calling agent over the corpus (`CHAT_MODE=agent`), case benchmarks, reports |
| `place`    | `backend/src/place/` | Python               | Place lookup for the map pin: snapshots, plan source registry, plan-document links, live property and ancient remains, likely permits, address search, evaluations |
| `corpus`   | `backend/src/corpus/` | Python (CLI)         | Offline corpus: Wikidata kommuner, Riksdagen laws, kommun website crawl, OCR, text extraction, PDF filter, chunking, plan registry, checks |

---

## State Ownership

| Concern                        | Owner          | Key File(s)                                                       |
| ------------------------------ | -------------- | ----------------------------------------------------------------- |
| Access gate (global password)  | Backend        | `backend/src/dev_access.py`, `backend/src/routers/access_gate.py`, `backend/src/main.py` |
| User auth (JWT)                | Backend        | `backend/src/routers/auth.py`, `backend/src/security.py`, `backend/src/dependencies.py` |
| Auth token storage             | Frontend       | `frontend/lib/auth.ts` (localStorage, `authFetch`)                |
| Chat session & message history | Backend (DB)   | `backend/src/routers/chat.py`, `backend/src/models.py`                    |
| Query translation / parsing    | Backend        | `backend/src/routers/chat.py`, `backend/src/agents/parsers.py`            |
| Embedding provider / model     | Backend        | `backend/src/embeddings.py` (`EMBEDDING_*` env, used by query + ingest; `EMBEDDING_RUNTIME` GPU/ONNX choice) |
| Embedding generation (query)   | Backend        | `backend/src/agents/base.py` (`_embed`)                               |
| Embedding generation (ingest)  | Backend        | `backend/src/chunking/ingest_pipeline.py`                             |
| RAG retrieval                  | Backend        | `backend/src/agents/base.py` (`_retrieve*` methods)                   |
| Feasibility verdict            | Backend        | `backend/src/agents/orchestrator.py`                                  |
| Document chunking (detaljplan) | Backend        | `backend/src/chunking/chunk_detaljplan.py`                            |
| Law chunking                   | Backend        | `backend/src/chunking/chunk_laws.py`                                  |
| DB push (ingestion)            | Backend        | `backend/src/db/push_db.py`                                           |
| DB models (SQLAlchemy ORM)     | Backend        | `backend/src/models.py`                                               |
| LLM client / model selection   | Backend        | `backend/src/llm.py` (`LLM_PROVIDER`), `backend/src/observability.py`, `backend/src/agents/base.py` (`LLM_MODEL`) |
| Embedding benchmark            | Backend        | `backend/src/benchmark/`                                              |
| Chat UI / session switching    | Frontend       | `frontend/components/Chat.tsx`, `frontend/components/Sidebar.tsx` |
| Pipeline inspector / DB browser UI | Frontend   | `frontend/components/PipelineTrace.tsx`, `frontend/components/DatabaseBrowser.tsx` |
| Auth & access-gate pages       | Frontend       | `frontend/app/(protected)/auth/`, `frontend/app/dev-access/`      |

---

---

## API Routes

| Method | Path                               | Purpose                                   |
| ------ | ---------------------------------- | ----------------------------------------- |
| POST   | `/api/access-gate/unlock`          | Pass the access gate, set its cookie      |
| POST   | `/api/auth/signup`                 | Register, returns JWT                     |
| POST   | `/api/auth/signin`                 | Sign in, returns JWT                      |
| POST   | `/api/auth/token`                  | OAuth2 password form login, returns JWT   |
| POST   | `/api/auth/signout`                | Revoke the current login session          |
| GET    | `/api/auth/me`                     | Current user, with its `role` (owner / developer / user, #112) |
| PATCH  | `/api/auth/me`                     | Update the profile name                   |
| PATCH  | `/api/auth/password`               | Change the password                       |
| GET    | `/api/auth/api-key`                | The user's own OpenRouter key: `enabled` (API_KEY_ENCRYPTION_KEY set), `has_key`, `last4`; never the key (#108) |
| PUT    | `/api/auth/api-key`                | Set or replace it (`{api_key}`); 400 not an OpenRouter key, 503 feature off |
| DELETE | `/api/auth/api-key`                | Remove it: the shared key pays again      |
| GET    | `/api/users`                       | Owners: every user with `role` and `from_owner_emails` (#112) |
| PATCH  | `/api/users/{user_id}/role`        | Owners: `{role}`; 409 for the last owner or an `OWNER_EMAILS` owner |
| GET    | `/api/sessions`                    | List chat sessions                        |
| GET    | `/api/sessions/{session_id}`       | Messages in a chat session                |
| DELETE | `/api/sessions`                    | Delete all chat sessions                  |
| DELETE | `/api/sessions/{session_id}`       | Delete one chat session                   |
| PATCH  | `/api/sessions/{session_id}`       | Rename a chat session                     |
| POST   | `/api/chat`                        | Send message, get response                |
| POST   | `/api/chat/stream`                 | Send message, stream response (SSE), used by the UI. Its first events name the session (`session_id`, new chats) and the saved messages (`message_ids`); a stopped answer ends with `stopped` instead of `done`. `regenerate: true` answers the chat's last question again in place of its last answer (409 when the chat does not end with that question, or its answer is still being generated) (AID-79) |
| POST   | `/api/chat/messages/{message_id}/stop` | Stop an answer being generated: status `stopping`, then `stopped` with its partial text and trace, seen at the answer's next event (another worker process sees it at its next save). Answers `{id, status}`; an answer already over keeps its status. 404 not an answer in the user's chats (AID-79) |
| PUT    | `/api/chat/messages/{message_id}/rating` | `{rating: 1 \| -1 \| null}` on a finished answer, saved with it and sent back in the history. 404 not the user's message, 409 a question or an answer still generating or failed (AID-79) |
| GET    | `/api/history`                     | Message history                           |
| POST   | `/api/chat/messages/{message_id}/claim-check` | Run again the claim check of an answer whose check could not run; answers with the `claim_check` event data and saves it in place of the failed one. 404 not the user's message, 409 no failed check to run again (#139) |
| POST   | `/api/chunks/ingest-detaljplan`    | Ingest one detaljplan PDF or Markdown     |
| POST   | `/api/chunks/ingest-data-folder`   | Ingest every file in a data folder        |
| POST   | `/api/analyze`                     | Multi-agent feasibility analysis          |
| GET    | `/api/db/sources`                  | What each store reads: `local` = the agent's corpus ("Agent corpus · Postgres" with host/database + chunks + kommuner + models, or the disk store folder), the one the Database tab shows; `neon` = the legacy pgvector tables of `DATABASE_URL`, no longer shown (#114); never a password |
| GET    | `/api/corpus`                      | Owners and developers: active and previous corpus version, the replace job (progress), unfinished uploads, history, disk use (#114, `corpus_admin.py`) |
| POST   | `/api/corpus/uploads`              | Owners: start or resume an upload (`{file_name, size, manifest}`); 400 bad manifest, 507 no room |
| GET / PUT / DELETE | `/api/corpus/uploads/{id}` | Owners: its state / one part at `?offset=` (raw bytes, at most `CORPUS_UPLOAD_PART_MB`, 409 for a gap) / discard |
| POST   | `/api/corpus/uploads/{id}/restore` | Owners: start the replace job of a complete upload (one at a time) |
| POST   | `/api/corpus/rollback`             | Owners: the previous version goes live again (instant) |
| GET    | `/api/corpus/manifest`             | Owners: the active corpus's manifest (schema `corpus`) |
| POST   | `/api/corpus/download-link`        | Owners: a link valid 5 minutes (signed, never a sign-in) for `GET /api/corpus/download?token=`, which streams `pg_dump -Fc --compress=zstd:3 -n corpus` |
| GET    | `/api/db/overview`                 | Chunk counts per table and per source (`store`=neon/local) |
| GET    | `/api/db/chunks`                   | Paginated chunks (`table`=law/document, `source` (local: kommun code), `doc_type`, `doc_id`, `q`, `store`); local without a kommun: store order, `total` null with a text filter |
| GET    | `/api/db/documents`                | Local store: a kommun's documents (`source`, `doc_type`, `q` title filter, `scanned`) by type then title, with chunk counts and a `scanned` flag |
| POST   | `/api/db/search`                   | Retrieval top-k on both pools, no model call (`store`: neon = pgvector, local = localrag) |
| GET    | `/api/docs/locate`                 | Where to open a cited chunk: PDF page + zoom on the passage, or the original URL with `#:~:text=`; `download=false` answers at once with `needs_download` + `source_host` |
| GET    | `/api/docs/pdf/{chunk_id}`         | The chunk's crawled PDF with the passage highlighted |
| GET    | `/api/docs/tool-image`             | The image an agent tool call looked at (`view_map_area` / `view_pdf_page`), re-rendered for the inspector |
| GET    | `/api/benchmark/summary`           | The approaches tested and their success rate per set: four studies (RAG vs agent and its efforts, beyond the verdict, the optimisation round, missing information), best configuration per set and per study, from the versioned result files, cached until one changes (#116, `agentic/bench_summary.py`) |
| GET    | `/api/benchmark/uppsala`           | The Uppsala case study (`agentic/uppsala_study.py`): the versioned `data/agentic/uppsala-study.json`, 404 before its `summary` command has run |
| GET    | `/api/benchmark/sets`, `/cases`, `/case`, `/image/{id}` | Benchmark case sets, cases, one case + its past results (`data/agentic/bench-*.json`), plankarta crop |
| POST   | `/api/benchmark/run`               | Run the agent on a case now (chat settings) and grade it; background job (spends credits) |
| GET    | `/api/benchmark/run/{job_id}`      | Progress and result of that job (polled) |
| GET    | `/api/pipeline`                    | Measures of each corpus-building step (crawl coverage, PDF filter errors, OCR benchmark, checks, retrieval eval, plans, tool latency) read from the files the steps write; cached until one changes. Without a corpus: the national snapshot `data/agentic/pipeline-national.json` |
| POST   | `/api/pipeline/search-test`        | Owners and developers: start a search test on the connected corpus (`{chunks}`, 1-200, default 40) in the background, on the caller's OpenRouter key if saved; 409 while one runs (#124) |
| GET    | `/api/pipeline/search-test`        | Owners and developers: the one current or latest run (progress, then result or failure message), `null` when none since the backend started |
| GET    | `/api/place/profile?lat=&lon=&language=` | Place profile of a pinned point, its notes and permits in the page language (`sv`/`en`, default `en`, ADR-0013): property (live), plans with their documents, zones, plans in progress, inside / outside detaljplan (no model call, ADR-0003) |
| GET    | `/api/place/coverage`              | Every kommun with a snapshot, pilot or plan-layer (code, name, bbox, fetch date); the map no longer reads it, it opens straight on central Uppsala (`PlacePanel.FIRST_VIEW`, set before its first frame) |
| GET    | `/api/place/review/coverage`       | Every registry kommun and snapshot as a GeoJSON outline: covered, polygons, matched, fetch date, why not (review mode) |
| GET    | `/api/place/review/plans?bbox=`    | The plan polygons in a box of at most 2° by 1°, at most 4,000, with their match level and `truncated`; 422 for a wider or malformed box (ADR-0008) |
| GET    | `/api/place/search?q=`             | Property / address / place search for the map (the pilot kommun's property register for a designation such as "Kvarngärdet 10:2", its address register for a street and number, else Nominatim at 1 request/s); 503 when Nominatim is down |
| GET    | `/api/glossary`                    | The shared glossary, {term: English explanation}, for the page's tooltips; no sign-in (still behind the access gate, ADR-0014) |

---

## Database Schema (Key Tables)

| Table              | Key Columns                                                              |
| ------------------ | ------------------------------------------------------------------------ |
| `users`            | id, name, email, email_verified, image, role (owner / developer / user, default user, #112) |
| `accounts`         | id, user_id (FK), provider_id, password (hash)                           |
| `sessions`         | id (= JWT `sid`), user_id (FK), expires_at; token unused (ADR-0001)      |
| `user_api_keys`    | user_id (FK) + provider (`openrouter`), encrypted_key (Fernet, API_KEY_ENCRYPTION_KEY), last4 (#108) |
| `chat_sessions`    | id, user_id (FK), title, updated_at                                      |
| `corpus_versions`  | action (replace / rollback / download), status (running / done / failed), user_id, user_email, file_name, model, chunks, kommuner, built, progress (JSONB), detail, started_at, finished_at: the corpus history, and a replace's job state (#114) |
| `chat_messages`    | id, session_id (FK), role, content, trace (JSONB, pipeline events), status (streaming / done / error, assistant only), created_at |
| `document_chunks`  | id, document_id, document_name, chunk_index, content, embedding (3072)  |
| `law_chunks`       | id, law_name, source_file, chapter, section, chunk_index, content, embedding (3072) |

Tables are created at startup by `Base.metadata.create_all` in `backend/src/main.py`, which never alters an existing table: columns added later (`chat_messages.trace`, `status`, `users.role`) are added there with an idempotent `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`. Migrations/init: `backend/src/db/init.sql`. Match functions (pgvector): `backend/src/db/match_functions.sql`.

---

## Build & Run Commands

```bash
# Start all services (db, backend, frontend) via Docker
docker-compose up --build

# Backend only (dev, requires local .env). uv installs from uv.lock (PCR-0009)
cd backend && uv sync && uv run uvicorn main:app --app-dir src --reload --port 8000

# Frontend only (dev). Bun installs from bun.lock (PCR-0009)
cd frontend && bun install && bun run dev

# Backend tests and lint (config in backend/pyproject.toml); the corpus extra holds what the corpus tests import
cd backend && uv sync --extra corpus && uv run pytest
cd backend && uv run ruff check

# Frontend tests and lint
cd frontend && bun run test
cd frontend && bun run test:coverage
cd frontend && bun run lint

# Ingest law chunks (run once after DB is up). Input .txt files go in backend/src/chunking/laws/,
# detaljplan files in backend/src/chunking/data/. Neither folder is tracked, create them locally.
cd backend && uv run python src/chunking/ingest_laws.py

# Ingest a detaljplan PDF via API
curl -X POST http://localhost:8000/api/chunks/ingest-detaljplan \
  -H "Content-Type: application/json" \
  -d '{"input_path": "path/to/plan.pdf"}'
```

### Run the app on this machine

The app configuration (agent chat, local corpus, GPT-6 Luna) is in `backend/.env` with the secrets, so no
command-line overrides are needed. Don't blank `ACCESS_GATE_PASSWORD` or override `.env` values when starting it
for the user. Needs the GPU and `backend/data/` (local store, `corpus/plans.jsonl`).

```bash
# 0. Nothing already running? (a stale backend on :8000 or frontend on :3000 makes the new one fail)
#    PowerShell: Get-CimInstance Win32_Process | ? { $_.CommandLine -match 'uvicorn main:app|next' } | select ProcessId, CommandLine
# 1. Backend (background shell), from backend/ -- use the venv python, not `uv run` (re-syncs the venv)
cd backend && .venv/Scripts/python.exe -m uvicorn main:app --app-dir src --port 8000 > backend.log 2>&1
#    ready when http://localhost:8000/docs answers; the corpus store and embedding model preload in a
#    background thread (~30-60 s) -- the first chat waits for it
# 2. Frontend (background shell), from frontend/
cd frontend && bun run dev                         # hot reload
#    or: bun run build && bun run start            # lighter; rebuild after any frontend change
# 3. http://localhost:3000 -> access-gate password (from backend/.env, the user types it) -> sign in
```

Check: `curl -s localhost:8000/docs -o /dev/null -w "%{http_code}"` -> 200 (or 401 with the gate on: still up).
Logs: `backend.log` (startup errors: missing key, store not found, CUDA). Stopping a background shell does not
kill the Python/Node children on Windows: stop them with `Stop-Process` before restarting.

### Environment Variables

Backend (`backend/.env`), names as read by the code:

- `DATABASE_URL`
- `AI_GATEWAY_API_KEY` (if set, model calls go through the Vercel AI Gateway) or `OPENAI_API_KEY`
- `LLM_PROVIDER` (openai | gateway | openrouter, with `OPENROUTER_API_KEY` or `OPENROUTER_KEY` | hopscotch, with `HOPSCOTCH_API_KEY` and optional `HOPSCOTCH_BASE_URL`), `LLM_MODEL` -- optional chat override (`backend/src/llm.py`). Hopscotch model ids name the provider that serves the call: `openai/<model>` becomes `openai-main/<model>`; take other ids from its `GET /v1/models`. The decision model (Jev) stays on OpenRouter
- `API_KEY_ENCRYPTION_KEY` -- Fernet key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) that encrypts users' own OpenRouter keys (`backend/src/user_keys.py`, #108). Unset: users can't store a key and the shared `OPENROUTER_API_KEY` pays for everything. Comma-separated to rotate (the first encrypts, all decrypt); losing it makes stored keys unreadable (they count as no key)
- `LLM_TIMEOUT_S` (default 180) -- max wait per API response or stream chunk, one retry
- `LLM_REASONING_EFFORT` (answers), `LLM_REWRITE_REASONING_EFFORT` (query rewrite, default low)
- `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `EMBEDDING_DIM`, `EMBEDDING_QUERY_PREFIX`, `EMBEDDING_DOCUMENT_PREFIX` -- embedding model of the pgvector tables (`backend/src/embeddings.py`; default openai text-embedding-3-large at 3072, PCR-0004); `EMBEDDING_RUNTIME` (auto | torch | onnx) for local models
- `RAG_TOP_K` (default 10) -- chunks per pool (laws / documents) given to the answer model
- `RETRIEVAL_BACKEND` (pgvector | local) + `LOCAL_RAG_MODEL` / `LOCAL_RAG_MODE` / `LOCAL_RAG_DENSE_QUERY` / `LOCAL_RAG_RERANKER` -- the chat's retrieval (`localrag/service.py`)
- `LOCAL_RAG_STORE` (disk | neon | memory, PCR-0005), `CORPUS_DATABASE_URL` (the hosted corpus, Neon branch `demo`), `CORPUS_DATA_DIR` (corpus folder relative to `backend/`, default `data`)
- `CORPUS_UPLOAD_DIR` (the uploads volume of the Corpus panel, default `data/uploads/corpus`), `CORPUS_UPLOAD_PART_MB` (default 50), `CORPUS_DB_DISK_GB` (the corpus database's disk, default 40: a restore checks its free space against it, Postgres can't tell) -- `corpus_admin.py`, #114
- `CHAT_MODE` (rag | agent) + `AGENT_MODEL`, `AGENT_EFFORT` (final answer, medium), `AGENT_EXPLORE_EFFORT` (tool turns, medium), `AGENT_MAX_STEPS` (10)
- `AGENT_TRAJECTORY_DIR` -- unset by default; when set (relative to `backend/`, e.g. `data/agentic/trajectories`) the chat saves each agent answer's whole loop as `<dir>/<chat id>/<message id>.json` (a chat = one folder): every model call with the input it was sent and its output (reasoning summary asked for), every tool result whole, the images beside it in `<dir>/<chat id>/<message id>/` (`agentic/trajectory.py`, AID-124)
- `DECISION_MODEL` (default `typesafe/jev-1.14`, through OpenRouter's System One endpoint with `OPENROUTER_API_KEY` / `OPENROUTER_KEY`), `CLAIM_CHECK_TIMEOUT_S` (20) -- the live claim check of agent answers (`agentic/claim_check.py`)
- `PDF_CACHE_DIR` (default `data/cache/pdf`) -- crawled PDFs downloaded from their URL when the crawl folder lacks them
- `HF_HUB_DISABLE_XET=1` -- Hugging Face downloads can hang on Windows without it
- `MISTRAL_API_KEY` -- PDF OCR
- `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` -- optional, turn on Langfuse tracing of model calls
- `OPENAI_BASE_URL` -- optional override of the OpenAI endpoint
- `JWT_SECRET_KEY`, `ACCESS_TOKEN_EXPIRE_MINUTES`
- `OWNER_EMAILS` -- comma-separated, case-insensitive: these accounts become owners at startup and at each sign-in / sign-up (`backend/src/roles.py`, #112). Never demotes; an owner listed here can't be demoted from the app. The first owner must sign up before anyone else can with that email (no email verification; the access gate is the only fence)
- `ACCESS_GATE_PASSWORD`, `ACCESS_GATE_COOKIE_DOMAIN`, `ACCESS_GATE_COOKIE_SAMESITE`, `ACCESS_GATE_COOKIE_SECURE`
- `DEV_ACCESS_PASSWORD`, `APP_ENV`, `CORS_ALLOWED_ORIGINS`, `COOKIE_SAMESITE`, `COOKIE_SECURE`

Frontend (`frontend/.env`):

- `NEXT_PUBLIC_API_URL` (e.g. `http://localhost:8000`)
- `API_PROXY_TARGET`

---

## Key Files Reference

### Backend (Python / FastAPI)

- `backend/src/main.py` -- FastAPI app entry, CORS, router registration
- `backend/src/answer_language.py` -- the answer-language rule every answer prompt carries, and `split_language` for the rewrite's `LANG:` line (PCR-0006, ADR-0011). The agent's answer and ask reminders (`agent.language_reminder`) quote the user's own words (`run_agent(words=)`, the chat's question without the place context in front of it)
- `backend/src/glossary.py` -- Swedish domain terms an English text keeps in Swedish, with their English explanation; `explained` adds them in parentheses to the place card's English texts
- `backend/src/routers/glossary.py` -- `GET /api/glossary`
- `backend/src/llm.py` -- chat client and model name resolution (OpenAI, AI Gateway, OpenRouter), Responses API helpers, timeout and retry (PCR-0003)
- `backend/src/embeddings.py` -- `Embedder` (openai / openrouter / a local OpenAI-compatible server / in-process sentence-transformers), `get_embedder()` from `EMBEDDING_*`; the vector column dimension is `EMBEDDING_DIM`; `main.py` logs an error when the tables were embedded with another model (PCR-0003, PCR-0004)
- `backend/src/pipeline_trace.py` -- `CallRecorder` + `recorded_chat_completion` / `recorded_embedding`: prompts, outputs, token usage, cost and timings of every call, for the pipeline inspector
- `backend/src/observability.py` -- Langfuse tracing wrappers for chat and embedding calls, no-op when Langfuse is not configured
- `backend/src/models.py` -- SQLAlchemy ORM models
- `backend/src/schemas.py` -- Pydantic request/response schemas
- `backend/src/security.py` -- JWT creation/decoding, password hashing
- `backend/src/user_keys.py` -- users' own OpenRouter keys (#108): Fernet-encrypted in `user_api_keys`, `key_for` gives the router the decrypted key or None. The chat runs its model calls inside `llm.openrouter_key(key)`, a ContextVar read by `chat_client_settings` (provider openrouter) and `ask_decision_model`; the agent's worker thread and the claim check's pool run in `contextvars.copy_context()`. Embeddings stay on the shared key, except the search test (#124): its thread enters `llm.openrouter_key` itself (ADR-0022), so its question-writing calls and, with an openrouter embedder, its query embeddings run on the caller's key. `llm.public_error` keeps keys out of the error texts sent and saved
- `backend/src/dependencies.py` -- `get_current_session` checks the bearer JWT and its login session row, `get_current_user` returns its user, `require_role(*roles)` the user if their role is listed, else 403 (#112)
- `backend/src/roles.py` -- roles owner / developer / user (`STAFF` = owner + developer: ingestion, benchmark runs, and every route of the Benchmark, Pipeline and Database views, which the sidebar hides from users), `OWNER_EMAILS` promotion at startup and sign-in, `set_role` (never the last owner, never an `OWNER_EMAILS` owner)
- `backend/src/routers/users.py` -- owners list users and change roles
- `backend/src/routers/access_gate.py` -- Access gate unlock
- `backend/src/routers/auth.py` -- Signup, signin, token, signout, /me, profile, password
- `backend/src/routers/chat.py` -- Chat and streaming chat endpoints, chat session CRUD; the streamed answer is generated in a background thread and saved as it goes (see Chat Request)
- `backend/src/routers/chunks.py` -- Ingestion endpoints
- `backend/src/chunking/ingest_pipeline.py` -- Core ingestion: OCR, chunk, embed, push
- `backend/src/chunking/chunk_detaljplan.py` -- Detaljplan chunker
- `backend/src/chunking/chunk_laws.py` -- Law TXT chunker (chapter/section aware)
- `backend/src/chunking/ingest_laws.py` -- CLI script to ingest all law TXT files
- `backend/src/chunking/embed.py` -- Embedding helpers
- `backend/src/chunking/reembed.py` -- re-embeds the stored chunks with the configured model (alters the vector dimension, stores the model label as the column comment). Needs `--yes`; meant for a dedicated Neon branch
- `backend/src/ocr/` -- Mistral OCR, PDF to Markdown
- `backend/src/routers/db_browser.py` -- read-only chunk browser + search over both stores (never user tables or embeddings); local kommun and type counts from `localrag.store.summary`; `/api/db/sources` names the real source of each store
- `backend/src/corpus_admin.py` + `backend/src/routers/corpus.py` -- the Corpus panel (#114): resumable uploads under `CORPUS_UPLOAD_DIR`, the replace job (Postgres advisory lock; sha256, dump contents, free space, `pg_restore -j 4` into schema `corpus_next`, validation, swap in one transaction, cache refresh), roll back, download link. Database work through `PgOps` (tests use a fake)
- `backend/src/localrag/corpus_dump.py` -- the dump's manifest, its table-of-contents check (only schema `corpus_next`), the validation rules, the swap / roll back SQL; `backend/src/localrag/export.py` -- `python -m localrag.export` on the developer PC: disk store -> local Postgres schema `corpus_next` -> `pg_dump` + manifest
- `backend/src/routers/docs.py` -- opens a cited chunk in its original document (PDF page + highlight, or URL text fragment; the PDF comes from `corpus.pdf_files`); chunks come from the agent's corpus tools
- `backend/src/routers/benchmark.py` -- Benchmark view API: case sets, past results parsed from the result file names, in-memory run jobs (lost on restart)
- `backend/src/routers/place.py` -- `/api/place/*`
- `backend/src/routers/pipeline.py` -- Pipeline view API, written for a reader without the project's context: six steps (collect, filter, read/OCR, index, plan registry, search tools), each with what it does, how it is measured, a status, tiles and detail sections, from `data/corpus/check.json`, the manifests, `data/agentic/coverage-*.json` / `replay-*.json`, the PDF filter decisions, `data/eval/ocr-*.json` and the latest `localrag.eval` file; cached until a source file changes; `python -m routers.pipeline --snapshot` refreshes the national snapshot. Also the search test routes (#124): one run per process, held in memory, in its own thread; the section marked `search_test` is where the view shows it (set in `_tools_step` and in the snapshot)
- `backend/src/localrag/search_modes.py` -- the search test (#124): `sample_chunks` (half statute, half municipal; random rowid lookups on a large store), `write_natural_question` (chat model), `reference_questions` (a statute section in four spellings, a property label as kommun + N:N, a plan identifier with and without `P`/`DP`), `search_question` (semantic / keyword / hybrid, top 10, a municipal chunk within its kommun), `build_report`, `run_search_test`
- `backend/src/benchmark/` -- the early retrieval-only embedding benchmark on the pgvector tables: `export_corpus.py`, `models.toml`, `questions.jsonl`, `generate_questions.py`, `run.py` (hit@k / recall@5 / MRR; vectors cached in `src/benchmark/cache/`, results in `src/benchmark/results/`). Its frozen corpus `src/benchmark/data/corpus.jsonl` (gitignored) also holds the 7 `legacy:` documents `corpus.extract` keeps
- `reports/` -- the benchmark, technical, hosting and place-evaluation reports (generated into `../pyrmit_doc/` by `agentic.report`, `agentic.report_technical`, `place.report`: copy them here after regenerating) and the hand-written architecture report and status deck (HTML, printed to PDF with headless Chrome)
- `backend/src/place/` -- `sources.py` (layers, attribute mapping, pilot kommuner), `fetch.py` (snapshot CLI), `registry.py` (`plan_sources.json`, built from the survey in `docs/research/`), `plan_layers.py`, `plan_links.py`, `review.py` (review mode, ADR-0008), `store.py` (`PlaceStore`, STRtree per layer), `live.py`, `profile.py` (`build_profile`), `permits.py`, `context.py` (the place as text for the agent), `geocode.py`, `check_sources.py` / `check_search.py` / `bench_answers.py` / `bench.py` / `report.py` (the evaluation, see Place Lookup)
- `backend/src/localrag/` -- `analyzer.py` (Swedish BM25 tokens), `gazetteer.py`, `index.py` (VectorStore), `store.py` (disk store), `retriever.py` (`LocalRetriever`), `service.py` (chat integration), `eval.py` + `questions.jsonl`, `rewrite_queries.py`, `models.toml`, `pg_store.py` (the hosted corpus: loader + `PgStore` / `PgRetriever`, in Postgres schema `corpus`, #114). Never `pip install` a package that depends on torch without the CUDA index
- `backend/src/agentic/` -- `tools.py` (CorpusTools + tool schemas), `agent.py` (tool loop; `record=True` keeps the whole loop in `AgentRun.transcript`), `trajectory.py` (saves it per answer, `AGENT_TRAJECTORY_DIR`), `service.py` (chat integration, `CitationNumberer`), `claim_check.py` (live claim check of a chat answer by the decision model Jev: `check_claims`, its settings `CheckOptions`, `stretches` = an answer cut into the stretches judged), `claim_audit.py` (the claim-support eval: recheck, audit, report), `claim_referee.py` + `referee_questions.json` (#125: the claim check graded against a referee model on a locked Uppsala question set, tuning / validation split by case: run, referee, report, recheck; #126: prompts, labels, tune; #128: second, cases, measure; #129: improve), `run.py` (CLI), `bench.py` + `cases*.jsonl`, `cases_from_caselaw.py`, `cases_from_corpus.py`, `cases_from_plans.py`, `rejudge.py`, `grounding.py`, `health.py`, `replay.py`, `coverage.py`, `report.py` / `report_technical.py` (PDF reports), `bench_summary.py` (the Benchmark tab's studies from the result files, #116)
- `backend/src/corpus/` -- the offline corpus steps (see Offline Corpus): `common.py` (paths: `BACKEND_DIR` = `backend/`, `DATA_ROOT` from `CORPUS_DATA_DIR`), `municipalities.py`, `laws.py`, `crawl.py`, `ocr.py` + `ocr_engines.py` (run in `backend/.venv-ocr`), `extract.py`, `pdf_filter.py`, `chunk.py`, `plans.py`, `check.py`, `snapshot.py`, `caselaw.py` (MÖD rulings for the case benchmark, not searchable), `pdf_files.py` (where the serving code reads crawled PDFs and OCR outputs: crawl folder, else a cache filled from the PDF's URL)
- `backend/src/db/database.py` -- SQLAlchemy engine + `get_db` session factory
- `backend/src/db/push_db.py` -- `PushDB` class: psycopg2 inserts into chunk tables
- `backend/src/db/init.sql` -- DB initialisation (pgvector extension, table creation)
- `backend/src/prompts/land_law_prompt.yaml` -- Prompt that rewrites user questions into Swedish legal search terms

### Frontend (TypeScript / Next.js)

- `frontend/next.config.js` -- `/api/*` rewrite to the backend
- `frontend/lib/auth.ts` -- Token storage (localStorage), `authFetch`, access-gate redirect
- `frontend/lib/i18n.tsx` -- `LanguageProvider` (page language, remembered in localStorage `pyrmit.language`, glossary fetched once), `useLanguage().t` (its type: `Translate`), `fill` for `{name}` placeholders (ADR-0012)
- `frontend/lib/messages.ts` -- the page's texts, `en` and `sv`, one key per text
- `frontend/app/globals.css` + `frontend/tailwind.config.js` -- the look: colours, one shadow and three easings as CSS variables with dark values (`--ink`, `--line`, `--mist`, `--brand`, `--brand-ink` = the brand as text, `--danger` / `--ok` / `--warn` and their `-tint`), under the Tailwind names `brand`, `brand-dark`, `brand-tint`, `brand-ink`, `danger`, `ok`, `warn` (`text-danger`, `bg-warn-tint`...) and `font-display` (Schibsted Grotesk from `app/layout.tsx`); the restyled views take their colours from these (the staff views, Benchmark / Pipeline / Database, and a few hover tints still write their own). The chat's motion is in classes prefixed `ui-` (`ui-rise`, `ui-shimmer`, `ui-word`, `ui-flag`, `ui-pin-drop`...), the source and map panels' under `.source-*` / `.place-map`, the settings page's surfaces in `ui-card` (a card of the page), `ui-field` (a text field with the message box's focus ring) and `ui-primary` (the brand button of a form's main action), its other buttons `ui-pill` / `ui-icon-button` as under an answer; one rule ends every animation and transition at once under `prefers-reduced-motion`, except the spinners (`ui-ring`, `animate-spin`). `ui-fresh` on an answer makes its citation numbers and flags pop in, only for an answer written on this page. Every button shrinks a little when pressed, except one as wide as its row (`w-full`): one global rule, so a button sets no press of its own. In the built CSS a hand-written `.ui-*` rule comes after the plain utilities and before the variant ones (`hover:`, `dark:`), so it beats the first and loses to the second
- `frontend/components/LanguageSwitch.tsx` -- SV / EN switch, a segmented control whose pill slides to the chosen language on the app's spring, on the access gate, the sign-in page and first in Settings (#133, look #162)
- `frontend/components/Term.tsx` -- a Swedish domain term, with its glossary explanation as tooltip on the English page (ADR-0014)
- `frontend/lib/dev-access.ts`, `frontend/lib/access-gate-server.ts` -- Access-gate cookie helpers
- `frontend/app/(protected)/page.tsx` -- Main page: Sidebar + Chat
- `frontend/app/(protected)/auth/page.tsx` -- Login / signup
- `frontend/app/(protected)/layout.tsx` -- Server-side guard: redirects to `/dev-access` without the access-gate cookie
- `frontend/app/dev-access/` -- Access-gate password page
- `frontend/components/QuestionCard.tsx` -- The agent's question card (`QuestionCard`, `getQuestionCard`), see Agentic RAG
- `frontend/components/Chat.tsx` -- Message list, SSE stream consumption, session history fetch; a new chat is announced
  to the sidebar on the `session_id` event and a question taken in an existing chat through `onAsked` (the page then
  refreshes the history, where the chat now belongs under today); opening another chat aborts the local stream only, and history
  messages with status "streaming" are re-fetched every 2 s until done. An answer (`Answer`) is its work log, its
  text, and under it two pills, "Sources" and "Inspect pipeline", one open at a time. The message box (a text box that grows to about eight lines, Enter sends, Shift+Enter breaks the line) sits mid-page
  on the start screen and glides to the bottom at the first question (`--lift`); the start screen has no entrance animation. One source panel for the whole chat (`source`
  state: what it shows and the answer it belongs to; the sentences it underlines are read from that answer's claim
  check at each render, so they follow a check that arrives or is run again), rendered right before the map panel,
  whose place it takes while docked (`.source-dock + .place-map` in `globals.css`: the chat keeps its width);
  opening the map or another chat closes it. A check run again from "Try again" replaces the `claim_check` event of
  its message (`replaceClaimCheck`). Each message carries its speaker for a screen reader ("You" / "Pyrmit")
- `frontend/components/WorkLog.tsx` -- what the agent does before it answers, from the stream's steps (`Step`) or the
  saved trace (`stepsFromTrace`): while it works, "Working" with a timer and the last 6 steps (tool, what it asked,
  result summary, duration; a map or PDF step with a thumbnail from `ToolImage`; `plural` picks the one / other text of a count); once the text starts, one line,
  "Worked for N s" and the number of tool calls, that opens the steps. An answer reopened from the history has no
  measured time and says "Steps"
- `frontend/components/StartScreen.tsx` -- a new chat before its first question: the frog, the headline and four
  suggested neighbourhood-scale projects in Uppsala (an eco-district in Ulleråker, the southeastern districts around Bergsbrunna, land allocation in Östra Sala backe, turning Boländerna into a mixed district), each asked when clicked; one comes with a place (Ulleråker, plans in progress on the esker's water protection area), which the chat pins, shows on the map and sends as the question's place (`Chat.askSuggestion`, #162) (hidden in a window under 620 px high); it keeps the room (`slotRef`) the chat lifts its message box into
- `frontend/components/PipelineTrace.tsx` -- "Inspect pipeline" panel rendering `pipeline` events (live or from saved `trace`): a totals line (time, tokens, cost) then one collapsible step per stage (Understand, Retrieve, Agents, Verdict, Answer) with a one-line summary, and the stage's API calls nested inside (assigned by call kind/name in `stepOf`). An expanded `view_map_area` / `view_pdf_page` tool call shows the image the agent looked at: traces store no images (tool records carry `tool` + `image`), `ToolImage` re-renders them from the call's arguments via `/api/docs/tool-image` (older traces: tool taken from the call name)
- `frontend/components/DatabaseBrowser.tsx` -- Database view of the agent's corpus only (store `local` in the API;
  the "pgvector tables" toggle and every Neon mention went in #114, the legacy routes stay): its name and detail from
  `/api/db/sources` ("Agent corpus · Postgres / · disk / · memory", generic label when the route fails), the Corpus
  panel for owners and developers, stats, chunk browsing, search playground. Local kommun documents: kommun select (documents and scanned PDFs per kommun), document-type chips,
  "Only scanned PDFs" (OCR) checkbox, then the kommun's documents by type (`DocumentList`, click one for its chunks;
  scans carry an OCR badge); without a kommun, chunks in store order. Every local
  chunk (browse and search) links to its original (`SourceLinks`): crawled PDF opened at the passage in the
  `SourceViewer` panel (`autoOpen`, n = 0: no citation number) plus the PDF's URL on the kommun site, web page /
  statute in a new tab at the passage (`openPageAtChunk`); a document's "Open the PDF" lists its chunks beside it.
  `/api/db/chunks` rows carry `url`, local `/api/db/search` matches `chunk_id` / `doc_id` / `kind` / `url`
  (`localrag.service._row`). The 7 "legacy:" PoC documents have no original
- `frontend/components/CorpusPanel.tsx` -- the Database tab's Corpus panel (#114): active and previous version (built, model, chunks, kommuner, uploaded by / when), the replace job's progress (polled every 3 s), history; owners also get Replace (dump + manifest, uploaded in parts by `sendParts`, resumable by picking the same file), Roll back (confirmed), Download (a signed link the browser follows: no 10 GB in memory) and Manifest
- `frontend/lib/corpus.ts` -- document type names / hints and number formatting shared by the Database and Pipeline views
- `frontend/components/ChunkCard.tsx` -- Expandable chunk card (source, chunk index, distance badge, content)
- `frontend/components/SourceViewer.tsx` -- Side panel for a clicked citation [n]: cited chunks + the original document at the passage.
  With `dock` (the chat) it sits beside the conversation on a window of at least 1200 px (`DOCK_MIN_WIDTH`), opening
  and closing by its width; narrower, with a PDF open (a page needs the width), and everywhere else, it glides in
  over the page behind a backdrop, as a `dialog`. Opening it moves the keyboard focus into it, closing it gives the
  focus back to what opened it; Escape closes it unless a field already took the key (`defaultPrevented`: the
  sidebar's rename field).
  No open button for the 7 `legacy:` documents of the early prototype (963 Vallentuna chunks added by hand without
  file or URL, in corpora built before the schema labels: `corpus.chunk` now rejects them, they have no date and no
  address), a note instead; only the clicked button
  waits (the latest click wins)
- `frontend/components/CitedMarkdown.tsx` -- Answer markdown with [n] citation chips (`linkCitations`), shared by Chat and Benchmark. The chips and flags are one module-level component (`MarkdownLink`) fed through a context: defined inside the render it would be rebuilt, and its entrance replayed, at every re-render. A flag's link gets a tag of its own (`claim-flag`, `tagClaimFlags`): react-markdown keys a paragraph's children by tag and count, so a flag counted among the links would rebuild every citation number after it when the claim check arrives. `writing`: a rehype step wraps each word so the words of an answer being written fade in (a test reads such an answer by its paragraph's text)
- `frontend/components/place/` -- `PlacePanel` (map panel beside the chat, opened by the pin button in the message
  bar; it opens on Uppsala, `HOME_KOMMUN`: full-height map, the card as a glass sheet with a grabber, Apple Maps style, a hint to click the map before a place is pinned and a skeleton card while the place is looked up; system font; controls styled in
  `globals.css` under `.place-map`; the review mode's switch, fetches and legend, ADR-0009), `PlaceMap` (MapLibre 6 +
  OpenFreeMap Positron, outlines per kind, the review layers, `bottomInset` keeps the view centred above the sheet,
  attribution required by ODbL / OpenMapTiles / OpenFreeMap kept small; draws props and fetches nothing),
  `PlaceCard` (iOS-style grouped sections with icon tiles; "None found" vs "could not be reached"), `PlaceSearch`
  (floating search, Enter only; a match becomes a grey proposed pin with "Pin here"), `PlaceChip` (the chat's pinned
  place above the input), `glass.ts` (the shared glass style); `frontend/lib/place.ts` -- types
  and `fetchPlaceProfile`
- `frontend/components/BenchmarkOverview.tsx` -- the Benchmark tab's "Approaches tested" view, second after the Uppsala case study (#116): one table per study, solutions by benchmark set with the success rate, cost and time per answer, the best result per set in green (ties too), the study's best configuration and the one in use badged, a solution's full measures and source files on click
- `frontend/components/BenchmarkUppsala.tsx` -- the Benchmark tab "Uppsala case study", in cards like "Approaches tested": headline tiles, the hand-written reading (`uppsala_findings.json`: a figure, a title, two sentences each), the four modes with the mode confusion as a heatmap, the answer formats against the four mode formats (paired difference and interval as a dot and a line), pin vs address vs address looked up with `look_up_place`, when asking back is right, the claim check (the chat's live one, Jev) as one stacked bar against d1.3 ultra, document coverage (plans in force with documents by decade, guidance topics), and every case grouped by mode with its answers as markdown
- `frontend/components/BenchmarkBrowser.tsx` -- Benchmark view (sidebar, above Database), opening on "Uppsala case study" with "Approaches tested" and "Case by case" beside it: browse the case sets, a case's
  reference (verdicts, key points, evidence, source, map crop) and past results, and "Test with the agent" (run + judge)
- `frontend/components/PipelineBrowser.tsx` -- Pipeline view (sidebar, below Benchmark), progressive: an introduction,
  a strip of the six steps (key number + status, click to open), one card per step (status, tiles; opened: what it does,
  how it is measured, collapsible detail sections), a glossary. Given the user's `role`, owners and developers also get
  `SearchTest` in the section marked `search_test`
- `frontend/components/SearchTest.tsx` -- the search test (#124): "Chunks to sample" + "Run search test", progress
  polled every 2 s, the table (share found in the top 1 / 5 / 10 per question kind, spelling and mode) and the misses
  (ranks, top results, keyword tokens with the discarded ones marked), "Export result" saves a finished run as one
  JSON file (#148, `search-test-<time>-<chunks sampled>-chunks.json`); English only (ADR-0012)
- `frontend/components/Sidebar.tsx` -- Session list, new chat, Benchmark / Pipeline / Database buttons, and at the bottom the profile button (initial + name) that opens Settings (#133). Always rendered: `collapsed` folds it into a 64 px rail of icons (each icon named by its `title`, the frog becomes the Open sidebar button on hover or keyboard focus) and `onToggle` is its one menu button; a chat that appears after the first fetch glides in with its title typed out. The chats are listed under the period they were last written in (`periodOf` on `updated_at`: today, yesterday, the 7 and 30 days before, then the month of this year, then the year)
- `frontend/components/Settings.tsx` -- Language, profile, password and the other settings in the chat's look (#162, replacing the iOS style of #134): a back icon button and a title in `font-display`, then each section a `ui-card` on the white page under a display-font heading, with no entrance animation (a staggered rise-in was tried and found distracting), `ui-field` fields, `ui-primary` for a form's main action, `ui-pill` for the others, danger / ok colours from the variables, so dark mode follows the app's. `ApiKeySettings` and `UserRoleSettings` repeat its class strings; `tests/look.ts` (`rawColourClasses`) lets their tests fail on any raw Tailwind palette colour
- `frontend/components/UserRoleSettings.tsx` -- Settings section for owners: every user with a role select; the last owner and `OWNER_EMAILS` owners are locked, a 409's message is shown (#112)
- `frontend/lib/roles.ts` -- `Role`, `CurrentUser`, `isOwner` / `isStaff`, for showing or hiding admin features only (the backend checks)
- `frontend/components/ApiKeySettings.tsx` -- Settings section for the user's own OpenRouter key: paste, replace, remove; shows "Key set (…abcd)", "Using the shared key" or that the feature is off (#108)
- `frontend/tests/` -- Vitest suite copied from dev: `unit/` mirrors `components/` and `lib/` (reference tests
  `lib/auth.test.ts`, `components/Sidebar.test.tsx`; a few files still hold only `it.todo` placeholders), `mocks/handlers.ts` is the shared MSW fake
  backend (override with `server.use(...)`), and `setup.ts` fails any test whose request has no handler.
  `tests/acceptance.test.ts` exists only on an issue's branch. The Dockerfile installs with Bun from `bun.lock`
  (PCR-0009; there is no `package-lock.json`)

### Agents (Multi-Agent RAG)

- `backend/src/agents/base.py` -- `BaseRAGAgent`: shared embedding, pgvector retrieval, LLM call
- `backend/src/agents/law_agent.py` -- LawAgent on law_chunks
- `backend/src/agents/document_agent.py` -- DocumentAgent on document_chunks
- `backend/src/agents/orchestrator.py` -- Combines both into the verdict
- `backend/src/agents/parsers.py` -- `parse_query`, `format_response`
- `backend/src/agents/AGENTIC_FLOW.md` -- Detailed agent flow
- `backend/src/routers/agents.py` -- POST /api/analyze endpoint

### Tests

- `backend/tests/unit/agentic/` -- agent tools on fake corpora, citations numbered for every delta size, images sent once, questions back to the user, task scoring, tool health, coverage causes; `test_replay.py` replays stored tool calls on the real disk store and skips without it
- `backend/tests/unit/localrag/` -- VectorStore growth and resume, the hosted corpus's SQL and file sync
- `backend/tests/unit/place/` -- the place module on a fake Uppsala snapshot (`snapshot.py`, `plan_layer.py`, `hosted.py`), no real services
- `backend/tests/unit/conftest.py` also fakes the kommun list of the gazetteer, so no test reads `data/corpus/municipalities.json`
- `backend/tests/unit/corpus/` -- crawler rules (robots.txt wildcards, `url_key`, off-topic PDFs, sitemaps), PDF filter (no drop without the LLM or a review), OCR benchmark scoring, PDF download into the cache, the data folder
- `backend/tests/unit/` -- pytest unit tests, one file per module in `backend/src/`, same folder layout. `backend/tests/test_acceptance.py` is the one temporary exception, it exists only on an issue's branch. No real database or model calls (PCR-0011). Most files hold only a docstring so far. Known failures are marked `xfail` with a linked issue.
- `frontend/tests/unit/` -- Vitest + jsdom + React Testing Library, one `*.test.ts(x)` file per module in `components/` and `lib/` (PCR-0007). `frontend/tests/acceptance.test.ts` is the one temporary exception, it exists only on an issue's branch. `lib/auth.test.ts` and `components/Sidebar.test.tsx` are the reference examples; a few files still hold only `it.todo` placeholders.
- `frontend/tests/mocks/handlers.ts` -- MSW fake backend shared by all frontend tests; override per test with `server.use(...)` (PCR-0008). Unhandled requests fail the test.
- `frontend/tests/setup.ts`, `frontend/vitest.config.mts` -- test setup and Vitest config.
- `backend/pyproject.toml` `[tool.ruff.lint.per-file-ignores]` -- ruff baseline of pre-existing problems. Shrink only (PCR-0012).

### CI

- `.github/workflows/frontend.yml` -- `frontend / lint`, `frontend / test`, `frontend / docker` (builds the image, does not publish)
- `.github/workflows/backend.yml` -- `backend / lint`, `backend / test`, `backend / docker` (builds the image and imports `main` in it, no database needed)
- Both run on every PR into and push to `dev` and `main`, with no path filter. All six are required checks via the "CI green" ruleset (PCR-0010).

### Team Skills

- `.claude/settings.json` -- enables the `max` plugin from the `release` branch of the `Maxastrand04/Custom-skills` marketplace. The skills are not in this repo. Change them in Custom-skills, merge to `release`, then run `/plugin marketplace update custom-skills`.
- `docs/skills-tutorial.md` -- link to the skills tutorial on GitHub Pages, plus setup notes

---

## Document Ingestion (Detaljplan PDF)

```
1. POST /api/chunks/ingest-detaljplan { input_path, output_path?, document_name, document_id, ... }  (auth required)
   or POST /api/chunks/ingest-data-folder { data_dir, markdown_output_dir, ... } for a whole folder
2. backend/chunking/ingest_pipeline.py:
   a. ensure_markdown_source: if PDF -> Mistral OCR -> .md saved to data/ocr_markdown/
   b. DetaljplanChunker splits markdown into semantic chunks
   c. embed_texts_batch: OpenAI text-embedding-3-large (batched, 3072-dim)
   d. PushDB.push_chunks -> document_chunks (psycopg2, DATABASE_URL)
3. Returns { inserted, deleted } counts
```

## Law Ingestion (Static TXT files)

```
1. Run backend/chunking/ingest_laws.py (CLI only, no API endpoint)
2. LawChunker splits law TXT by chapter (kap.) / section (§)
3. Embed with OpenAI text-embedding-3-large
4. PushDB.push_law_chunks -> law_chunks
```

---

## Chat Request

The frontend uses `POST /api/chat/stream` (SSE); `POST /api/chat` runs the same logic without streaming.

1. Access-gate middleware, then `get_current_user` checks the bearer JWT and its login session.
2. The chat session is created or looked up; the user message and an empty assistant message (status `streaming`) are saved. The answer is generated in a background thread independent of the HTTP connection: the response only relays its events, so closing the tab or opening another chat neither stops nor loses the answer.
3. A model call rewrites the latest message as a standalone English query (location, units and project type from the last 5 messages) and decides the answer language on a first `LANG: sv|en` line (`answer_language.split_language`, ADR-0011).
4. `parse_query` extracts location, units and project type by regex.
5. Location or units missing: general RAG, the query embedded once, the top `RAG_TOP_K` law and document chunks, an answer in markdown in the question's language, given the question as the user wrote it, quoting Swedish verbatim (PCR-0006), and a Sources list. Both present: `Orchestrator.analyze` runs LawAgent and DocumentAgent in parallel and applies fixed rules for the verdict; its texts and `format_response` follow the decided language.
6. SSE events: `session_id`, `thinking`, `tool_call` / `tool_result`, `pipeline`, `response.output_text.delta`, `response.completed`, `done` (or `error`). `relay()` sends a `: keep-alive` comment after 10 s idle (`SSE_HEARTBEAT_S`), since the Next.js dev proxy drops a stream idle for 30 s; the frontend aborts after 45 s without bytes (`STREAM_STALL_MS`) and reloads the session.
7. The worker updates the assistant message from the events: partial content every 2 s, then the final content, its `trace` (every pipeline event) and status `done` (or `error`).

`pipeline` events (`{type: "pipeline", stage, data}`) feed the inspector: `translation`, `intent`, `retrieval` (matched chunks with source, distance, content), `agent_output`, `verdict`, and `call` (one per model, embedding or search call: model, prompts, output, token usage incl. reasoning tokens and the OpenRouter cost, duration), captured by a `CallRecorder` passed to the agents. They are saved in `chat_messages.trace` (~20-60 KB per answer), so a reopened conversation keeps its inspector and sources.

Gotchas: a location the regex misses ("for Vallentuna": only in / at / i / på / vid count) silently takes the general RAG path; the units regex misses "apartment(s)", which the rewrite makes of "lägenheter".

---

## Auth Flow

```
1. POST /api/auth/signup -> creates User + Account (credentials, hashed password) and a login session row -> returns JWT
2. POST /api/auth/signin (JSON) or /api/auth/token (OAuth2 form) -> verifies password, adds a login session row -> returns JWT
3. Frontend stores the JWT in localStorage and sends it as Authorization: Bearer
4. get_current_session decodes the JWT (HS256, JWT_SECRET_KEY, sub = "user:<id>", sid = the session row) and checks
   that the row exists and has not expired; get_current_user returns its user
5. POST /api/auth/signout -> deletes the current login's session row, so its token stops working (ADR-0001);
   the frontend clears the token, and only on a 401 if no newer login replaced it
```

`ACCESS_TOKEN_EXPIRE_MINUTES` (default 10080, 7 days) sets both the JWT expiry and the session row's `expires_at`.

## Access Gate

When `ACCESS_GATE_PASSWORD` (or `DEV_ACCESS_PASSWORD`) is set, every backend request except `/api/access-gate/unlock` and OPTIONS returns 401 `"Access password required"` unless it carries the `dev_access_granted` cookie or an `x-access-gate-password` header. The frontend's `authFetch` redirects to `/dev-access` on that response.

---

---

## Offline Corpus

Everything lives in `backend/data/` (gitignored, ~20 GB with PDFs; only `data/agentic/` (benchmark results) and
`data/eval/` are versioned). The README has the install, data sharing and rebuild guide with times and sizes. `uv sync --extra corpus` installs the backend in editable mode with `backend/src` on the path, so the commands run from `backend/` (`.venv/Scripts/python -m corpus.crawl` on Windows); the local embedding models need `--extra local` and torch with CUDA. Steps, from `backend/`:

```
python -m corpus.municipalities   # Wikidata -> data/corpus/municipalities.json (290 kommuner, websites, ~10k localities)
python -m corpus.laws             # Riksdagen open data -> data/corpus/raw/laws/*.txt (15 consolidated SFS)
python -m corpus.crawl            # kommun websites -> data/corpus/raw/web/<code>/{pages,pdf,manifest.jsonl}
python -m corpus.ocr              # PP-OCRv6 (backend/.venv-ocr, GPU) of PDFs flagged needs_ocr -> raw/web/<code>/ocr/
python -m corpus.extract          # -> data/corpus/documents.jsonl (PyMuPDF text blocks, OCR text when available)
python -m corpus.pdf_filter features|classify|llm|apply   # relevance filter of the crawled PDFs (see below)
python -m corpus.chunk            # -> data/corpus/chunks.jsonl (one chunk per law §, ~1500-char doc chunks)
python -m localrag.index --model st-arctic-l-v2  # embeddings -> data/index/dense/<model>/ (incremental)
python -m localrag.store --model st-arctic-l-v2  # disk store served by the app: SQLite (chunks, FTS5 BM25, places) + vectors.npy
python -m localrag.eval --models st-bge-m3 ... # retrieval eval on localrag/questions.jsonl -> data/eval/ (tagged with the corpus)
python -m corpus.plans            # detaljplan registry + planbestämmelser -> data/corpus/plans.jsonl (needs the store)
python -m corpus.check            # data checks after a rebuild (exit 1 on an error); then agentic.replay, agentic.coverage score
```

- Schema labels (`docs/source-chunk-schema.md`, #106): `corpus.extract` sets `place` (`national` for laws, `kommun`
  stays null), `fetched_at` + `fetched_at_source` (`recorded` by the crawler / `corpus.laws`, else `file_mtime` of the
  raw file), `content_sha1`, and `plan_id` / `plan_stage` from `corpus.plans.plan_groups` (no store needed; redone by
  `pdf_filter apply`). `corpus.chunk` copies them and writes chunks missing `url`, `place` or `fetched_at` to
  `rejected_chunks.jsonl`; `localrag.store` / `pg_store` refuse them too. A rejected chunk does not count as seen, so
  a labelled copy of its text is kept (under its own chunk id: losing the wording is worse than embedding a few more
  chunks). Metadata only: `chunk_text` and the chunk id are unchanged (pinned in `tests/unit/corpus/test_chunk.py`),
  so adding labels to an embedded corpus = re-run extract, chunk, store and pg_store, then `localrag.index` for the
  few recovered copies (it embeds only new ids; plan IDs come out the same on the same documents, so plans.jsonl
  stays valid).
- `corpus.plans` (rule-based, ~30 s): a plan = the detaljplan PDFs of a kommun whose file names reduce to the same
  key (role words, dates, versions, agenda numbering removed), named by the plan page that links only them, else by
  "Detaljplan för ..." on the first page; a key found under 3+ pages of the kommun (`GENERIC_KEY_PAGES`: "foljebrev",
  "samradsredogorelse") is a document type and takes its page, and a page whose PDFs are >= 25 % nameless
  (`NAMELESS_SHARE`: Uppsala's "plankarta.pdf" on every plan page; listing pages 1-7 %) is one plan's page and names
  it (before, Uppsala's 2020s plans merged into 100+-document plans: 15 of 85 had their page, now 84 with the two crawler
  fixes below; 1,354 of its 1,377 plans in force); plan pages without PDFs are plans too (listing pages excluded). Status from
  the page URL and the documents (laga kraft date, ANTAGANDE/GRANSKNINGS/SAMRÅDSHANDLING). The `laga_kraft` and
  `adopted` dates are `YYYY-MM-DD` or null (#121): `plans.read_date` reads ISO, "5 mars 2010" (month names, full or
  abbreviated) and three numbers with `.` `/` or `-` (year first or last, month in the middle), and gives null for a
  date that does not exist, a year outside 1700 to now, digit-only dates and two-digit years; `corpus.check` errors on
  any other form (plans.jsonl built before #121 fails it until `corpus.plans` is re-run). Provisions = coded lines
  (e1, h1, f2, B, +0.0...) and measure sentences after "PLANBESTÄMMELSER" (looser on plankartor, stricter in
  planbeskrivningar), with law ref, topics (building_area, height, storeys, plot_size, no_building, ...) and numbers.
  Each is tied to its chunk for citation; `corpus.chunk` drops paragraphs repeated across the corpus (standard plan
  wording), so ~2 % fall back to a chunk of the same plankarta (`exact: false`). ~8.2k plans / 260 kommuner, ~1.4k
  with ~15.6k provisions. Which map area carries which code is not extracted (needs the vision model).
- `corpus.ocr` writes the job list (`data/corpus/ocr_jobs.jsonl`) by tier (`TIERS`, `ocr_tier`; a first page larger
  than A3 = a map; plan documents typed "other" count as plans: `PLAN_WORDS` / the current `doc_type` rules, e.g.
  Huddinge's "Bestämmelse0126k-7018", Kalix's "_PK" files), every page: 1 plan maps and provisions (~12.5 h, 5.4k
  PDFs), 2 plan texts (~16 h), 3 other planning types (~4 h), 4 studies attached to plans (~1 h), 5 other (~12 h), ~46 h
  in all (2026-10-24, 0.66 s per tile); `MAX_TIER = 5` (`--max-tier` stops earlier); short documents first within a
  tier; outputs of any PP-OCRv6 setting are kept once their cut lines are joined (`"text_from": "words"`), EasyOCR's
  are redone. Cut lines: a printed line crossing a tile edge is read cut in both tiles; until 2026-10-24 21:00 both
  were kept whole ("gäller bestämm iller bestämmelsen inom", 2x the repeated word pairs); now each tile gives the
  line's words of its core (each engine word carries its line number) and `join_cut_lines` glues a word cut by the
  edge ("byggnads" + "byggnadsarea"); the ~1.4k outputs from before are redone after the unread PDFs of their tier.
  GPU memory: DirectML keeps the buffers of every input shape it has run (recognition batch widths vary), so one
  process grew from ~3 to 7 GB of the 8 GB in 2 h, spilled into shared memory and read ~35 % fewer words per second;
  the worker exits after `RECYCLE_PAGES` (250) pages with `RECYCLE_EXIT` and `corpus.ocr` starts a fresh one (its
  skip test reads only the first bytes of each output), or sooner when the card's used memory (`nvidia-smi`, all
  processes) passes `RECYCLE_GPU_MB` (6.5 GB, after `RECYCLE_MIN_PAGES`): text pages took it to 7.4 GB within 250 pages. MuPDF refuses to decode a whole image over its size limit
  ("Overly large image": a 20674 x 19691 px scan of a 2.6 m Strömstad plankarta, 1 page of the 11k scans) and
  rendered the page blank; `render` then renders it in 2000 px strips. Speed (2026-10-24, same 24 first-night PDFs: 249 -> 152 s, -39 %, 4 % fewer words):
  detection input capped at 1280 px (`DET_SIDE`, `--det-side 0` = whole 2000 px tile: same words and labels on the
  benchmark, 139 vs 140 of 305); recognition cut to its 550 Latin characters (`latin_rec_model`, of 18,710: the
  multilingual model also reads Chinese...; output layer and metadata character list sliced, made once in
  `<venv>/fast/`: ~35x less copied to the CPU per batch, same or better accuracy); `speed_up_rapidocr` (detection
  pre-processing with `cv2.dnn.blobFromImage` instead of float64 numpy, word boxes one matrix product per line:
  -12.5 % on real plans, identical words). One process (`WORKERS = 1`, `--shard i/n` exists): on real plan pages two
  were 34 % slower in total (small benchmark crops had shown +28 %: measure on real pages).
  CUDA (`--cuda`, `backend/.venv-ocr-cuda` with onnxruntime-gpu 1.23 and torch's CUDA 12 / cuDNN 9 DLLs,
  `use_cuda_dlls`): cuDNN re-plans every convolution (~3 s) whenever an input shape changes, so `FixedShapes` pads
  inputs to a few fixed shapes, one session each; then no faster than DirectML (0.55 vs 0.51 s per tile) and its
  float16 models read nothing (overflow): DirectML stays the default and starts `corpus/ocr_engines.py --jobs` in `backend/.venv-ocr`
  (PP-OCRv6 medium on DirectML; text pages at 300 dpi, pages larger than A3 at 200, 40 pages max). Each
  `ocr/<pdf id>.json` holds `pages` (text in reading order, what `corpus.extract` uses) and `words` ([page, x0, y0, x1,
  y1, text, score] in PDF points of the unrotated page, like `get_text("words")`: `view_map_area` finds labels there on
  scans). Resumable (an output of the same engine is skipped). ~10.5k scanned PDFs / 44k pages at ~1.1 s per 2000 px
  tile = ~66 h of GPU (5-35 s per plankarta); then rerun `corpus.extract`, the PDF filter, `corpus.chunk`, `localrag.index`, `localrag.store`,
  `corpus.plans`. It needs the GPU memory the backend's store takes (vectors ~3.9 GB + model): run it with the app
  stopped. The child process gets no `PYTHONHOME` (the .venv interpreter sets it to its own 3.13 base: inherited,
  .venv-ocr's 3.12 loaded the 3.13 stdlib, "SRE module mismatch").

- The crawler parses HTML with the charset httpx found (lxml alone read pages without a declared charset as latin-1:
  "fÃ¶r" in titles and link texts, ~285 documents of Haninge, Göteborg, Sala, Tranås...); `corpus.extract` repairs titles
  crawled before (`common.repair_mojibake`). Their pages were also scored on garbled titles when crawled.
- The crawler honours robots.txt (`robots_parser`: Google's `*` / `$`, which urllib.robotparser ignores), 1 req/s per host,
  caps per kommun, resumes (a kommun whose manifest ends with `{"done": true}` and caps >= the requested ones is skipped).
  Pages are kept on topic keywords (`content_relevance`); links are followed on `link_relevance` (a negative word in a
  long link text, e.g. "... livsmedel" in Surahammar's home card, no longer hides an on-topic section) and from the home
  page also the site index (`_SITE_INDEX`: Webbkarta, A-Ö; Härryda builds its menus in JavaScript); pages at the last
  depth (4) still give their PDF links (all three fixed 2026-10-23, after a first full crawl that day: Härryda and
  Surahammar had 0 pages). A page about plans (`_PLAN_PAGE` in its path or title: a plan, a list of plans) at the last
  depth still gives the plan pages it links (`_PLAN_PAGE` in their path), one level further, and every PDF it links
  is taken unless `off_topic_pdf` ("Lagakraftbevis", "Protokollsutdrag", "1507-280-torsberg-139-mfl.pdf" have no plan
  word, some a negative one); elsewhere a plan word in the PDF's name or link text outweighs a negative word (both
  2026-10-25, from the coverage benchmark's causes; `PDF_LINKS_VERSION` 3). PDFs when linked from relevant pages, minus the obvious noise only
  (`off_topic_pdf` on file name + link text: annual reports, alcohol licences, estate notices... unless a plan word;
  each skipped link is recorded in the manifest as `{"type": "skipped_pdf", ...}`, which readers ignore). Everything
  else is judged by `corpus.pdf_filter` after extraction; `corpus.extract` has no topic test any more (until 2026-10-23
  a longer list, incl. avfall / kallelse / budget / förskol, dropped 407 PDFs there on the metadata title, one a
  planuppdrag decision whose template title was "Kallelse", and the crawler skipped 2,176 links unrecorded).
  Page text is `crawl.main_text`: trafilatura after removing cookie banners (class / id / label with cookie,
  consent, kakor, translate): until 2026-12-10 it kept "Kakor på uppsala.se" as the text of 134 Uppsala
  plan pages (and Hylte's), dropped as duplicates; `corpus.crawl --refetch-banners` fetches the stored banner pages
  again (2026-12-10: 188 of 238 in 24 kommuner, all 134 of Uppsala; the 50 others kept their text). Translation widgets go too (`translate` in the class: Danderyd's "Choose language in the dropdown
  below"); a widget is removed when it holds at most 2,000 characters or a quarter of the page (Danderyd's language
  list: 4.7k). The done line's `skipped.duplicate` counts pages and PDFs together, mostly PDFs: Hylte's 1,223 and
  Danderyd's 1,497 were identical PDFs, not lost pages (the `--force` crawl of 2026-12-11 kept 136 and 227 pages).
  A page with a negative word that names a plan's purpose (`_PLAN_SUBJECTS`: skola, förskola, idrott, omsorg...) is on
  topic when it also has a plan word (`_PLAN_PAGE`): until 2026-12-10 the plan pages of schools and sports grounds
  were dropped (crawl and `corpus.extract`; 81 stored Uppsala pages, 10 of its 85 plans from the 2020s), news and
  minutes about plans stay out.
  `corpus.crawl --revisit` re-reads only the pages that linked a kommun's PDFs, its stored pages and sitemaps, and
  adds the PDF links its manifest lacks, for manifests whose done line has `pdf_links` < `PDF_LINKS_VERSION`
  (bump it when the PDF link rules change): ~35k requests for the country instead of ~160k for `--force` (Norrtälje:
  314 vs 1,174 requests, 11 PDFs added, 7 of them plan investigations). One copy per `url_key` (http/https and www. variants) and per content hash (also deduplicated per kommun in
  `corpus.extract`). Caps (defaults): 1000 pages, 3000 PDFs, 40 MB per PDF, 15000 requests (2026-10-23; at 1000 PDFs /
  6000 requests 9 kommuner sat at the cap, at the older 30 PDFs 232 of 286). Göteborg (1480) answered nothing on the
  2026-10-23 crawl and keeps its old 30-PDF crawl. The manifest is written to
  `manifest.jsonl.part` and replaces `manifest.jsonl` at the end, unless the crawl got nothing (site down: the previous
  crawl stays); the done line records caps, `queue_left` and `skipped`. A page or PDF of the previous manifest that the
  new crawl does not find again is carried over while its file is on disk (`carried_entries`: `"carried": true`,
  `last_seen`, `url_status` = what its URL answers then, one request a second; `--no-check-carried` skips that; done
  line `carried_pages` / `carried_pdfs` / `carried_gone`): the crawl of 2026-12-10 lost >10 % of the PDFs of 21
  kommuner, Örebro's 350 items (its plan pages and PDFs answered 404, the plans moved to its map) and Södertälje's
  (its list stopped linking PDFs still online), and the coverage benchmark fell from 91 % to 77 % of the listed
  plans. `corpus.crawl --codes ... --carry-over-from DIR` carries into finished crawls from earlier manifests
  (`DIR/<code>.jsonl` or `DIR/<code>/manifest.jsonl`) without crawling. Extra start pages per kommun (a plan list
  the site's links do not reach) go in `corpus/crawl_seeds.json` (versioned; a seed's host becomes internal). `resolve_root` follows the home redirect (Ängelholm ->
  engelholm.se; 404 home -> host root; http -> https), `parse_sitemap` survives bad bytes (Luleå), the client uses the
  Windows certificate store (`truststore`, Högsby) and HTTP/2 (Malmö's HTTP/1.1 headers break h11), `.stockholm` hosts are
  one site (plans on vaxer.stockholm, permits on bygglov.stockholm). Karlskrona answers 403 to the crawler.
  Wikidata websites that are wrong are fixed in `municipalities.WEBSITE_FIXES` (Gällivare: gellivare.se no longer
  answers, gallivare.se). 11 crawled PDFs end without `%%EOF` (7 unreadable, e.g. Västerås "Ärende" plankartor):
  downloaded again on 2026-10-25, the kommun servers send the same cut file.
  The technical report (section 5.1, `report_technical.design_choices`) lists these choices with their effect: update it
  when a setting changes.
- `corpus.chunk` recognises a chapter only on its own line after a blank line, so wrapped references ("4 kap.
  miljöbalken") don't open chapters; also "10 Kap." (JB) and a bare "14 kap." before its title or its 1 § (FBL), and a
  heading wrapped onto two lines is not glued to the next one (before 2026-10-22: MB 4 kap., JB 7/10/11 kap., FBL 1/14 kap.,
  MPF 4 kap., PBF 7 kap. were filed under the previous chapter; the text and chunk ids did not change); lettered paragraphs (`6 a §`) are separate chunks; transitional provisions dropped.
  Chunk ids include a text hash (not the header): `localrag.index` keeps a digest of each embedded header + text
  (`dense/<model>/digests.json`) and re-embeds in place the chunks whose header changed.
  Scale (since the 2026-10-23 crawl, ~60k PDFs, ~8x the corpus before): `corpus.extract` and `corpus.chunk` write
  documents / chunks as they come (the lists took the 16 GB machine's memory); `localrag.index` reads chunks.jsonl
  twice from disk (count, then batches) and writes into `dense/<model>/vectors.npy` opened as a memmap that grows by
  steps (`VectorStore._reserve`; rows past `len(ids.json)` are unused room; ids.json is saved every 50k chunks, after
  the vectors, so an interrupted run resumes). Before, `np.vstack` + `np.save` of the whole matrix after every batch
  was quadratic. `corpus.plans` still holds the detaljplan texts in RAM (1-2 GB). `tests/test_index.py`.
- PDF relevance filter (`corpus/pdf_filter.py`, 2026-10-23; data in `data/corpus/pdf_filter/`): the big crawl also
  brings kommun administration (miljöbalk fees, HR policies, flag rules, meeting packs...). Rules on title / file name /
  link text (`KEEP` wins over `DROP`; `KEEP_HEAD` on the first page), then a logistic regression on arctic vectors of
  those fields + the first 700 chars (trained on the rule labels, cached vectors) keeps when p >= 0.85. **No PDF is
  dropped on a rule or the model alone** (the user's rule: losing a useful document is worse than keeping noise):
  proposed drops and uncertain PDFs go to MiMo Flash (`llm`, ~$0.0001 each, keeps in doubt), except the deterministic
  `SURE_DROP` words (`by: "sure-rule"`, only while the LLM has not answered and the first page has no `KEEP` word):
  the 21 DROP words the judges confirmed on >= 97 % of >= 15 judged PDFs (`agreement` prints the measure; 2026-10-25:
  sotning 130/132, skolskjuts 65/65, socialtjänst 55/55...; DROP as a whole only 2,499 of 3,250), so a rebuild
  without the paid `llm` step still drops those; the biggest uncertain ones
  were reviewed by hand (`corpus/pdf_review.jsonl`, versioned, wins over everything). `corpus.extract` skips the
  PDFs whose decision is `keep: false`; PDFs without a decision (new crawl) are kept until `features` + `classify`
  + `llm` + `classify` + `apply` (removes them from documents.jsonl without re-extracting). `llm --check-model N`
  measures the LLM's agreement with the model on a sample. Error that matters = useful documents dropped:
  `eval-sample` prints random drops (not the reviewed ones) to label in `corpus/pdf_filter_eval.jsonl` (versioned),
  `eval` gives the share per decision path with a Wilson interval (2026-10-23: 2/120, both Environmental Code fee
  schedules, which carry the enskilt avlopp permit fee: `taxa ... miljöbalk` moved from DROP to KEEP, 120 PDFs
  come back at the next classify). `tests/test_pdf_filter.py`.
- OCR benchmark (`corpus/ocr_bench.py` + `corpus/ocr_engines.py`, 2026-10-23): `sample` picks plan pages
  (synthetic = text-layer plankartor / planbeskrivningar rendered at 200 dpi and degraded like a scan, reference =
  the text layer with word boxes; real = old scans, crops transcribed by hand in `corpus/ocr_reference.jsonl`,
  versioned, words only), `crops` cuts the real crops, each engine runs from its own environment
  (`ocr_engines.py --engine easyocr|rapid-v6-small|rapid-v6-medium [--gpu]`, large pages in 2000 px tiles), `score`
  -> `data/eval/ocr-<date>.json`: words read (bag of words: a map has no reading order), within 1-2 edits, property
  labels (`\d+:\d+`; also counted when read with "." or ","), words at the right place (synthetic). PP-OCRv6 runs
  through RapidOCR (ONNX) in `backend/.venv-ocr` (gitignored) on **DirectML** (`onnxruntime-directml`; 0.75 s per
  2000 px tile with word boxes, 4.8 s on the CPU): `onnxruntime-gpu` failed on its recognition model (cuDNN errors
  with the CUDA 13 build, an illegal memory access in QuickGelu with the CUDA 12 one). Images in `data/ocr_bench/`.
  Results 2026-10-23 (real map crops / synthetic maps / synthetic text pages, words read exactly): EasyOCR (used
  before) 69 / 45 / 92 %, 0 of 13 property labels (the colon of "3:204" comes out as a point); PP-OCRv6 small
  84 / 49 / 89 %, 6 labels; **medium 87 / 52 / 93 %, 8 labels** (chosen). The synthetic maps' reference is noisy (CAD
  hatch glyphs, split words); words under 12 px are read 16 % of the time, and neither enlarging the image nor
  rendering the scans at 300 dpi helped on maps (300 dpi did help the typewritten page: 84 vs 73 %).
  Speed (2026-10-24, `ocr_engines.py --det-side N`, `-fp16` engines): float16 copies of the models (`fp16_models`,
  onnxconverter-common installed with --no-deps) are no faster on DirectML; detection ~40 % / recognition ~50 % of a
  tile's time; capping the detection input at 1280 px -25 % with no loss on synthetic maps, 960 px -36 % (-9 % of the
  labels), small -32 % (-14 % labels, -5 points on text pages), small + 1280 -50 %. A rented RTX 4090 (~$0.34/h) would
  do the whole backlog for a few dollars (not tried). `tests/test_ocr_bench.py`.
- Corpus snapshots: `CORPUS_DATA_DIR` (relative to `backend/`, default `data`) selects the directory holding
  `corpus/` + `index/`; benchmark results and evals stay in `data/agentic` / `data/eval` (`common.RESULTS_ROOT`).
  `data/small` = the 2026-10-22 corpus (7.8k PDFs, 349k chunks; for demos / the PoC): `CORPUS_DATA_DIR=data/small`
  in `.env` serves it. Its `corpus/raw` is a directory junction to `data/corpus/raw` (same PDFs), so
  `corpus.check --delete-orphan-pdfs` keeps the PDFs any snapshot's documents.jsonl references.

---

## Local Retrieval and the Hosted Corpus

- Managing the corpus from the app (#114): the corpus tables live in Postgres schema `corpus` (`PgStore` connects with
  `search_path=corpus,public`; `pg_store.load(..., schema=)` writes a given schema; at startup with
  `LOCAL_RAG_STORE=neon`, an older install's `public.corpus_*` tables and views move there, `move_public_corpus`).
  On the PC, `python -m localrag.export --model st-bge-m3 --url <local Postgres 17>` loads the disk store into schema
  `corpus_next` and writes `pyrmit-corpus-<built>.dump` (`pg_dump -Fc --compress=zstd:3 -n corpus_next`) and its
  `.manifest.json` (model, dim, chunks, kommuner, label schema version, database MB, sha256); `--pg-dump "docker exec -i
  <container> pg_dump"` when pg_dump 17 is not installed. An owner uploads both in the Database tab; the server
  restores beside the live corpus, validates (model and dim against `LOCAL_RAG_MODEL`, chunk count against the
  manifest, the columns `localrag.store.COLUMNS`, a chunk found by its own vector), then renames `corpus` ->
  `corpus_prev`, `corpus_next` -> `corpus` in one transaction (the old `corpus_prev` dropped). Any failure drops
  `corpus_next` and leaves the live corpus. Exactly one previous version; roll back = three renames. A download is a
  dump of schema `corpus`: restore it locally, `python -m localrag.export --from-schema corpus` to upload it again.
  Space: active + previous ~14 GB each for the national corpus, a third copy only during a restore (if it doesn't fit
  `CORPUS_DB_DISK_GB`, the previous version is dropped first and the history says so).

- Hosted demo for outside testers (2026-10-31, README "Try it without the data"): `LOCAL_RAG_STORE=neon` serves the
  corpus from Postgres (`localrag.pg_store.PgRetriever` / `PgStore`), no local data. Built from `data/demo`
  (`python -m corpus.snapshot --kommuner 0380 0115 0180`) = laws + Uppsala (plan layers, map pin) + Vallentuna
  (benchmark kommun, no plan layer) + Stockholm (thin: its plans are on vaxer.stockholm), 115,127 chunks, 2,635 plans;
  Uppsala is 81 % of it (6,658 documents, 63 % of its chunks in the 4,067 documents of its 2,177 plans:
  `place.plan_documents` fetched every plan in force). Embedded with **bge-m3** (`st-bge-m3`, ~60 chunks/s on the GPU,
  32 min) because arctic is not on OpenRouter and OpenRouter's `baai/bge-m3` gives the same vectors (cosine 0.99999 on
  the 18,440 chunks embedded both ways in October): testers set `LOCAL_RAG_MODEL=or-bge-m3` (queries through
  OpenRouter; `pg_store.same_vectors` checks the model against `corpus_meta`), no torch / sentence-transformers needed
  (checked from a clean venv with the README's install line). Eval on its 34 questions (`data/demo/eval-*.json`, kept
  out of `data/eval`, where `report_technical` would mix it into the October model table): dense-sv R@5 0.88 vs arctic
  0.87, R@1 0.63 vs 0.71; hybrid-sv-stem R@5 0.72 vs 0.77, R@10 0.88 vs 0.85. `python -m localrag.pg_store` loads the
  Neon branch `demo` (schema-only: no production users / chats; its URL is `CORPUS_DATABASE_URL` in `backend/.env`,
  same role and password as production): 665 MB of the free plan's 1 GB (chunks 596, OCR 33, stem frequencies 15, small files 7,
  places 6), ~17 min for the chunks from home (`--skip-chunks` redoes the rest). Serving: views `chunks` / `places`
  carry the disk store's columns and `PgStore.query` turns `?` into `%s` and LIKE into ILIKE, so `_DiskCorpus` and the
  Database view run their SQLite SQL unchanged (made portable: MIN() per document instead of a bare GROUP BY, LIKE
  instead of GLOB, `store.regexp()` = REGEXP or `~*` with `\b` -> `\y`); `DiskRetriever.search` takes its rankings from
  `_rankings`, which `PgRetriever` runs in SQL: dense `ORDER BY embedding <#> q` (exact, same top 8 as the disk store,
  0.05-0.09 s on laws / Vallentuna / Stockholm, 0.5 s on Uppsala's 93k chunks), BM25 approached by sum(IDF x
  ts_rank normalization 1) on the chunks holding a stem found in under 10 % of the chunks (`corpus_terms`; vs FTS5 on
  the 34 questions: top-10 overlap 0.80, 0.17 s mean / 2 s max; plain ts_rank 0.57). The agent's searches then share
  14-16 of 16 results with the disk store; read / law_section / plans / plan_rules / view_map_area give identical
  output. Small files the app reads from disk (gazetteer, plan registry, Uppsala's place snapshot) sit in
  `corpus_files` and `sync_files` writes the missing ones at startup (`main._open_corpus_database`, before serving: the
  map caches its manifests on the first request), never over a file it did not write (`data/neon_sync.json`); OCR
  outputs come per document through `pdf_files.remote_ocr`. PgStore reopens a connection Neon closed (compute
  suspended after 5 idle minutes). The free plan's 100 CU-h a month are shared with production. PDFs come from
  `corpus.pdf_files` (crawl folder, else downloaded from their URL into the cache: 8/8 plankartor and 4/4 cited
  passages worked without the crawl folder, 0.2-34 s the first time; the source viewer first asks `locate` with
  `download=false` and shows "Downloading the PDF from <host>…" when `needs_download`). A PDF whose site answered
  404 / 410 (`pdf_files.is_gone`, kept per URL for the process) comes back from `locate` as `type: "gone"`, and the
  viewer says "<host> no longer publishes this PDF" instead of opening the dead link (carried-over documents). The Pipeline view shows the
  national corpus's page from `data/agentic/pipeline-national.json` (versioned, ~100 KB) when there is no
  `check.json`, with a banner saying so; refresh it on the corpus machine after a rebuild with
  `python -m routers.pipeline --snapshot` (~2.5 min). The agent's prompt says which kommuner the corpus holds
  (`agent.kommun_scope`: the "all 290 kommuner" line of TOOLS_GUIDE is replaced when the corpus has documents of
  fewer than 250, from `CorpusTools.corpus_kommuner` = the store summary; before, the demo agent answered "290"), and
  `find_kommun` says "no documents in this corpus" for a kommun outside it. The statutes are the same in every
  corpus (national, data/small, demo: 15 laws, 3,651 sections; `corpus.snapshot` always keeps `kind == "law"`). Gotcha: `corpus.plans` gives two plan pages without PDFs and with the same name the same `plan_id` (260
  ids nationally; `plan_rules` gets the first). Gotcha: `pyproject.toml` keeps SQLAlchemy < 2.1 (uv.lock 2.0.46): 2.1 makes `postgresql://` use psycopg 3, which is
  not installed (a clean install failed on it). Testers install with `uv sync --extra corpus` (no torch). End to end
  (2026-11-01, fresh install, `stream_agent`, Kårsta komplementbostadshus question): 24 tool calls, none failed, 59 s,
  first answer text 50 s, $0.0085, 7 sources cited. Testers get a role created in SQL on the `demo` branch (a role
  made in the console joins `neon_superuser`: read / write on every table, and `neondb_owner` carries the production
  password): DML on users / accounts / sessions / chat_sessions / chat_messages + `chat_messages_id_seq`, SELECT on
  the corpus tables and views (checked with a NOLOGIN role in a rolled-back transaction: corpus writes, DROP and
  CREATE refused). `pg_store` drops and recreates the corpus tables: re-run the corpus GRANT after a reload. The
  project's developers get `backend/.env.demo` (the maintainer's `.env` + `LOCAL_RAG_STORE=neon`,
  `LOCAL_RAG_MODEL=or-bge-m3`, `CORPUS_DATABASE_URL`; DATABASE_URL stays the production branch; `.env.*` is
  gitignored, the repo is public) and save it as `backend/.env`. On this machine `.env` holds `CORPUS_DATABASE_URL`
  (unused in disk mode); to try the developers' setup, start the backend with `LOCAL_RAG_STORE=neon
  LOCAL_RAG_MODEL=or-bge-m3 CORPUS_DATA_DIR=data/neon-test` set in the shell (python-dotenv never overrides them).
- `LocalRetriever` searches two pools like the chat (laws / kommun documents). The kommun pool is filtered to the
  kommuner named in the question (`gazetteer.detect_kommuner`, fallback `CorpusPlaces` for places missing from
  Wikidata, e.g. "Veda"). Modes (`LOCAL_RAG_MODE`): dense (default), bm25 (Swedish stems + compound 5-grams),
  hybrid (RRF); optional cross-encoder reranker. Defaults (`localrag/service.py`) follow the eval: arctic-l-v2 on
  the Swedish query, no BM25 fusion, no reranker (neither beat dense-sv). On the national corpus (2026-10-24, same 45
  questions, `--allow-missing` counts passages a corpus lacks as misses; `hybrid-sv-stem` = the agent's search) recall@5
  drops 0.94 -> 0.88 (dense-sv) and 0.89 -> 0.83 (hybrid-sv-stem): the 4 kommuner of the questions have 3x more
  passages, no expected passage is missing, municipal recall@5 1.00 -> 0.92 (outranked, ranks 7-12), statutes
  unchanged (0.80). Technical report section 6 (`corpus_table`), Pipeline view. The app serves from the **disk store**
  (`localrag/store.py`, `LOCAL_RAG_STORE=disk` default): chunks + metadata in SQLite, BM25 = FTS5 over pre-stemmed
  text with filter tokens (`zzpoollaw`, `zzk<code>`) so pool/kommun filters are posting-list intersections, vectors
  float16 in a memmap copied block-wise to the GPU (dense search = GPU matmul, ~0.1 s). Rebuild it after
  `localrag.index` (and restart). RAM ~1.7 GB private, mostly torch + the embedding model. `LOCAL_RAG_STORE=memory`
  loads chunks.jsonl in RAM (LocalRetriever; needed for the compound analyzer / reranker; used by the evals). Kommun
  detection is the union of Wikidata names/localities and corpus places ("Veda" is a Wikidata locality in Härnösand
  but the corpus places it in Vallentuna). The backend preloads the store/tools at startup (`main.py`).
- In the chat, the local backend asks the rewrite call for an extra `SV:` line (Swedish search query, no extra
  LLM call) and emits a `local_query` pipeline event (Swedish query + kommun filter). Embedding or BM25 on the
  English query is much worse (Swedish corpus). The feasibility path (orchestrator) still uses pgvector.

---

## Agentic RAG (`CHAT_MODE=agent`)

**Off-topic answers (#102).** A question outside Swedish planning, building and land law (small talk, adjacent topics
the corpus lacks, unrelated questions) gets the fifth mode, `off_topic` (`agent.OFF_TOPIC`): `answer_ready` first, no
tools, no headings or citations, never a question card (`OFF_TOPIC_GUIDE`). Small talk and adjacent questions get a
short answer; an unrelated question gets a polite decline ("Det ligger utanför vad jag hjälper till med ..."). A rule question the
corpus does not cover gets no answer in substance, only who can answer it; a mixed question stays a planning answer.
The chat skips the claim check for an `off_topic` run, as for a question card.

**Question card (#91, narrowed in #99).** The agent answers whenever it can, laying out the routes where an unknown
fact decides (a size, height, use or number); it asks only when no useful answer is possible without the user: the
place of their own case when the answer turns wholly on it, what is to be built, or which kommun a place name means.
A specific question a general rule answers (windows, a pond) gets that rule, the detaljplan caveat and a pin offer. `ask_user` takes
1-3 `questions` (each `question` + 0-4 `options`, none for an open question) and `offer_pin`, and ends the run with
`AgentRun.questions`. The rule is `ASK_GUIDE` ("Answer first, ask only when you cannot answer"), appended to `MODES_GUIDE`; `ASK_LANGUAGE_REMINDER` follows
each turn's tool results so the card stays in the user's language. The chat saves the card as the `choices` pipeline
event `{questions, offer_pin}` (an open question too) and skips the claim check; `frontend/components/QuestionCard.tsx`
shows it with an "Other" field per question, one reply message for the whole card, locked once answered (old saved
`{options}` cards still read). Its "Pin it on the map" opens the map and waits for a pin: map clicks and "Pin here"
only move it, the top of the map's place sheet (`PlacePanel`'s `action`) names the place (its coordinates until it is looked up, or when the lookup fails) and
its Confirm (or Enter outside a text field) sends it as the answer; closing the map ends the wait, sending nothing
(#151). A message typed below an open card is sent with `answer_to_question`, so the agent
answers instead of asking again: such a run (`allow_ask=False`) gets `ANSWERED_GUIDE` in place of the asking rule `ASK_GUIDE`, since the rule alone
made it ask again in plain text.
Missing-info eval: `python -m agentic.bench --cases-file cases_missing_info.jsonl --explore-effort medium --repeats 2
--baseline <dev results>` (50 should-ask and 50 should-answer cases, 25 Swedish + 25 English each, asked as the chat
asks with nothing pinned): `grade_asked` judges whether a card asked for every `missing` fact, `follow_up` answers the
scripted `reply` and grades it, and `missing_info_summary` passes at 95% on each half with the should-answer key points
not below the baseline. Results of the merge run: `data/agentic/bench-20261112-153506-agent-medium-explore-medium-cases_missing_info-x-run6.json`
and the dev baseline `data/agentic/missing-info-baseline-dev-medium-20261112.json` (99% / 99%, key points 0.68 vs 0.71;
tuned on these same 100 cases, so a fresh set would show how well the rule generalises).

`agentic/agent.py` runs a Responses-API tool loop (default `openai/gpt-6-luna` via OpenRouter) with tools from
`agentic/tools.py` (`CorpusTools` over `_DiskCorpus` (SQLite) or `_MemoryCorpus`): `find_kommun`, `search` (hybrid
dense + BM25 "stem"), `grep`, `list_documents`, `read`, `law_section` ("PBL", "9 kap. 4 §"), `plans` / `plan_rules`
(plan registry from `data/corpus/plans.jsonl`, loaded on first use), `read_plan` (the documents the pinned place lists, in
reading order, whole or by heading, from the corpus only: ADR-0010; `PIN_GUIDE` says when), `view_map_area` (zoomed crop of a text-layer
plankarta around a printed label such as a property number "5:125", plus the codes printed in that area with their
meaning from the registry; search/word coordinates are unrotated, rendering uses `rect * page.rotation_matrix`),
`view_pdf_page` (whole page image sent to the model), `look_up_place` (an address or property the question names,
AID-129, ADR-0028: the map's search `place.geocode.search_places` and `place.profile.build_profile` of the match,
written out by `place.context.place_context(named=...)` as for a pin; matches in several kommuner are listed with their
kommun; a property designation goes to the pilot kommun's property register first (Nominatim knows none: it gave the district), and one only matched as an area is not_found (`PROPERTY_NUMBER`); a town, district or street (`AREA_KINDS`) gets no site data; the text also comes back as `ToolResult.place`,
collected in `AgentRun.places`, saved as the `places` pipeline event and counted as a source by the claim check of that
answer and of the chat's later answers, beside the pin's data), plus `answer_ready(mode)`: the agent classifies the question
(`MODES`: verdict / explain / propose / develop, described in `MODES_GUIDE`; the mode steers the search) and the final
answer uses the one shared format of `ANSWER_FORMAT` (a **Verdict:** line only when the user asks whether a project is
allowed; answer, key rules and constraints (with obstacles and ways for an idea, 2-4 named places for "where"), process
and next steps, questions for the user, uncertainties; a citation only on what its source states, advice in its own
sentence). It replaced the four mode formats after the Uppsala case study (claims backed +8 points [+3, +14] on 35
question pairs, key points unchanged); `AgentRun.mode` records the mode. TOOLS_GUIDE's method opens with a plan made before the first tool call (the mode, the facts the answer needs, where each one is; a result may add a call) and drops a search line after two searches for the same fact that give nothing usable, saying in the answer that the fact is missing; a follow-up keeps the mode its work note gives, and a form the user asks for (shorter, translated) wins over the answer format's headings (`ANSWER_FORMAT` Form rule) (AID-130). Latency is almost all model turns, so: exploration turns run at
`AGENT_EXPLORE_EFFORT` (default medium, chosen on the benchmark; low = fast mode), the tool calls of one turn run in parallel, the model calls `answer_ready` when
it has enough, and only the final answer runs at `AGENT_EFFORT` (default medium), **streamed** (`answer_delta`
events); `AGENT_MAX_STEPS` (default 10) forces the answer. `CorpusTools.warm_up()` loads the query embedding model
up front (else the first search takes ~30 s). Tool outputs tag chunks as `[c:<chunk_id>]`; the answer must cite them. A municipal chunk's line (search, grep) and read's first line also give its document's version, `stage <plan_stage>` and `fetched <day>` when the corpus has them (`CorpusTools._version`, AID-127), and `ANSWER_FORMAT`'s Versions rule says to use the newest source in force, name the version used and say when sources conflict.
In the chat, `agentic/service.py` runs it in a thread: tool calls stream as `tool_call`/`tool_result` SSE events,
each model turn and tool call is recorded for the inspector ("Explore (agent)" step), and the answer streams as
`response.output_text.delta` with citations numbered on the fly (`CitationNumberer`: one number per source label,
partial `c:` ids and open `[...]` groups held back until complete, repeats merged); the numbered source list
("- [n] label") is appended at the end and a `citations` pipeline event maps each n to its label and cited chunks.
Then the claim check (`agentic/claim_check.py`, `check_claims`, issue #82) runs, except on a question back to the user
or an off-topic answer. It uses the decision model Jev (`llm.ask_decision_model`, about half a second per call, one
retry on 429/5xx), not a chat model. A claim runs from a line's start (or the previous claim) to the end of the sentence
holding a citation group, so a citation after the full stop or mid-sentence backs the whole sentence. Each claim goes
to Jev with the full text of its cited chunks and the pinned place's registry data (the property, plans, protected
areas, riksintressen: the agent states site facts from it and cites the statute), as a yes/no question ("do sources
back what claim says?", backed from 0.5) plus a choice of the chunk sentence that states it (the supporting sentence).
The sentences without a citation go in one call, and only those Jev says state a rule, number, fee, deadline or legal
reference as fact, and the place data does not back, are flagged "uncited". All calls run on one shared pool of 16; a
call that fails or misses `CLAIM_CHECK_TIMEOUT_S` costs only its own claims. A cited id that cannot be read makes the
claim "uncited". Headings, table rows and text holding brackets are not judged. The answer is never rewritten. The
stream sends the `citations` event first (the chips work during the check), then "Checking the claims" (the message
stays `streaming`), then the verdicts as the `claim_check` pipeline event (`{status: checked | failed, claims}`,
ADR-0004). From "Checking the claims" on, the chat lets the next question be sent: the answer shows a discreet
shimmering line ("Checking the claims", in the page language) and its stream stays open beside the next answer's, each
stream writing to its own answer (#137, ADR-0026). An answer reopened while it is checked shows the same line, with
sending held back until it is finished. The chat leaves a flagged claim's text unmarked and puts a red flag after the sentence that lacks backing (the
claim's `unbacked` sentences, else the whole claim): its hover text says the sources may not back the claim, or that
it cites none, and tints the text it is about; a click opens the source panel with the claim, the reason and the
chunks the claim cites (`SourceViewer`'s `claim` prop, #138). One line under the answer counts the flagged claims. It says "The claims in this answer could not be checked.", in grey, when no call succeeded. A failed check is saved with
what running it again needs (`chat._failed_check`: the raw answer, the chunk ids read, the place data, the message id;
ADR-0027), and the grey line then carries a "Try again" button that asks `retry_claim_check` for the same check (#139);
a check that failed before that has no button.
Answers saved before the check show neither. Jev's wording was chosen on 380 claim-source pairs refereed by another
model (2026-11-12): 88 % agreement, against 86 % for the LLM judge it replaced.
The source panel a citation chip opens underlines, in each cited chunk, the supporting sentences of every claim that
cites it (`SourceViewer`'s `supporting` prop, ADR-0015, issue #84); an answer without a check result shows no underline.
The answer format asks for the law reference in the sentence and `[c:id]` right after the claim, never nested.
`read` also takes the id as printed (`c:<id>`, `[c:<id>]`, `doc pdf:...` / `doc:pdf:...`), a doc_id passed as chunk_id, without its `pdf:` / `page:`
prefix or reduced to its hash (`doc_ids_ending`) (before 2026-10-22, 1,845 benchmark reads failed on the `c:` prefix, 88 % never retried); `law_section` takes
abbreviations (MPF, MBF, LRL...), names without diacritics and '9:4' / '4a §' / '18 c § punkt 1', and points to the
SFS 2025:974 renumbering when a PBL 9 kap. number is missing, and ends with the sections of the same law the section refers to ("Refers to") and those that refer to it ("Referred to by": numbers, ranges like "4–6 §§", lists, "1--24 §§", "N kap. M §" from other chapters, and "detta kapitel" for every section of its chapter, those naming the section listed first; a run of references joined by a list word, stycke or punkt is one chain that keeps its chapter, and a chain followed by another law's name or "samma lag" is left out), from a per-law index built once (`CorpusTools._law_index`, AID-126), so the agent follows a rule's exceptions (the prompt's method asks it to before concluding); `grep` needs a kommun or scope='law' (a regex over every
kommun took 12-28 s) and filters on the index; an image (`view_map_area` / `view_pdf_page`) goes with the next model
call only, then is replaced by a note (`send_images_once` in `agent.py`; the agent is told to write down what it reads); `find_kommun` lists
the kommun named outright first ("Kårsta, Vallentuna": Örebro also has a Kårsta). Document filters (2026-10-24; dev
set on the 2026-10-22 corpus, `bench --label filters` vs `toolfix`, benchmark report 2.12: used in every answer, key
points +0.026 ± 0.015 per case (MiMo) / +0.065 ± 0.028 (Luna, 41 answers re-judged before the OpenRouter credits ran
out), 2.1 fewer tool calls, first token +3 s, 5 % of greps empty vs 1 %; kept; not measured on the national corpus):
`search`, `grep` and `list_documents` take `doc_types` (`tools.DOC_TYPES`; `parse_doc_types` accepts
a string, commas, "översiktsplan") and `title_contains`, applied before ranking (`DiskStore.pool_rowids` in SQL with a
kommun; without one a cached row mask, `local_mask`, ~2 s the first time; FTS joined on chunks; `LocalRetriever` masks);
a document filter leaves the statutes out of grep; `grep(output='documents')` groups the matches per document (most
first); `list_documents` pages by `offset` (max 100). `view_map_area` on a page without text layer, or with less than `SCAN_TEXT` (200) characters of it (a stamp or title on an old scan hid its OCR, AID-128), looks the label up
in the OCR words (`_ocr_words`, `_label_key`: "5.125" / "5,125" read for "5:125", several words in a row) and lists the
codes the OCR read in the area; not OCRed yet -> no_data. On a one-page map that does not print the label (not_found) and on a scan not OCRed yet (no_data) it returns the whole page as the image with its error (`_whole_page`, shared with `view_pdf_page`), which saves the view_pdf_page turn that followed; `PIN_GUIDE` puts the pinned plan's `read_plan` in the first turn with the other calls and skips it when an earlier answer's work note shows it read. Disk-store queries on kommun
chunks filter `kind IN LOCAL_KINDS` (page, pdf) so SQLite uses the (kind, kommun_code) index (`kind != 'law'` scanned
the table, ~0.7 s per query). Descriptions and behaviour (#153): each
description in `TOOL_SCHEMAS` says what the tool needs, what it gives back and what can be cited from it, where it
stops and how to get the rest. Its numbers and listed values are written from the constants the tool applies (`SNIPPET`,
`SEARCH_K` / `SEARCH_MAX_K`, `GREP_RESULTS` / `GREP_MAX_RESULTS`, `LIST_PAGE` / `LIST_MAX_PAGE`, `PLANS_PAGE` /
`PLANS_MAX_PAGE`, `PLAN_DOCUMENTS`, `READ_CHUNKS` / `READ_MAX_CHUNKS`, `READ_LIMIT`, `PLAN_READ_LIMIT`, `SCOPES`,
`GREP_OUTPUTS`, `PLAN_STATUSES`, `corpus.plans.TOPICS`), so the two cannot drift, and a test checks that a schema and
its function name the same parameters. `read` and `read_plan` end with the call that continues and never return less
than one chunk; `list_documents` and `plans` come in pages (`offset`, the next one on the first line); `search` and
`grep` have no next page and say how to narrow (grep's count stops at `_DiskCorpus.GREP_SCAN_LIMIT`, shown as "or
more"). A value outside a listed choice (scope, output, status, topic) is refused with the list, 'all' / 'any' meaning
no filter; a `kommun` the gazetteer does not know is refused by `search` too (it used to search every kommun), and a
statute search or grep ignores it. `plan_rules` tells a topic without provisions (`not_found`, with the plan's topics)
from a plan without provisions (`no_data`) and shows no tag for the ~2 % of provisions tied to no chunk;
`view_pdf_page` and `view_map_area` give the document's first chunk to cite; `find_kommun`, `list_documents` and
`plans` are lookups with nothing to cite. Every failure and every empty result says what to try; an empty search, grep
or listing keeps `error` empty (a normal answer for `agentic.health`), and `run_tool` never raises: an unknown tool
lists the tools, wrong arguments list the parameters. The chat's Process timeline reads the first line of a result
(`summarizeToolCall` and `TOOL_ERROR` in `Chat.tsx`): keep "N matching chunks", "N documents", "N of M plans",
"N provisions:" and the error prefixes when changing a message (a topic without provisions opens with the plan's
header, so that line does not show it as failed). Robustness: ids of 8-15 hex characters (the model sometimes truncates) resolve by unique prefix
(`CorpusTools.get_chunk` -> `ids_with_prefix`), unknown ids are dropped (no "?"), and groups are split on ";" (commas
only between ids, so "PBL 9 kap. 3 §, 4 §" stays whole). The frontend turns "[n]" / "[n; m]" into clickable chips
(`linkCitations` in `CitedMarkdown.tsx`; mixed or nested groups such as "[1; MB 7 kap. 15 § [2]]" become chips followed by the
reference in italics) that open
`components/SourceViewer.tsx`: the cited chunks, and the original document opened at the passage via
`routers/docs.py` (crawled PDF fetched as a blob with the auth header and shown in an iframe at
`#page=N&zoom=scale,left,top&navpanes=0`, passage highlighted; web pages and statutes opened in a new tab with a
`#:~:text=` fragment that Chrome scrolls to and highlights; scanned PDFs: page from the OCR text, no highlight).
The page is found by searching the chunk's 6-word phrases in the PDF (chunks store no page numbers).
The agent branch runs before the rewrite step and returns early. Its history is built on the server from the saved chat (`chat._agent_history`, AID-125): the newest messages before the question that fit in `HISTORY_CHARS` (40k characters, ~10k tokens, work notes included; the latest always; failed answers left out; when older ones are left out, `OLDER_MESSAGES` comes first so the agent says it cannot see them instead of denying them), each earlier answer in the form the agent wrote it, its `[n]` back to `[c:<id>]` from its `citations` event and the appended source list dropped (`service.cited_text`: shown as saved, a translation of it copied "[1]", which the server does not number: no chip, no sources, no claim check), followed by its work note (`service.work_note`, from its trace: mode (the `mode` pipeline event), pinned place, tool calls, `c:<id> = label (shown as [n])`), and the ids those notes name go to the agent as `known` (seen from the start), so a follow-up can cite an earlier answer's sources without calling its tools again; the client's `messages` only give the question. With a map pin (`request.place`, #37) the worker builds
the place profile (`get_place_profile` dependency), puts `place.context.place_context` before the question ("do not ask
where"; a different place the question names is looked up with `look_up_place` and answered for, asking only when it
finds several or none, AID-129; `NO_PIN_HINT` says the same without a pin) and emits a `place` pipeline event `{pin, profile}` (profile without
geometries); without a pin the question gets `NO_PIN_HINT`. The chat session's place is the latest `place` event of its
answers' traces (ADR-0004: no new columns on the shared tables); `Chat.tsx` restores the `PlaceChip` from it
(`placeFromHistory`) and keeps the pin and its label in separate state, so a label update never refetches the profile.
Gotcha: **PBL 9 kap. was renumbered by SFS 2025:974** (bygglov in/outside a detaljplan now 9 kap. 56/57 §, liten
avvikelse 60-61 §, förhandsbesked 74 §; some sections have a second version in force 2027-01-01). Rulings and the
model's memory use the old numbers (9:30, 9:31 b, 9:17), so the prompt tells the agent to find provisions by wording.
The reform also changed the exemptions (corpus text, checked 2026-10-25): komplementbyggnad / komplementbostadshus up to
30 m² inside a detaljplan (9 kap. 4 §) and 50 m² outside (5 §) need no bygglov and no anmälan any more (PBF 6 kap. 1 §
lists none), tillbyggnad up to 30 m² below the ridge needs no bygglov (10 §), fasadändring needs bygglov in a plan only
on buildings other than one- / two-dwelling houses facing a public place (15 § 3), and 34-37 § bring the bygglov back
(4.5 m from the boundary without the neighbours' consent, totalförsvar areas, protected values). References written
from memory get this wrong: check them against the law chunks.
Benchmark: `python -m agentic.bench` (14 feasibility cases in `agentic/cases.jsonl`: evidence recall, LLM-judge
key points, cost, latency, first-token time; RAG vs agent; `--cases-file cases_caselaw.jsonl --store disk` for cases
from any kommun on the full disk store) and `python -m agentic.grounding <results.json>` (claims supported by the
cited sources). Each agent answer is also put to the live claim check (`claim_support` in `bench.py`, the same
`check_claims` the chat runs): the row gets `claim_check`, `claims_checked`, `claims_supported` / `_unsupported` /
`_uncited` and `claim_support` (supported / checked), and the summary prints the shares over all claims
(`claim_support_summary`, also the "Claim support" column of the reports). It calls the decision model, so it needs
`OPENROUTER_API_KEY`; `--no-claim-check` skips it. The pin benchmark does the same with `python -m place.bench_answers
run --claim-check` (the pinned place's data counts as a source; `claim_support` per condition in its summary).
Uppsala case study (`agentic/uppsala_study.py`, the Benchmark tab "Uppsala case study"): `modes` runs
`agentic/cases_uppsala.jsonl` (12 Uppsala questions, three per mode; the four with a `pin` asked pinned and with the
address typed, as the chat builds them) graded by `grade_answer` (whose `place` argument shows the judge the pinned
place's data) and put to the claim check; `modes --single-format` is the ablation (mode guide and the four formats
replaced by one); `modes --variant <name> --set hosted` runs an answer format of `VARIANTS` (`live` = the agent's,
`modes` = the four old mode formats kept in `MODE_FORMATS`, `single`, `hybrid`, `hybrid-cite`, `hybrid-cite-v2` = what
went live, its headings in English only since #147) on the larger hosted dev set (`hosted_dev_cases`), and `summary` compares every variant with `modes` on the
questions both answered (`format_comparison`: paired difference with a bootstrap interval); `compare <files>` reruns the claim check of stored answers with `COMPARE_MODEL` (d1.3 ultra) and stores its verdicts per stretch
(`claim_compare`); `coverage` (free) measures Uppsala in the corpus database: plans in force of the plan layer with
linked documents / plankarta / text, by decade, and guidance topics by title; `summary --pins <place-answers file> [--locate <place-answers file of an address run with look_up_place>]`
writes `data/agentic/uppsala-study.json`, with the reading in `agentic/uppsala_findings.json` (hand-written: update it
after a new run). The study's runs check claims with the chat's live check (`CheckOptions` defaults, Jev; until 2026-12-15 they used
`liquid/d1.3-ultra`, now the comparison model). The run of 2026-12-15 on the three-kommun dump (`pyrmit-corpus-20261215T154927`, Uppsala / Stockholm /
Vallentuna, restored in a local Postgres and served with `LOCAL_RAG_STORE=neon`, `or-bge-m3`, as the deployed app;
main needs the unpooled Neon host for the hosted one: the pooler refuses the `search_path` option): see the tab; the
files are named in it. Its raw result files are gitignored (too big for a reviewable PR): only `uppsala-study.json` is
versioned.
The check itself is graded against a referee (Claude Opus 5.5 through OpenRouter, #125): `python -m agentic.claim_referee run --out <answers.json>` (paid, resumes) answers the 15 Uppsala place cases with a pin and with the address plus the 15 general questions of `agentic/referee_questions.json` (locked; tuning / validation split by case) and keeps every stretch with the check's verdict (`not_checked` when the check or its call failed; question cards only counted); `referee <answers.json> --out <reference.json>` shows the cost estimate before any call, retries an unreadable reply once (then `no_verdict`) and freezes the labels with the check's version (a hash of `claim_check.py`); `report <reference.json> --out <md>` gives the agreement per condition, form and split label, tuning and validation apart, with every disagreement; `recheck <reference.json> [--core] [--supported-at N] [--skip-hedges] [--per-sentence]` runs the check, with those changes switched on, on the saved answers and prints, for tuning and for validation, its agreement next to the frozen one and the share of the referee's "no" claims still flagged. Tuning the check (#126, ADR-0018 to 0021): the four changes are fields of `claim_check.CheckOptions` (`question` strict / core, `supported_at`, `skip_hedges`: a hedge gets the verdict `skipped` and is never flagged, `per_sentence`), whose defaults are the live check the chat runs. `tune <reference.json> --out <md>` (Jev calls) rechecks each of `TUNE_VARIANTS` alone and the kept ones together against the current check rechecked in the same run; a change is kept when validation agreement rises, the share of "no" claims still flagged does not fall and no validation stretch is unlabelled, and the report ends with what to make live. A change that cuts answers differently (`--per-sentence`) needs labels first: `prompts <reference.json> --per-sentence --out <folder>` writes one referee prompt per answer with unlabelled stretches (free, answered in a Claude session as `<n>.reply.txt`), `labels <reference.json> <folder>` reads the replies into the rows' `labels` map, never over a frozen label. Making the winner live is a manual step: change the `CheckOptions` defaults. The real `tune` run (2026-11-25, `reports/claim_check_tune.md`): no change clearly beat the current check, the defaults are unchanged. A measure to trust (#128, ADR-0022, ADR-0023): `second <reference.json>` has a second referee of another model family (GPT-6 Luna, `SECOND_REFEREE_MODEL`; cost shown first, resumes) label the same stretches, as `second` on each item and `second_referee` on the row, never over the first referee's labels. A stretch the two disagree on, on two levels ("yes" against "partly" / "no"; `needed` for an uncited sentence), is disputed (`standing`): left out of every agreement figure (`report`, `recheck`, `tune`, `measure`) and listed in the report; a reference without a second referee counts as before. `cases <reference.json> --out <cases.json>` (free) builds the known-answer cases from the claims both referees call supported: the claim untouched, with a number its source states changed to one no source states, and with its source swapped for a chunk only another case's answers cite (rows without place data only); the same reference always gives the same cases. `measure <reference.json> <cases.json> --out <md>` (Jev calls) checks the saved answers one at a time, as the chat does, and gives per split the agreement on the agreed stretches, the share of each kind of case the check gets right, the seconds per answer (median, max) and the mean number of Jev calls, with a table of the answers over `SLOW_SECONDS` (2 s). `ClaimCheck` carries `calls` and `seconds` for that; they stay out of the saved `claim_check` event. The real runs (2026-11-25, `reports/claim_check_measure.md`, cases in `data/agentic/referee-cases-20261125.json`): the second referee cost $0.07 and disputes 142 of 472 stretches (it is the stricter one: 73 claims "yes" -> "partly", 64 uncited sentences "not needed" -> "needed"); 263 cases (137 untouched, 36 number, 90 source). The current check on validation: 81% agreement on the 96 agreed stretches, 95% of the untouched claims passed, 87% of the number-changed and 100% of the source-swapped ones caught, 0.3 s per answer (median, max 0.5 s) with 6.6 Jev calls. A better check (#129, ADR-0024, ADR-0025): three more fields of `CheckOptions`; `each_sentence` is on since the real `improve` run, the other two are off. `each_sentence`: a claim of several sentences is judged sentence by sentence against the claim's own chunks, each sentence in a Jev call of its own (a second pool, `_SENTENCE_POOL`, so a claim's worker never waits on calls queued behind itself), asked also whether it states a fact; the claim is "unsupported" when a fact-stating sentence is not backed, and those sentences are its `unbacked`. `additions`: Jev is also asked, in the same call, whether the claim says something its sources do not state; backed only when it adds nothing. `levels`: a cited claim gets `level` full / partly / none; the verdict of a partly backed claim stays "unsupported", so everything that flags on the verdict flags it as before. `Claim.level` and `Claim.unbacked` are part of the saved `claim_check` event (with the live check: `level` None, `unbacked` the sentences not backed). `improve <reference.json> <cases.json> --out <md>` (Jev calls) measures the current check and each of `IMPROVE_VARIANTS` with `measure` in one run, then the winning ones together; a change wins (`wins`) when, on validation, both its agreement on the agreed stretches and its share of known-answer cases right (the three kinds together) are higher; the report ends with what to make live or why nothing won. `measure` now also lists the known-answer cases the check got wrong and the match on three levels. Making the winner live stays a manual change of the `CheckOptions` defaults. The real `improve` run (2026-11-26, `reports/claim_check_improve.md`, 2.6 min): `each_sentence` won and is now the `CheckOptions` default, so the chat runs it. On validation: agreement 81% -> 83% (80/96), known-answer cases right 95% -> 96% (74/77; number-changed caught 13 -> 14 of 15), still 0.4 s per answer (median, max 0.6 s) but 12.8 Jev calls instead of 6.6. A thin margin (2 stretches, 1 case), and on tuning the cases right fell 96% -> 95%. `additions` raised agreement most (89%) but flagged 5 of 37 untouched claims; `levels` changes no verdict and matched the referees' three levels on 76% (44/58). `IMPROVE_VARIANTS` now holds only `additions` and `levels`. What is behind the numbers: `python -m agentic.claim_audit recheck | audit | report <results.json>` (`recheck` puts
stored answers to the check again, `audit` has a model of another family label each claim's kind and form and say
whether its cited chunks back it, `report` writes `reports/claim_support_eval.md`: support with an interval, per kind
/ form / source / stretch length, the check against the auditor, the flagged claims, and what the numbers suggest;
hand-written findings go in `reports/claim_support_eval.findings.md`, which the report includes). Results in `data/agentic/`; report in `../pyrmit_doc/pyrmit_agentic_rag_report.md`.
Real-decision cases: `python -m corpus.caselaw` downloads MÖD precedents 2011- from lagen.nu (robots.txt allows the
case pages; 1 req/s, resumable) to `data/corpus/raw/caselaw/mod.jsonl` (headnote, keywords, statutes, full text,
`relevant` by topic); `python -m agentic.cases_from_caselaw` (one LLM call per ruling, spends credits) turns each into
a case (facts as question without the outcome, verdicts, key points) whose evidence labels are the longest run (>= 5
words) of the quoted statute wording found in the current law chunks (renumbering- and amendment-proof); remittals
that state the decisive test are kept as "unclear" cases, and cases with no current statute (old PBL) are kept with
no evidence label (scored on verdict + key points). Raw drafts are cached and appended one by one in
`data/corpus/raw/caselaw/case_drafts.jsonl` (rebuilding costs nothing; `--regenerate` pays again)
-> `agentic/cases_caselaw.jsonl`. The bench judge gets the text of the chunks the answer cites (a sourced fact is
not "unsupported" because the reference omits it); `--repeats N` reports per-repeat means, `--workers N` runs cases
in parallel; results are written after every case and `--resume <file>` completes an interrupted run.
Plankarta cases (`agentic/cases_from_plans.py`): the other benchmarks never need the map (2 map views in 576
answers), so this set asks about a specific property in a plan whose height / building-area rules differ by zone.
`candidates` (free) picks text-layer plankartor with >= 2 such coded rules and a property label whose surroundings
carry one (scales, legend / title-block areas and unconfirmed tract names filtered) and saves the crops in
`data/agentic/plan_cases/`; `label` (paid, vision, high effort, cached in `labels.jsonl`) reads the crop + code
meanings into a reference (applicable codes, values, a project whose feasibility depends on them) and keeps only
high-confidence ones -> `agentic/cases_plans.jsonl` (evidence = the plankarta `doc_id`; `localrag.eval.matches`
accepts `doc_id`). Check a sample of crops / labels by hand.
Tasks beyond the verdict (the product vision: also explain rules, propose projects, develop ideas): a case's `task`
(default "verdict") selects the judge prompt (`TASK_JUDGE_INSTRUCTIONS`) and the scores (`grade_answer`, shared by the
bench and the Benchmark view): `verdicts` are optional (`verdict_ok` null without them); propose cases carry `anchors`
(places the plans designate, scored by whole-word string match, `min_anchors` needed) and the judge lists the answer's
`proposals` (sourced or not); develop key points are prefixed "Obstacle:" / "Lever:" / "Ask:" (scored per kind); agent rows
get `mode` / `mode_ok`. Every row has `lang`, `language_ok` (answer in the case's language) and `quotes_ok` (Swedish quotes verbatim in the cited chunks). `agentic/cases_bilingual.jsonl` = the 24 cases of `cases.jsonl` + `cases_tasks.jsonl` in Swedish and English (`pair`, `lang`) plus 10 `hard` cases (mixed language, "ja" with `history`, other languages, a lone term), reported per language: `bench --cases-file cases_bilingual.jsonl` (bar: `language_ok` and `quotes_ok` >= 0.98 on sv and en, points within 0.05 and verdict_ok within 5 points between them). `agentic/cases_tasks.jsonl` = 10 hand-written seeds (Vallentuna, Norrtälje, Uppsala, Gotland,
verbatim evidence); `python -m agentic.cases_from_corpus` drafts more from corpus documents (guidance pages / ÖP growth
passages / rural + VA passages + statutes) with **MiMo v2.6 Flash** (another model family than the agent), keeps only
points whose quote is found verbatim (`longest_phrase`), drafts cached in `data/agentic/task_drafts.jsonl` ->
`agentic/cases_generated.jsonl`. `--judge-model xiaomi/mimo-v2.6-flash` grades with another family (rows store
`judge_model`); `python -m agentic.rejudge <results.json> --sample 50` re-grades stored answers and prints the
inter-judge agreement; `--leakage` (no LLM) prints each evidence group's rank in a plain search on the question (rank 1-3
= the question gives the answer away). Run embedding steps on the CPU with `CUDA_VISIBLE_DEVICES= EMBEDDING_RUNTIME=onnx`
(ONNX int8 ~0.9 GB instead of torch on the CPU; the disk store falls back to numpy). Tests: `tests/test_bench_tasks.py`.
`cases_from_corpus.REVIEW` = manual corrections of generated cases by id (drop / relabel points, replace propose
anchors), applied on every rebuild: re-review after `--regenerate` (ids change when sources change). On the last allowed
turn the agent is only offered `answer_ready` (`tool_choice=required`), so a run that hits `AGENT_MAX_STEPS` still picks
its mode (before: 5/12 propose runs ended without a mode). Reports: `report.MODES_RUN` (2026-10-19) splits the effort
matrix (older runs, verdict-only prompt) from the mode-prompt runs; `mode_rows` / `task_table` / `regression_table` /
`judge_agreement` feed benchmark-report sections 2.7-2.8 and technical-report section 7.9 (English bodies only;
`PROPOSE_FIX_RUN` separates the propose re-run). `llm.get_openai_client` sets `LLM_TIMEOUT_S` (default 180 s per
response / stream chunk) and 1 retry: the SDK default (600 s, 2 retries) could hold a worker 30 min.

Status of the benchmark-scope work (2026-10-21; numbers in the reports, `data/agentic/bench-2026101[9]*`,
`bench-20261021-*`, `rejudge-*.json`): second judge MiMo agrees with Luna (same verdict 57/60, kappa 0.89, key points
r = 0.90; Luna counts ~2x more unsupported claims); the mode prompt leaves the verdict sets unchanged (14 cases 0.77 ->
0.73 key points, MÖD 0.48 -> 0.49, verdict equal); on the new tasks the agent beats the RAG (key points explain 0.69 vs
0.63, propose 0.53 vs 0.41, develop 0.70 vs 0.47). The propose fix (2026-10-21: `MODES_GUIDE` propose = "the place is
not fixed", work from the ÖP growth passages; last turn forced to `answer_ready`) took mode recognition 0.42 -> 1.00,
key points 0.53 -> 0.62, places named 0.68 -> 0.88, but evidence seen 0.64 -> 0.51 and ~85 s per answer. The manual
review rescored stored rows of 6 generated cases without LLM (rows marked `rescored`). Reports regenerated and copied
to `reports/` on 2026-10-21.
Optimisation round (2026-10-21, benchmark report 2.9, ~$2.9): dev set = the 52 cases of `cases.jsonl` +
`cases_tasks.jsonl` + `cases_generated.jsonl`, `bench --label <name>` tags the result file (`-x-<name>.json`, kept out
of the older report tables; rows store `model`), MiMo Flash judge in the run, then `agentic.rejudge --judge-model
openai/gpt-6-luna` (a gain counts only if both judges see it). Benchmark fixes first: the judge gets every cited chunk
whole (`MAX_JUDGE_SOURCES, MAX_SOURCE_CHARS = 40, 3000`; before, 15 x 1500 cut the sources of a quarter of the answers,
inflating "unsupported"); verdict cases whose question also asks how / what it takes list `modes` (`bench.mode_ok`);
3 incidental reference points dropped in `REVIEW`. Results: per-mode recipes + a site-constraint grep checklist = no
gain, less evidence read (rejected); MiMo v2.6 Flash as the agent = +0.09 key points but ~5x the unsupported claims
(Luna judge), 2.3x slower, 2x cost (rejected); "Completeness" in `ANSWER_FORMAT` (replacing "prefer fewer,
well-sourced points": the agent left facts it had read out of the answer) = +0.03 / +0.05 key points (MiMo / Luna
judge), same latency and cost, unsupported +0.5 for Luna only (adopted, now the default). Not tried: Sol (~20x Luna)
and MiMo Pro. Lesson: exploration instructions do not move the scores; the answer writing does.
Bug round (2026-10-22, `bench --label toolfix`, dev set x 3 repeats, ~$1.6 + $0.2 Luna rejudge): before it, 57 % of the
agent answers lost a `read` (ids written `c:<id>`, 1,845 reads, 88 % never retried), MB 4 kap. and other chapters were
missing, kommun-filtered SQLite queries scanned the table and every image was re-sent each turn. After the fixes
(vs `x-v3`): failed reads 2.96 -> 0.32 per answer, answer time 55-71 s -> 33-45 s, first token 46-57 s -> 22-28 s,
unsupported claims (Luna judge) 1.96 -> 1.45, key points unchanged (MiMo 0.71 -> 0.71, Luna 0.72 -> 0.69). Answers
cite ~1 % of ids miscopied after their first characters: `tools.resolve_cited` maps them to the one shown chunk with the
longest common prefix (>= 8) in the chat numbering and in the judge's sources. Benchmark report section 2.10.
Verification (2026-10-22; technical report 7.10): the bugs above passed the tests and the benchmarks, so four free checks
look at real behaviour. (1) `python -m corpus.check` after every rebuild (sections crawl / documents / laws / index /
plans; exit 1 on an error; `data/corpus/check.json`: every line with its examples (`lines`, shown by the Pipeline
view), a summary (documents per kind:type and per kommun, plan status, documents per plan), compared with the previous
run per kommun; `--only` keeps the other sections of the previous file; `--delete-orphan-pdfs`: PDFs of earlier crawls
no manifest or snapshot references, 1,814 / 5.2 GB deleted on 2026-10-24, 70 % byte-identical copies of kept PDFs;
a WARN lists documents whose text names only other kommuner, "X kommun" / "X stad": 590 of 94k on 2026-10-23, mostly
joint administrations publishing the members' plans and forms on one site, Askersund -> Laxå / Lekeberg, Avesta ->
Fagersta / Norberg, Falun -> Borlänge, Vimmerby -> Hultsfred; they are filed under the site's kommun). It found: statute sections cut on a reference wrapped after "kap." ("enligt 6 kap." + "35 § 4 miljöbalken": PBL 5 kap.
11 a §, MBF 18 §, PBF 3 kap. 2 §; `chunk.rejoin` + sections only go forward in `law_chunks`), identical statute sections
dropped by the corpus-wide chunk dedup (JB 10 kap. 3 a §; law dedup key now includes the section, ids unchanged),
6.5k duplicate pages (Sitevision `?open.12_...`, `.printable`: `crawl._VIEW_PARAMS`, page hash in the crawler and in
`corpus.extract`), Sitevision "org.mozilla.javascript.Undefined@0" lines. (2) Tool health: `ToolResult.error`
(unknown_id / bad_args / not_found / no_data / exception; `run_tool` turns a tool exception into "exception" instead of
ending the run), recorded in the steps and the `tool_result` event; `agentic.health` prints failures per tool after
every bench run (thresholds `THRESHOLDS`); report section 2.10. (3) `python -m agentic.replay` (`--search N`: also times N stored searches; p50 / p95 / max per tool) replays every distinct
stored call (not search / images) on the current corpus: no exception, a read or law_section of something the corpus
has must succeed (`tests/test_replay.py`: 1,500 calls, skipped without the store); it found reads with "doc pdf:...",
a chunk id glued to a doc prefix, a valid doc_id next to a stale chunk_id, a chunk id as doc_id (all handled now).
(4) `python -m agentic.coverage sample|fetch|score`: the other benchmarks are built from the corpus and cannot see a
missing plan; this one fetches live the plans-in-force list of 29 sampled kommuner (`agentic/coverage_sources.jsonl`,
curated) and up to 20 plans each with their PDF links (`agentic/coverage_plans.jsonl`, versioned with its date), and
scores the share found in documents.jsonl by URL, or as a byte copy of a corpus PDF (`kept_copy`: `corpus.extract`
keeps one document per content, under the URL it met first). Reference fetched 2026-10-22: 202 plans in 13 measurable
kommuner. Before the national crawl 24 % of the plans with a PDF, 8 % of their PDFs; after it (2026-10-23; the OCR
makes PDFs readable but adds none) 78 % / 58 % (all PDFs of a plan: 53 %; 76 / 57 / 51 % by URL only). `score` also
records why each missing PDF is missing (`CAUSES`, `missing_cause`, from the kommun's manifest; benchmark report 2.11,
Pipeline view). On that corpus, of 339: 171 on plan pages never crawled while their list page was, one link past
`--max-depth` 4 (Haparanda 103 = 0 %, Norrtälje 59); 164 linked from a crawled page but not taken, because
`take_pdf_link` dropped a neutral-scored link without a `_PDF_HINTS` word and plan attachments are named after the
place or the step (Färgelanda's "1507-280-torsberg-139-mfl.pdf" on the list page, "Lagakraftbevis", "Undersökning om
betydande miljöpåverkan", "Protokollsutdrag": Kinda 100, Örebro 20, Härjedalen 17); 3 downloaded but neither kept nor
a copy; 1 a filter drop. A manifest records a page only when kept, so "never crawled" also covers a plan page fetched
but not kept. Both crawl causes are fixed (crawler rules above, 2026-10-25); re-crawling 10 of the 13 kommuner with
them downloaded 546 of their 560 listed PDFs (301 in the corpus before; Haparanda 0 -> 103 of 103, Färgelanda 2 -> 20,
Kinda 79 -> 178), to be scored after a rebuild. 16 kommuner unmeasurable: 11 of the 29 publish their
plans in force only in a map or search application (the corpus still has 2-157 plans each from their other pages,
not checked whether in force), 4 reach only 1-2 plans, Göteborg's list page was unreachable.
Leads (not done): a national `--force` crawl (the depth fix needs a full crawl; `--revisit` brings the plan-page PDFs
of `PDF_LINKS_VERSION` 3 with ~35k requests); for map-only kommuner, the kommun's plan
layers (WMS / WFS) or Lantmäteriet's digital plans (access and terms not checked), which also give address → plan;
a browser agent driving the map application, used as a crawler: once per map-only kommun (11 of the 29 sampled),
it lists the plans and their document links, which the crawler then downloads (a one-off cost per kommun, not per
question; at answer time it would be slow, costly and fragile).
Next: a check step on the draft answer (each claim against its cited chunk) to cut unsupported claims; expert review of a sample of generated cases; multi-turn cases (iterating on a project with the user); merge with
the localisation work of the other developer (agent `TOOLS_GUIDE` / `tools.py` are theirs, `ROLE` / `MODES_GUIDE` /
`ANSWER_FORMAT` / bench are ours; their localisation cases can be a `locate` task in the same case format).
`python -m agentic.report [--lang en|fr|both]` (default en: the project language is English) builds the PDF report in English
(`../pyrmit_doc/pyrmit_benchmark_report.pdf`) or French (`../pyrmit_doc/pyrmit_rapport_benchmark.pdf`) from the matrix result files (merged per configuration), via
headless Chrome/Edge, charts as inline SVG; `tr(fr, en)` / `fmt` / `money` follow the module-level `LANG`.
`python -m agentic.report_technical [--lang ...]` builds the detailed technical report (`pyrmit_rapport_technique.pdf` /
`pyrmit_technical_report.pdf`): Swedish planning context, data sources and freshness plan, pipeline with code refs,
retrieval eval (from `data/eval/*.json`), how each benchmark set is built (origin, source documents, who wrote the
reference, the 14 cases listed, example cases) and scored, with the judge prompts; figures read from the data.
Split: the technical report explains, the benchmark report gives conditions + results (overview RAG vs agent, one
table per set: 14 cases, MÖD, plankarta incl. ablations). `load_runs` keys result files by (set, systems, explore,
answer, ablation) from the file name (`FILE`: `-cases_caselaw` / `-cases_plans`, `-no-<tools>`); the conclusions text
is in `build_html` (`summary`, `reading`...), written from the numbers, so update it after new runs. Only the English
text was restructured (2026-10-17); the French bodies are the older layout. Both PDFs get a clickable outline
(`write_pdf`: Chrome `--generate-pdf-document-outline`, exact heading positions; `flatten_outline` drops the h1 entry
so sections are top level). The bench's RAG answer is streamed
(`run_rag` records `first_token_s`).
The key reports (benchmark, technical, hosting PDF + Markdown) are copied into `reports/` (versioned; the generators
write to `../pyrmit_doc/`, so copy them again after regenerating). `reports/pyrmit_architecture_report.html` (hand-written,
inline SVG diagrams: current system, target layers, needs and costs, pooling, data stores and releases, workflows,
worktrees) is the source of its PDF: render it with `agentic.report.write_pdf` and copy the PDF next to it.
`reports/pyrmit_status_deck.html` (hand-written 16:9 slides for newcomers: what was built, the embedding model local
vs through a gateway, what hosting needs, the options A OpenRouter + R2 / B all on Neon / C managed cloud, the
workflow, remaining tasks) prints
to `pyrmit_status_deck.pdf` with headless Chrome (`--print-to-pdf`, `@page` 1280 x 720 px); its numbers are copied
from the result files by hand, so update them with the data.
Gotcha (Windows): stopping a background shell does not kill its Python children; a "killed" benchmark can keep running
and spending credits. Check with `Get-CimInstance Win32_Process` and `Stop-Process`; for a chained `sh script.sh`, stop
the `sh.exe` first or it starts the next step. Claude Code reaps background shells when RAM runs low (16 GB machine):
run one benchmark process at a time (threads via `--workers` are fine); results are saved per answer, `--resume` /
rerunning `agentic.rejudge` continues. A run that sits a long time before its first case may be stuck at startup
(Hugging Face model check): the result file name is stamped when the cases start.

---

## Place Lookup (map pin, epic #31)

```
1. python -m place.fetch --kommun 0380  -> data/geo/0380/ (gitignored): kommun.geojson (OSM boundary), one GeoJSON per
   layer (Uppsala's plans / tillägg / områdesbestämmelser / pågående / användning from its ArcGIS service, Naturvårdsverket
   skyddade områden + Natura 2000 WFS, Boverket riksintressen) and manifest.json (fetch date, licence, count,
   "complete" = the plan layer holds every plan in force). ~10 s, 10k features (ADR-0002: snapshots, not per-pin calls)
   python -m place.plan_documents --kommun 0380  -> each plan's page (UrlDokument, 1,413 plans) and its PDFs into the
   crawl folder data/corpus/raw/web/0380/ + data/geo/0380/plan_pages.json (aktbeteckning -> page), 1 request/s. The
   entries go before the manifest's done line, which `corpus.crawl --revisit` needs last (until 2026-10-25 they were
   appended after it, so the revisit skipped Uppsala); a plan whose page a later `crawl --force` dropped from the
   manifest is recorded again. Run it after a crawl of 0380, not during (both rewrite the manifest). A registry
   kommun's snapshot works too (`--kommun 1880`, `--all` = every kommun whose snapshot has a plan layer): its `_plan`
   page is opened as above and its direct document links (`_plan.documents`, .pdf only) are downloaded even when the
   page is gone (Örebro's map links each plan's plankarta and planbeskrivning; its website's plan pages answered 404
   in December 2026); the plan's key is its aktbeteckning, else its page or first document
   python -m place.plan_layers [--kommun <code>]  -> data/geo/<code>/ for every kommun in place/plan_sources.json
   (the registry: 180 kommuner with an open ArcGIS or WFS plan layer, built from docs/research/kommun-planlager.csv by
   `python -m place.registry`, hand-edited for base patterns of bare file-name links and licences, ADR-0006): the
   boundary from Nominatim, the whole plan layer clipped to it (a shared server's other kommuner fall out), each
   feature with the raw attributes plus `_plan` {ref, name, date, type, page, documents, dropped_links} normalised at
   write time (ADR-0005: bare file names through the base pattern, HTML anchors unwrapped, UNC / drive / file: paths
   dropped and counted). A kommun that fails, returns no polygon or under half the survey's count (not for shared
   servers) gets no snapshot and a reason, and keeps its boundary; each row is merged into data/geo/plan_coverage.json
   as its kommun finishes and data/geo/plan_coverage.md has one line per kommun of every run so far
   python -m place.plan_links [--kommun <code>]  -> data/geo/<code>/plan_links.jsonl (ADR-0007): every plan polygon of
   every snapshot matched to the store's detaljplan documents (data/corpus/documents.jsonl, read once; missing =
   nothing written), three levels per polygon, first hit wins: link (polygon page / document link = document url;
   a pilot kommun also through plan_pages.json), akt (`normalise_akt`: kommun prefix dropped, "-" / "." as "/", so
   0380-P 2015/12 = P2015-12; found in the title, file name or first 3,000 characters of the same kommun's documents only), name (title = plan name, marked
   review). Unmatched polygons -> data/geo/plan_fetch_list.json by kommun ("no public link" when the links were
   internal paths); data/geo/plan_match_report.md counts levels, unmatched and the store's unclaimed share. The
   run of 2026-11-05 (the 146 of 180 registry kommuner fetched plus Uppsala, the local store only): 258 of 66,569 polygons, that store holds few detaljplan documents per kommun
   python -m place.plan_links --kommun 0380 --hosted  -> the same link table from the hosted corpus's PDFs (the store at
   CORPUS_DATABASE_URL), a polygon also hitting the documents of the registry plan with its page, and a document the
   registry places under a plan page not hit at the akt or name level (a mention); a pilot kommun's additions and area
   regulations are matched too. Writes data/geo/<code>/plan_text_report.md, not the national fetch list or report;
   unreachable = nothing written. The run of 2026-11-05 for Uppsala: 1,268 of 1,417 polygons have documents (1,247
   link, 21 akt; 1,234 of the 1,377 in the plans layer), 148 with a page outside the registry, 1 with no document
2. The chat's map panel (components/place/) -> GET /api/place/profile -> place.profile.build_profile:
   kommun from the snapshot boundaries (a plan-layer kommun: the plans at the point from `_plan`, property
   "not_covered", sections "not_covered", a note when no plan was found since the layer is not known to be complete;
   every plan row carries `document_ids` / `document_match` from the link table, [] / None before a match run, and
   `corpus_documents` (role, title, address, read from the corpus at the pin, at most 8 s; the corpus counts with `RETRIEVAL_BACKEND=local` or
   `CHAT_MODE=agent`, and `place.bench_answers` never caches a profile whose plans were not read) with `text_status`: read,
   none, or unavailable when the corpus cannot be reached, which also adds a note),
   the property live from Uppsala's layer 51 (place.live, cached per point),
   features that contain the pin or cover >= 2 % of the property, plans newest first matched to the corpus registry by
   name, "outside" detaljplan only with a complete plan layer (else "unknown"); the national layers by the same rule;
   ancient remains live from RAÄ (WMS GetFeatureInfo, buffer = half the image over a square whose inscribed circle
   covers the property, then filtered to it; 30 m around the pin without a property); strandskydd "not checked";
   section_status ok / unavailable / not_covered so "none" never hides "not checked"; place.permits.likely_permits by
   fixed rules (bygglov by detaljplan status, dispens per protected area with the register's dispens authority,
   Natura 2000 tillstånd, KML tillstånd per Fornlämning, riksintressen as considerations). No model calls (ADR-0003)
3. The map's search (GET /api/place/search -> place.geocode.search_places): a property designation ("Kvarngärdet 10:2",
   with or without the kommun) goes first to the pilot kommun's property register (layer 51, `register_properties`: a
   point inside the property), a street and number to the pilot kommun's own address register (Uppsala's layer 11, 56k belägenhetsadresser; "Kungsgatan 47" also finds 47A-E, the
   typed post town picks among equal names), anything else or no register hit to Nominatim (1 request/s)
```

Evaluation (2026-10-25, report `reports/place_eval_report.md`, built by `python -m place.report` from the result files
plus the hand-written `place/report_findings.md`):
- `python -m place.check_sources --n 300` (free): each snapshot layer against the provider's own point query (ArcGIS
  identify with tolerance 0, WFS Intersects filter) at seeded points + the draft facit places, and the profile time
  -> `data/agentic/place-sources-*.json`. Not a facit: it checks the copy, not the data.
- `python -m place.check_search --n 150 [--form typed|lower|no_letter]` (free, Nominatim at 1 req/s): register addresses
  searched as typed, scored on distance and same property -> `place-search-*.json`. Since the search uses the same
  register, the typed form alone grades the register against itself: the lower / no_letter forms test typing variants.
- `python -m place.bench_answers run --repeats 3 --workers 4` (paid, ~$0.008 per answer incl. the MiMo judge): the chat
  agent on `place/cases_answers.jsonl` (15 Uppsala places, references locked before the run) under the conditions pin /
  address / vague / conflict, the question built by `place.context.question_with_place` as in the chat; `rejudge
  <file> --judge-model openai/gpt-6-luna` adds the second judge -> `place-answers-*.json`. Since AID-129 a named place is
  looked up (`look_up_place`): asking is expected only in the vague condition, and the conflict judge expects an
  answer for the named place

Gotchas: Uppsala's streets are properties too (Dragarbrunn 1:2, Kronåsen 1:2), so a pin on a street gets that property and
every plan it crosses; ~5 % of Uppsala's register address points inside plans lie on such a street property.
Naturvårdsverket sends some polygons with a ring outside its shell (15 of 93 protected areas in Uppsala): `PlaceStore`
repairs invalid geometries with `make_valid` on load, else "contains the pin" is wrong (Gula stigen was missed).
Länsstyrelsernas strandskydd services answered 403 during a planned outage (22-27 Oct 2026); the durable source is NGP
Strandskydd (#32). RAÄ has no bulk download (ancient remains must be live). The corpus registry holds no Uppsala plan
provisions (61 plans, none with provisions), so a pinned Uppsala plan always says "provisions not indexed". The
totalförsvar "stoppområde för höga objekt" covers ~86 % of Uppsala's points and is listed on almost every card. OSM
lacks most Swedish house numbers: Nominatim found the house for 28 % of Uppsala's addresses (the rest: the street or
nothing), hence the register first. MapLibre 6 loads its worker from a file next to its own module, which bundlers move:
`PlaceMap.pointAtBundledWorker` emits it with `new URL(..., import.meta.url)`. A `.next` folder from before the repo
moved (KTHAIS -> Projekt) made Turbopack panic ("Next.js package not found"): delete `.next` after moving the repo.

---

## Debugging Principle

> If a bug occurs, you should always be able to answer:
> **"Is this a data/retrieval bug (backend) or a display/UX bug (frontend)?"**

- **Access gate**: 401 "Access password required" -> `backend/src/dev_access.py`, cookie settings, `frontend/lib/auth.ts`
- **Auth bugs**: 401 "Could not validate credentials" -> expired/missing JWT, `JWT_SECRET_KEY`, `backend/src/security.py`, `backend/src/dependencies.py`
- **Wrong answer style** (generic RAG vs feasibility verdict): check the translated query and `parse_query` output (logged in observations as `parsed_location` / `parsed_units`)
- **RAG quality bugs**: open the "Pipeline inspector" on the answer (rewritten query, route, retrieved chunks + distances), or try queries in the Database view's semantic search; also retrieval logs/Langfuse (source, chunk_index, distance, preview) -> `backend/src/agents/base.py`, chunk sizes, embeddings
- **Law chunk metadata**: `law_chunks.chapter` / `section` drift (e.g. PBL 4 kap. 21 § stored as chapter 7 or 13) and lettered sections (`31 b §`) are merged into neighbours -> `backend/src/chunking/chunk_laws.py`; don't filter on them
- **No retrieval at all**: `_embed` returns None on failure (e.g. missing key for `EMBEDDING_PROVIDER`) and retrieval silently returns nothing
- **Odd feasibility verdict**: rules in `Orchestrator._determine_feasibility`; non-numeric `max_units_allowed` ("varies") yields UNCERTAIN
- **Ingestion bugs**: `backend/src/chunking/ingest_pipeline.py`, `backend/src/db/push_db.py`, `DATABASE_URL`, `MISTRAL_API_KEY`
- **Frontend bugs**: UI not updating, session not switching, redirect loops -> `frontend/components/`, `frontend/lib/auth.ts`

---

---

## Maintenance

After every successful change, update the file that owns what changed: this file for routes, schema, commands, env vars and key files; `CONTEXT.md` for domain terms. Never edit a file in `docs/pcr/` outside a `/challenge-pcr` session.
