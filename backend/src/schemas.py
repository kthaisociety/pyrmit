from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, SecretStr


class UserTable(BaseModel):
    id: str
    name: str
    email: EmailStr
    email_verified: bool = False
    image: str | None = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class AccountTable(BaseModel):
    id: str
    account_id: str
    provider_id: str
    user_id: str
    access_token: str | None = None
    refresh_token: str | None = None
    id_token: str | None = None
    access_token_expires_at: datetime | None = None
    refresh_token_expires_at: datetime | None = None
    scope: str | None = None
    password: str | None = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class SessionTable(BaseModel):
    id: str
    expires_at: datetime
    token: str
    created_at: datetime
    updated_at: datetime
    ip_address: str | None = None
    user_agent: str | None = None
    user_id: str

    class Config:
        from_attributes = True


class DocumentChunk(BaseModel):
    id: str
    document_id: int | None = None
    document_name: str | None = None
    chunk_index: int | None = None
    content: str | None = None
    embedding: list[float] | None = None
    created_at: datetime | None = None

    class Config:
        from_attributes = True


class UserPublic(BaseModel):
    id: str
    name: str
    email: EmailStr
    role: Literal["owner", "developer", "user"] = "user"  # issue #112: the UI shows or hides admin features by it


class UserWithRole(UserPublic):
    """A row of the owners' user list (GET /api/users)."""
    from_owner_emails: bool = False  # an owner through OWNER_EMAILS: the UI can't demote them


class SetRoleRequest(BaseModel):
    role: Literal["owner", "developer", "user"]


class Token(BaseModel):
    access_token: str
    token_type: str


class SignUpRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)
    name: str = Field(min_length=2)


class SignInRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)


class UpdateProfileRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)


class ApiKeyStatus(BaseModel):
    """The user's own OpenRouter key (issue #108), as the browser sees it: never the key, only its last 4 characters."""
    enabled: bool  # API_KEY_ENCRYPTION_KEY is set: users can store a key
    has_key: bool  # False: the shared key pays
    last4: str | None = None


class SetApiKeyRequest(BaseModel):
    # SecretStr keeps the key out of reprs and logs; no length or pattern constraint here, since a 422 echoes the
    # input back: user_keys.normalise checks it and its error never contains the text
    api_key: SecretStr


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=8)
    new_password: str = Field(min_length=8)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str


class ChatSession(BaseModel):
    id: str
    user_id: str | None = None
    title: str | None = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class PlacePin(BaseModel):
    """The place pinned on the chat's map: the question is about it (place/, ADR-0004)."""
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    label: str | None = None  # e.g. "Uppsala Kungsängen 7:8", as the chip shows it


class ChatRequest(BaseModel):
    session_id: str | None = None
    messages: list[ChatMessage] = Field(default_factory=list)
    place: PlacePin | None = None
    answer_to_question: bool = False  # the message is the user's answer to the agent's question (a clicked option)
    # Answer the session's last question again (AID-79): `messages` ends with that question, which is not saved a second
    # time, and the new answer replaces the last one
    regenerate: bool = False


class MessageResponse(ChatMessage):
    id: int
    session_id: str | None = None
    created_at: datetime
    trace: list[dict] | None = None
    status: str | None = None
    rating: int | None = None

    class Config:
        from_attributes = True


class RatingRequest(BaseModel):
    """Thumbs up (1) or down (-1) on an answer; None clears the rating (AID-79)."""
    rating: Literal[1, -1] | None


class UpdateSessionRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ChunkIngestRequest(BaseModel):
    input_path: str = "output.md"
    output_path: str | None = "chunks.json"
    document_name: str = "kristineberg_detaljplan"
    document_id: int = 1
    max_chars: int = Field(default=1800, ge=200, le=8000)
    clear_existing_for_document: bool = True


class ChunkIngestResponse(BaseModel):
    inserted: int
    deleted: int
    document_name: str
    document_id: int
    output_path: str | None = None


class FolderIngestItem(BaseModel):
    source_file: str
    markdown_file: str
    document_name: str
    document_id: int
    inserted: int
    deleted: int


class FolderIngestRequest(BaseModel):
    data_dir: str = "src/chunking/data"
    markdown_output_dir: str = "data/ocr_markdown"
    max_chars: int = Field(default=1800, ge=200, le=8000)
    clear_existing_for_document: bool = True


class FolderIngestResponse(BaseModel):
    documents_processed: int
    total_inserted: int
    total_deleted: int
    items: list[FolderIngestItem]


# --- Agent / Analyze schemas ---

class AnalyzeRequest(BaseModel):
    query: str | None = None
    location: str | None = None
    project_type: str | None = None
    units: int | None = None
    language: Literal["sv", "en"] = "en"  # the analysis' text fields; no question text decides it here


class AnalyzeResponse(BaseModel):
    feasibility: str
    confidence: int
    summary: str
    law_findings: str
    case_findings: str
    requirements: list[str]
    timeline: str | int | None = None
    next_steps: list[str]


# --- Database browser schemas ---

ChunkTableName = Literal["law", "document"]
# "neon": pgvector tables; "local": the offline corpus served by localrag (data/corpus/chunks.jsonl)
ChunkStore = Literal["neon", "local"]


class TypeCount(BaseModel):
    doc_type: str
    documents: int
    chunks: int
    pdfs: int = 0
    pages: int = 0


class SourceCount(BaseModel):
    name: str
    count: int
    key: str | None = None            # value to filter on when it differs from the name (local corpus: kommun code)
    documents: int | None = None
    types: list[TypeCount] | None = None  # local corpus: documents per type within the kommun
    scanned: int | None = None  # local corpus: scanned PDFs read by the OCR (its outputs)


class ChunkTableOverview(BaseModel):
    total: int
    with_embedding: int
    sources: list[SourceCount]


class DbOverview(BaseModel):
    law: ChunkTableOverview
    document: ChunkTableOverview


class DbSource(BaseModel):
    name: str    # the Database view's button
    detail: str  # where the rows come from (database endpoint, store folder, model)


class DbSources(BaseModel):
    neon: DbSource   # the pgvector RAG tables (law_chunks / document_chunks) of DATABASE_URL
    local: DbSource  # the agent's corpus: disk store, corpus database (LOCAL_RAG_STORE=neon) or in memory


class ChunkRow(BaseModel):
    id: str
    source: str
    chunk_index: int | None = None
    chapter: str | None = None
    chapter_title: str | None = None
    section: str | None = None
    content: str
    has_embedding: bool
    created_at: datetime | None = None
    # Local corpus documents
    doc_id: str | None = None
    kind: str | None = None
    doc_type: str | None = None
    kommun: str | None = None
    url: str | None = None


class DocumentRow(BaseModel):
    doc_id: str
    title: str
    kind: str
    doc_type: str | None = None
    url: str | None = None
    chunks: int
    scanned: bool = False  # a scanned PDF whose text comes from the OCR


class DocumentPage(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[DocumentRow]


class ChunkPage(BaseModel):
    total: int | None  # None: not counted (text filter over the whole local corpus)
    has_more: bool | None = None
    offset: int
    limit: int
    items: list[ChunkRow]


class ChunkSearchRequest(BaseModel):
    query: str = Field(min_length=1)
    k: int = Field(default=5, ge=1, le=50)
    store: ChunkStore = "neon"


class ChunkSearchMatch(BaseModel):
    source: str
    chunk_index: int | None = None
    distance: float | None = None
    content: str
    # Local corpus: to open the original document (/api/docs/locate)
    chunk_id: str | None = None
    doc_id: str | None = None
    kind: str | None = None
    url: str | None = None


class ChunkSearchResponse(BaseModel):
    embedding_ok: bool
    kommuner: list[str] = []
    law: list[ChunkSearchMatch]
    document: list[ChunkSearchMatch]


# --- Search test schemas (Pipeline view, issue #124) ---

# The three ways each question is searched: the retriever's "dense", "bm25" and "hybrid"
SearchMode = Literal["semantic", "keyword", "hybrid"]
SearchQuestionKind = Literal["natural", "statute", "property", "plan"]


class SearchTestRequest(BaseModel):
    """What starts a search test run."""
    chunks: int = Field(default=40, ge=1, le=200)  # how many chunks to sample


class SearchTestScore(BaseModel):
    """How one mode did on the questions of one table row."""
    questions: int  # the row's questions this mode searched
    top1: float  # share of them found in the top 1, from 0 to 1
    top5: float
    top10: float
    heading: int | None = None  # statute rows only: how many had the section's heading chunk in the top 10


class SearchTestRow(BaseModel):
    """One line of the result table: a question kind, or one spelling of a reference kind."""
    kind: SearchQuestionKind
    spelling: str | None = None  # None: every question of the kind; else one way a reference is written
    questions: int
    modes: dict[SearchMode, SearchTestScore | None]  # None: the mode searched none of the row's questions


class SearchTestHit(BaseModel):
    """A chunk as a miss shows it."""
    chunk_id: str
    source: str  # the law and section, or the municipality and document title
    text: str


class SearchTestToken(BaseModel):
    """A keyword token of a question."""
    token: str
    searched: bool  # False: keyword search discards it


class SearchTestMiss(BaseModel):
    """A question whose chunk some mode did not find in its top 10."""
    question: str
    kind: SearchQuestionKind
    spelling: str | None = None
    chunk: SearchTestHit  # the sampled chunk
    ranks: dict[SearchMode, int | None]  # the modes that searched it; None: not in the top 10
    top: dict[SearchMode, list[SearchTestHit]]  # the first 3 results of each of those modes
    question_tokens: list[SearchTestToken]
    chunk_tokens: list[str]  # of the sampled chunk's title line and text


class SearchTestResult(BaseModel):
    """What a finished search test found."""
    rows: list[SearchTestRow]
    misses: list[SearchTestMiss]
    skipped: int  # sampled chunks the model wrote no question for
    without_embedding: int  # questions semantic and hybrid could not search


class SearchTestRun(BaseModel):
    """A search test run as the Pipeline view reads it, while it runs and afterwards."""
    status: Literal["running", "done", "failed"]
    chunks: int  # chunks asked for
    sampled: int = 0  # chunks drawn: 0 until drawn, fewer than asked when the corpus holds fewer
    chunks_done: int = 0  # sampled chunks finished: their questions searched, or the chunk skipped
    questions_done: int = 0  # questions searched in every mode
    message: str | None = None  # why the run failed, else None
    result: SearchTestResult | None = None  # once "done", else None
