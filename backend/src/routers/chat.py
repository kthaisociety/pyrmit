import json
import logging
import os
import queue
import re
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Generator

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from agents.base import OPENAI_CHAT_MODEL
from agents.document_agent import DocumentAgent
from agents.law_agent import LawAgent
from agents.orchestrator import Orchestrator
from agents.parsers import format_response, parse_query
from answer_language import LANGUAGE_RULE, REWRITE_LANGUAGE_INSTRUCTION, Language, split_language
from glossary import glossary_prompt
from db.database import SessionLocal, get_db
from dependencies import get_current_user
from agentic.agent import OFF_TOPIC
from agentic.claim_check import check_claims
from agentic.service import AgentStopped, agent_enabled
from agentic.trajectory import save_trajectory, trajectory_dir
from localrag.service import SWEDISH_QUERY_SUFFIX, local_backend_enabled, retrieve as local_retrieve, split_rewrite
from llm import (
    build_responses_input,
    chat_provider,
    get_response_output_text,
    openrouter_key,
    public_error,
    resolve_model_name,
)
import models
from observability import (
    create_chat_completion,
    get_openai_client,
    propagate_trace_attributes,
    reasoning_effort,
    start_observation,
)
from pipeline_trace import CallRecorder, recorded_chat_completion, response_usage
from place.context import compact_profile, place_context, question_with_place
import schemas
import user_keys

logger = logging.getLogger(__name__)

router = APIRouter()

# Statuses of an assistant message whose answer is still being generated (AID-79: "stopping" once a stop was asked)
GENERATING = ("streaming", "stopping")
# Answers being generated in this process, by message id: set asks the worker to stop (POST .../stop). A stop asked
# in another worker process reaches it through the message's "stopping" status, read at each save.
_stop_flags: dict[int, threading.Event] = {}

# A new chat's title (AID-122): first the start of its first question, then, after the first answer, a few words a
# small, cheap model writes in the question's language. TITLE_MODEL picks the model; a call that fails or answers
# nothing keeps the first title, and a chat the user renamed meanwhile keeps its name
DEFAULT_TITLE_MODEL = "xiaomi/mimo-v2.6-flash"
TITLE_TIMEOUT_S = 10.0  # the answer's stream stays open until the title is in
TITLE_MAX_CHARS = 60
TITLE_ANSWER_CHARS = 2000  # of the answer shown to the model
TITLE_PROMPT = ("Name this chat for a list of chats: a title of 3 to 5 words saying what it is about, in the language "
                "of the question. Reply with the title only, without quotes or a full stop.")


def first_title(question: str) -> str:
    """A new chat's title until it is named: the start of its first question."""
    return (question[:30] + "...") if len(question) > 30 else question


def summary_title(question: str, answer: str) -> str | None:
    """A few words naming the chat, from its first question and answer (AID-122); None when the model gives none."""
    client = get_openai_client().with_options(timeout=TITLE_TIMEOUT_S, max_retries=0)
    response = client.responses.create(
        model=resolve_model_name(os.getenv("TITLE_MODEL") or DEFAULT_TITLE_MODEL), instructions=TITLE_PROMPT,
        input=f"Question: {question}\n\nAnswer: {answer[:TITLE_ANSWER_CHARS]}", reasoning={"effort": "low"})
    title = re.sub(r"^(title|titel)\s*:\s*", "", " ".join(get_response_output_text(response).split()), flags=re.IGNORECASE)
    return title.strip().strip("\"'“”«»").rstrip(".").strip()[:TITLE_MAX_CHARS] or None


def _name_chat(db: Session, session_id: str, question: str, answer: str) -> str | None:
    """Replace a new chat's first title by its summary title; the title given, or None when the chat keeps its title
    (the model failed, or the user renamed the chat meanwhile). Never fails the answer."""
    try:
        title = summary_title(question, answer)
        if not title:
            return None
        named = db.query(models.ChatSession).filter(
            models.ChatSession.id == session_id, models.ChatSession.title == first_title(question)).update(
            {"title": title}, synchronize_session=False)
        db.commit()
        return title if named else None
    except Exception:
        logger.warning("Could not name chat %s", session_id, exc_info=True)
        db.rollback()
        return None


def get_place_profile():
    """The place-profile builder of a pinned question: lat, lon -> place.profile.build_profile (overridden in
    tests)."""
    from place.profile import build_profile

    return build_profile

def get_law_text():
    """The statute lookup of a pinned question's permits: (law, section) -> the section's text tagged [c:<chunk id>],
    or None; the agent's corpus tools, loaded on first use (overridden in tests)."""
    def law_text(law: str, section: str) -> str | None:
        from agentic.service import get_tools

        result = get_tools().law_section(law, section)
        return result.text if result.chunk_ids else None
    return law_text

# Chunks per pool (laws / documents) given to the answer model; the local eval reaches ~0.93 recall at 10
RAG_TOP_K = int(os.getenv("RAG_TOP_K", "10"))
SSE_HEARTBEAT_S = 10  # idle stream -> keep-alive comment, well under proxy idle timeouts


def _get_user_session(session_id: str, user_id: str, db: Session) -> models.ChatSession:
    session = db.query(models.ChatSession).filter(
        models.ChatSession.id == session_id,
        models.ChatSession.user_id == user_id,
    ).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


def _format_sources(sources: list[str], numbered: bool = False) -> str:
    """The source list appended to the answer; numbered ("- [1] label") when the answer cites [n]."""
    if not sources:
        return ""
    items = "\n".join(f"- [{i}] {s}" if numbered else f"- {s}" for i, s in enumerate(sources, start=1))
    return f"\n\n---\n**Sources**\n{items}"


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


def _makes_claims(run, asked: bool) -> bool:
    """Whether an agent run's reply makes claims to check: not a question card (`asked`), not an off-topic answer
    (mode OFF_TOPIC, unsourced by design), and not a run that is missing."""
    return not asked and run is not None and getattr(run, "mode", None) != OFF_TOPIC


def _check_claims(run, place: str | None = None) -> dict:
    """The claim check of an agent run's answer (agentic.claim_check.check_claims, issue #82): the data of its
    "claim_check" pipeline event. A cited id the agent shortened is resolved against the chunks it read; `place`, the
    pinned place's registry data the agent was given, counts as a source of the answer's facts about the site."""
    from agentic.service import get_tools
    from agentic.tools import resolve_cited

    tools = get_tools()

    def get_chunk(chunk_id: str) -> dict | None:
        return resolve_cited(tools.get_chunk, chunk_id, run.seen_chunks)

    return check_claims(run.answer, get_chunk, place).as_event()


def _save_trajectory(message_id: int, session_id: str, **record) -> None:
    """The answer's whole agent loop as a file, when AGENT_TRAJECTORY_DIR is set (AID-124); never fails the chat."""
    folder = trajectory_dir()
    if folder is None:
        return
    run = record.pop("run")
    try:
        save_trajectory(folder, session_id, message_id, {
            "message_id": message_id, "session_id": session_id, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            **record, "answer_raw": run.answer, "mode": run.mode, "llm_calls": run.llm_calls, "seconds": run.seconds,
            "first_token_s": run.first_token_s, "usage": run.usage, "steps": run.steps, "seen_chunks": run.seen_chunks,
            "cited_chunks": run.cited_chunks, "transcript": run.transcript})
    except Exception:  # a full disk or bad path must not lose the answer
        logger.warning("Could not save the trajectory of message %s", message_id, exc_info=True)


def _failed_check(run, place: str | None, message_id: int) -> dict:
    """The data of the "claim_check" event of a check that could not run (#139): {"status": "failed", "claims": [],
    "message_id": the answer's chat message, "retry": {"answer": the agent's raw answer, "seen_chunks": the chunk
    ids the agent read, "place": the place data it was given, or None}}. `retry` is what `retry_claim_check` needs to
    run the same check again; a check that ran carries neither key."""
    return {"status": "failed", "claims": [], "message_id": message_id,
            "retry": {"answer": run.answer, "seen_chunks": list(run.seen_chunks), "place": place}}


def _agent_output_for_trace(output: dict) -> dict:
    return {key: value for key, value in output.items() if key not in {"retrieval", "sources"}}


def _response_input_with_user_prompt(
        messages: list[schemas.ChatMessage],
        user_prompt: str,
) -> list[dict[str, str]]:
    response_input = build_responses_input(messages[:-1][-5:])
    response_input.append({"role": "user", "content": user_prompt})
    return response_input


def _rag_instructions() -> str:
    """The RAG answer's instructions: the answer follows the question's language (PCR-0006, ADR-0011)."""
    return ("You are a Swedish land law and urban planning expert. Answer based on the provided Swedish legal "
            f"sources.\n\n{LANGUAGE_RULE}\n\n{glossary_prompt()}\n\nUse markdown formatting for clarity.")


def _rag_user_prompt(context: str, question: str, search_query: str) -> str:
    """The RAG answer's last user turn: the user's question as written (it decides the answer language) and the
    standalone search query rewritten from it."""
    return (f"Based on these sources:\n\n{context}\n\nAnswer the user's question, as they wrote it, in Swedish if they "
            f"wrote Swedish and otherwise in English, whatever the language of the sources: {question}\n\n"
            f"(Standalone search query used for the sources: {search_query})")


_CLARIFYING_PROMPT: dict[str, str] = {
    "en": (
        "I need a bit more information to run a full feasibility analysis.\n\n"
        "Please provide:\n"
        "- **Location** — e.g. Södermalm, Vasastan, Kungsholmen\n"
        "- **Number of units** — e.g. 20 apartments\n\n"
        "Example: \"Can I build 20 apartments in Södermalm?\""
    ),
    "sv": (
        "Jag behöver lite mer information för att kunna göra en fullständig bedömning.\n\n"
        "Ange gärna:\n"
        "- **Plats** — t.ex. Södermalm, Vasastan, Kungsholmen\n"
        "- **Antal bostäder** — t.ex. 20 lägenheter\n\n"
        "Exempel: \"Kan jag bygga 20 lägenheter på Södermalm?\""
    ),
}


def _clarifying_prompt(language: Language) -> str:
    return _CLARIFYING_PROMPT[language]


@router.get("/sessions", response_model=list[schemas.ChatSession])
def get_sessions(db: Session = Depends(get_db), user: models.User = Depends(get_current_user)):
    return db.query(models.ChatSession).filter(models.ChatSession.user_id == user.id).order_by(
        models.ChatSession.updated_at.desc()).all()


@router.get("/sessions/{session_id}", response_model=list[schemas.MessageResponse])
def get_session_history(session_id: str, db: Session = Depends(get_db), user: models.User = Depends(get_current_user)):
    _get_user_session(session_id, user.id, db)
    return db.query(models.ChatMessage).filter(models.ChatMessage.session_id == session_id).order_by(
        models.ChatMessage.created_at, models.ChatMessage.id).all()


@router.delete("/sessions")
def delete_all_sessions(db: Session = Depends(get_db), user: models.User = Depends(get_current_user)):
    session_ids = [s.id for s in db.query(models.ChatSession.id).filter(models.ChatSession.user_id == user.id).all()]
    if session_ids:
        db.query(models.ChatMessage).filter(models.ChatMessage.session_id.in_(session_ids)).delete(
            synchronize_session=False)
        count = db.query(models.ChatSession).filter(models.ChatSession.id.in_(session_ids)).delete(
            synchronize_session=False)
        db.commit()
    else:
        count = 0
    return {"status": "deleted", "count": count}


@router.delete("/sessions/{session_id}")
def delete_session(session_id: str, db: Session = Depends(get_db), user: models.User = Depends(get_current_user)):
    session = _get_user_session(session_id, user.id, db)
    db.delete(session)
    db.commit()
    return {"status": "deleted"}


@router.patch("/sessions/{session_id}", response_model=schemas.ChatSession)
def update_session(session_id: str, request: schemas.UpdateSessionRequest, db: Session = Depends(get_db),
                   user: models.User = Depends(get_current_user)):
    session = _get_user_session(session_id, user.id, db)
    session.title = request.title
    db.commit()
    db.refresh(session)
    return session


@router.post("/chat", response_model=schemas.MessageResponse)
def chat(request: schemas.ChatRequest, db: Session = Depends(get_db), user: models.User = Depends(get_current_user)):
    """The answer in one response. Model calls run on the user's own OpenRouter key when they set one (#108)."""
    with openrouter_key(user_keys.key_for(db, user.id)):
        return _chat(request, db, user)


def _chat(request: schemas.ChatRequest, db: Session, user: models.User):
    if not request.messages:
        raise HTTPException(status_code=400, detail="No messages provided")

    client = get_openai_client()

    # Handle Session
    session_id = request.session_id or str(uuid.uuid4())

    with start_observation(
            "chat.request",
            input={
                "message_count": len(request.messages),
                "last_message": request.messages[-1].content,
            },
            metadata={"route": "/api/chat"},
    ) as chat_obs, propagate_trace_attributes(
        user_id=user.id,
        session_id=session_id,
        metadata={"route": "chat"},
    ):
        if not request.session_id:
            # Create new session with title from first message
            first_msg_content = request.messages[-1].content
            new_session = models.ChatSession(id=session_id, title=first_title(first_msg_content), user_id=user.id)
            db.add(new_session)
            db.commit()
            db.refresh(new_session)
        else:
            session = _get_user_session(session_id, user.id, db)
            session.updated_at = func.now()

        last_message = request.messages[-1]

        # Save user message
        user_message = models.ChatMessage(
            role=last_message.role,
            content=last_message.content,
            session_id=session_id,
        )
        db.add(user_message)
        db.commit()
        db.refresh(user_message)

        # Translate and contextualize user message based on chat history
        original_content = last_message.content

        if len(request.messages) > 1:
            # Build chat history for context (last 5 messages, excluding the current one)
            history_msgs = request.messages[:-1][-5:]
            history_str = "\n".join([f"{msg.role}: {msg.content}" for msg in history_msgs])

            context_prompt = f"""
Given the following conversation history and the latest user message, rewrite the latest user message into a standalone query in English. 
Ensure any location, number of units, or project type implicitly mentioned in the history is explicitly included in the standalone query.
If the latest message is a completely new topic or just greetings, simply translate it to English.
Return ONLY the standalone English query, without any prefix or explanation.

Conversation History:
{history_str}

Latest User Message: {original_content}"""
        else:
            context_prompt = f"Translate the following user message to English (return only the translation, no explanation): {original_content}"
        context_prompt = REWRITE_LANGUAGE_INSTRUCTION + "\n\n" + context_prompt

        language: Language = "en"
        try:
            translation_response = create_chat_completion(
                client,
                model=resolve_model_name(OPENAI_CHAT_MODEL),
                input=context_prompt,
                temperature=0,
                name="chat.query_translation",
            )
            translated_content, language = split_language(get_response_output_text(translation_response))
            translated_content = translated_content.strip() or original_content
        except Exception:
            logger.warning("Translation failed, using original content", exc_info=True)
            translated_content = original_content

        # Parse the (translated) user query for location, units, project_type
        parsed = parse_query(translated_content)
        location = parsed.get("location")
        units = parsed.get("units")
        project_type = parsed.get("project_type") or "residential"

        chat_obs.update(
            metadata={
                "translated_content": translated_content,
                "parsed_location": location,
                "parsed_units": units,
                "parsed_project_type": project_type,
            }
        )

        if not location or not units:
            logger.info("Missing location or units — falling back to general RAG")
            # General RAG fallback: answer using retrieved law + document chunks
            try:
                law_agent = LawAgent(db, client)
                document_agent = DocumentAgent(db, client)
                embedding = law_agent._embed(translated_content)

                law_debug_rows = law_agent._retrieve_debug_rows_from_embedding(embedding, k=RAG_TOP_K)
                doc_debug_rows = document_agent._retrieve_debug_rows_from_embedding(embedding, k=RAG_TOP_K)
                law_agent._log_retrieval(translated_content, law_debug_rows)
                document_agent._log_retrieval(translated_content, doc_debug_rows)

                law_results = law_agent._retrieve_with_meta_from_embedding(embedding, k=RAG_TOP_K)
                doc_results = document_agent._retrieve_with_meta_from_embedding(embedding, k=RAG_TOP_K)
                all_chunks = [c for c, _ in law_results] + [c for c, _ in doc_results]
                sources = list(dict.fromkeys(
                    [label for _, label in law_results] + [label for _, label in doc_results]
                ))

                with start_observation(
                        "chat.general_rag_retrieval",
                        metadata={
                            "query": translated_content,
                            "law_matches": [{key: value for key, value in row.items() if key != "content"} for row in
                                            law_debug_rows],
                            "document_matches": [{key: value for key, value in row.items() if key != "content"} for row
                                                 in doc_debug_rows],
                        },
                ):
                    pass

                if all_chunks:
                    context = "\n\n".join(
                        f"Source {i + 1}:\n{chunk}" for i, chunk in enumerate(all_chunks)
                    )

                    rag_response = create_chat_completion(
                        client,
                        model=resolve_model_name(OPENAI_CHAT_MODEL),
                        instructions=_rag_instructions(),
                        input=_response_input_with_user_prompt(
                            request.messages, _rag_user_prompt(context, original_content, translated_content),
                        ),
                        temperature=0,
                        name="chat.general_rag_answer",
                    )
                    ai_response_content = get_response_output_text(rag_response) + _format_sources(sources)
                else:
                    ai_response_content = _clarifying_prompt(language)
            except Exception as e:
                logger.error("General RAG failed", exc_info=True)
                raise HTTPException(status_code=500, detail=public_error(e))
        else:
            logger.info("Running multi-agent analysis: location=%s units=%s type=%s", location, units, project_type)
            # Run full multi-agent feasibility analysis
            try:
                law_agent = LawAgent(db, client)
                document_agent = DocumentAgent(db, client)
                orchestrator = Orchestrator(law_agent, document_agent)
                result = orchestrator.analyze(location, project_type, units, language=language)
                ai_response_content = format_response(result, language) + _format_sources(result.get("sources", []))
            except Exception as e:
                logger.error("Multi-agent analysis failed", exc_info=True)
                raise HTTPException(status_code=500, detail=public_error(e))

        # Save AI response
        ai_message = models.ChatMessage(
            role="assistant",
            content=ai_response_content,
            session_id=session_id
        )
        db.add(ai_message)
        db.commit()
        db.refresh(ai_message)

        chat_obs.update(output={"session_id": session_id})
        return ai_message


def missing_key_message() -> str:
    """Why the chat cannot answer when the model provider has no key: the user's to fix in Settings, or the server's."""
    if chat_provider() == "openrouter" and user_keys.enabled():
        return "No OpenRouter API key: add yours in Settings to chat."
    return "The server has no API key for the chat model: ask an owner to configure one."


@router.post("/chat/stream")
def chat_stream(
        request: schemas.ChatRequest,
        place_profile=Depends(get_place_profile),
        law_text=Depends(get_law_text),
        db: Session = Depends(get_db),
        user: models.User = Depends(get_current_user),
):
    """The chat's streamed answer (SSE). In the agent mode a pinned place (request.place) is the place the question
    is about: its place profile goes before the question (place.context.question_with_place) and is saved as the "place"
    pipeline event of the answer's trace, {"pin": {"lat", "lon", "label"}, "profile": compact_profile}, which is how
    the chat session keeps its place (ADR-0004). Without a pin the question gets place.context.NO_PIN_HINT.

    Claim check (issue #82): once the agent's answer has streamed, the stream says {"type": "thinking", "label":
    "Checking the claims"} and the decision model judges its claims (agentic.claim_check.check_claims, about a second);
    the message stays "streaming" until the check is done. The "citations" event comes before the check, so the
    citation chips open their sources while it runs. The answer is never rewritten. The verdicts are saved as
    the "claim_check" pipeline event, ClaimCheck.as_event(). A question back to the user (the agent's question card) and
    an off-topic answer (mode "off_topic", #102) are not checked and have no "claim_check" event.

    The model calls (the chat model with LLM_PROVIDER=openrouter, the claim check) run on the user's own OpenRouter key
    when they set one, else on the shared key (#108, llm.openrouter_key); so do the question embeddings."""
    if not request.messages:
        raise HTTPException(status_code=400, detail="No messages provided")

    # All setup done eagerly so HTTPException can still be raised before streaming
    user_key = user_keys.key_for(db, user.id)
    with openrouter_key(user_key):
        try:
            client = get_openai_client()
        except RuntimeError as e:  # no key for the model provider: a 500 here showed nothing in the chat
            raise HTTPException(status_code=400, detail=missing_key_message()) from e

    session_id = request.session_id
    is_new_session = not session_id
    last_message = request.messages[-1]
    if request.regenerate:
        if is_new_session:
            raise HTTPException(status_code=400, detail="Only an answer of a saved chat can be regenerated")
        _get_user_session(session_id, user.id, db)
        user_message = _replace_last_answer(session_id, last_message, db)
    if is_new_session:
        session_id = str(uuid.uuid4())
        first_msg_content = request.messages[-1].content
        new_session = models.ChatSession(id=session_id, title=first_title(first_msg_content), user_id=user.id)
        db.add(new_session)
        db.commit()
    else:
        session = _get_user_session(session_id, user.id, db)
        session.updated_at = func.now()
        db.commit()

    if not request.regenerate:
        user_message = models.ChatMessage(role=last_message.role, content=last_message.content, session_id=session_id)
        db.add(user_message)
        db.commit()
    # The answer is in the history from the start: it is filled while generating, even if the user leaves
    assistant_message = models.ChatMessage(role="assistant", content="", session_id=session_id, status="streaming")
    db.add(assistant_message)
    db.commit()
    assistant_id = assistant_message.id
    user_message_id = user_message.id

    # Capture for use inside generator
    messages_snapshot = list(request.messages)
    history, known, earlier_places = (_agent_history(session_id, user_message_id, db) if agent_enabled()
                                      else ([], [], []))
    original_content = last_message.content
    pinned = request.place

    def generate(db: Session) -> Generator[str, None, None]:
        with start_observation(
                "chat.stream",
                input={"last_message": original_content},
                metadata={"stream": True}
        ) as stream_obs, propagate_trace_attributes(
            user_id=user.id,
            session_id=session_id,
        ):
            accumulated = ""
            # Pipeline inspector: every event is streamed live and saved with the answer
            recorder = CallRecorder()
            trace: list[dict] = []

            def emit(stage: str, **data) -> str:
                event = {"stage": stage, "data": data}
                trace.append(event)
                return _sse({"type": "pipeline", **event})

            def emit_calls() -> Generator[str, None, None]:
                for call in recorder.drain():
                    yield emit("call", **call)

            yield ": connected\n\n"

            if is_new_session:
                yield _sse({"type": "session_id", "session_id": session_id})
            # The saved messages' ids: the chat stops and rates the answer by its id (AID-79)
            yield _sse({"type": "message_ids", "user_message_id": user_message_id, "assistant_message_id": assistant_id})

            try:
                if agent_enabled():
                    # ── Agentic path: the model explores the local corpus with tools ──
                    from agentic.service import stream_agent

                    yield _sse({"type": "thinking", "label": "Exploring the documents"})
                    yield emit("intent", location=None, units=None, project_type=None, route="agent")

                    def record(**call):
                        recorder.record(**call)

                    answered = request.answer_to_question
                    question = question_with_place(original_content, None, answered=answered)
                    place = None
                    if pinned:
                        yield _sse({"type": "thinking", "label": "Looking up the pinned place"})
                        profile = place_profile(pinned.lat, pinned.lon)
                        yield emit("place", pin=pinned.model_dump(), profile=compact_profile(profile))
                        question = question_with_place(original_content, profile, law_text, answered=answered)
                        place = place_context(profile)

                    outcome = yield from stream_agent(question, history, record, _sse,
                                                      flush=lambda: list(emit_calls()), allow_ask=not answered,
                                                      stop=stop, known=known, words=original_content)
                    yield from emit_calls()
                    yield emit("retrieval", agent="law", query=original_content, embedding_ok=True,
                               matches=outcome["law_rows"])
                    yield emit("retrieval", agent="document", query=original_content, embedding_ok=True,
                               matches=outcome["local_rows"])
                    # The answer itself was streamed by stream_agent; append the numbered source list
                    # The agent asked instead of answering: its question card, also for open questions (no options)
                    asked = bool(outcome.get("questions") or outcome.get("offer_pin"))
                    if asked:
                        yield emit("choices", questions=outcome.get("questions") or [],
                                   offer_pin=bool(outcome.get("offer_pin")))
                    suffix = _format_sources(outcome["sources"], numbered=True)
                    accumulated = outcome["answer"] + suffix
                    yield _sse({"type": "response.output_text.delta", "delta": suffix})
                    yield emit("citations", items=outcome["citations"])
                    run = outcome.get("run")
                    if getattr(run, "mode", None):  # named by this answer's work note in later follow-ups
                        yield emit("mode", mode=run.mode)
                    if getattr(run, "places", None):  # backs a follow-up's site facts about them (AID-129)
                        yield emit("places", places=run.places)
                    check = None
                    if _makes_claims(run, asked):
                        yield _sse({"type": "thinking", "label": "Checking the claims"})
                        # The pin's data and that of the places looked up, in this answer or an earlier one of the
                        # chat (AID-129), back site facts
                        looked_up = dict.fromkeys([*(getattr(run, "places", None) or []), *earlier_places])
                        known_places = "\n\n".join(filter(None, [place, *looked_up]))
                        check = _check_claims(run, known_places or None)
                        if check["status"] == "failed":  # kept with what a retry needs (#139)
                            check = _failed_check(run, known_places or None, assistant_id)
                        yield emit("claim_check", **check)
                    _save_trajectory(assistant_id, session_id, run=run, user_message=original_content,
                                     answer_to_question=answered, pin=pinned.model_dump() if pinned else None,
                                     question_sent=question, history=history, answer=accumulated,
                                     citations=outcome["citations"], questions=outcome.get("questions") or [],
                                     claim_check=check)
                    yield _sse({"type": "response.completed"})
                    yield _sse({"type": "done", "session_id": session_id})
                    return

                # ── Step 1: translate / contextualize ──────────────────────────
                yield _sse({"type": "thinking", "label": "Understanding your question"})

                if len(messages_snapshot) > 1:
                    history_msgs = messages_snapshot[:-1][-5:]
                    history_str = "\n".join(f"{m.role}: {m.content}" for m in history_msgs)
                    context_prompt = (
                        "Given the following conversation history and the latest user message, "
                        "rewrite the latest user message into a standalone query in English. "
                        "Ensure any location, number of units, or project type implicitly mentioned "
                        "in the history is explicitly included in the standalone query. "
                        "If the latest message is a completely new topic or just greetings, simply translate it. "
                        "Return ONLY the standalone English query, no prefix or explanation.\n\n"
                        f"Conversation History:\n{history_str}\n\n"
                        f"Latest User Message: {original_content}"
                    )
                else:
                    context_prompt = (
                        f"Translate the following user message to English "
                        f"(return only the translation, no explanation): {original_content}"
                    )

                context_prompt = REWRITE_LANGUAGE_INSTRUCTION + "\n\n" + context_prompt
                language: Language = "en"
                query_sv = None
                if local_backend_enabled():
                    # The local corpus is Swedish: get the Swedish search query from the same call
                    context_prompt += "\n\n" + SWEDISH_QUERY_SUFFIX
                try:
                    tr = recorded_chat_completion(
                        recorder,
                        client,
                        name="Query rewrite / translation",
                        model=resolve_model_name(OPENAI_CHAT_MODEL),
                        input=context_prompt,
                        temperature=0,
                    )
                    translated, language = split_language(get_response_output_text(tr))
                    translated = translated.strip() or original_content
                    if local_backend_enabled():
                        translated, query_sv = split_rewrite(translated, original_content)
                except Exception:
                    logger.warning("Translation failed, using original", exc_info=True)
                    translated = original_content

                yield from emit_calls()
                yield emit(
                    "translation",
                    original=original_content,
                    translated=translated,
                    used_history=len(messages_snapshot) > 1,
                )

                # ── Step 2: parse intent ───────────────────────────────────────
                yield _sse({"type": "thinking", "label": "Parsing intent"})
                parsed = parse_query(translated)
                location = parsed.get("location")
                units = parsed.get("units")
                project_type = parsed.get("project_type") or "residential"

                stream_obs.update(metadata={"location": location, "units": units, "translated": translated})
                yield emit(
                    "intent",
                    location=location,
                    units=units,
                    project_type=project_type,
                    route="feasibility" if location and units else "general_rag",
                )

                if not location or not units:
                    # ── General RAG path ───────────────────────────────────────
                    law_agent = LawAgent(db, client, recorder)
                    document_agent = DocumentAgent(db, client, recorder)
                    if local_backend_enabled():
                        # Local corpus: BM25 and the dense model use the Swedish query (see localrag/eval.py)
                        yield _sse({"type": "tool_call", "name": "retrieve_local_corpus", "input": f"k={RAG_TOP_K}"})
                        law_debug_rows, doc_debug_rows, kommuner = local_retrieve(translated, query_sv, k=RAG_TOP_K,
                                                                                  recorder=recorder)
                        embedding_ok = True
                        from localrag.gazetteer import kommun_label  # local deps only when the local backend is on

                        yield emit("local_query", query_sv=query_sv, kommuner=[kommun_label(code) for code in kommuner])
                    else:
                        yield _sse({"type": "tool_call", "name": "embed_query", "input": translated})
                        embedding = law_agent._embed(translated)
                        embedding_ok = embedding is not None
                        yield _sse({"type": "tool_result", "name": "embed_query",
                                    "result": "Embedding computed" if embedding_ok else "Embedding failed"})

                        yield _sse({"type": "tool_call", "name": "retrieve_law_chunks", "input": f"k={RAG_TOP_K}"})
                        law_debug_rows = law_agent._retrieve_debug_rows_from_embedding(embedding, k=RAG_TOP_K)
                        doc_debug_rows = document_agent._retrieve_debug_rows_from_embedding(embedding, k=RAG_TOP_K)

                    law_agent._log_retrieval(translated, law_debug_rows)
                    document_agent._log_retrieval(translated, doc_debug_rows)

                    with start_observation(
                            "law_agent.retrieval",
                            input={"query": translated},
                            metadata={
                                "matches": [
                                    {key: value for key, value in row.items() if key != "content"} for row in
                                    law_debug_rows
                                ],
                            },
                    ):
                        pass

                    with start_observation(
                            "document_agent.retrieval",
                            input={"query": translated},
                            metadata={
                                "matches": [
                                    {key: value for key, value in row.items() if key != "content"} for row in
                                    doc_debug_rows
                                ],
                            },
                    ):
                        pass

                    law_results = [(row["content"], row["source"]) for row in law_debug_rows]
                    yield _sse(
                        {"type": "tool_result", "name": "retrieve_law_chunks", "result": f"{len(law_results)} chunks"})

                    yield _sse({"type": "tool_call", "name": "retrieve_document_chunks", "input": f"k={RAG_TOP_K}"})
                    doc_results = [(row["content"], row["source"]) for row in doc_debug_rows]
                    yield _sse({"type": "tool_result", "name": "retrieve_document_chunks",
                                "result": f"{len(doc_results)} chunks"})

                    all_chunks = [c for c, _ in law_results] + [c for c, _ in doc_results]
                    sources = list(dict.fromkeys(
                        [label for _, label in law_results] + [label for _, label in doc_results]
                    ))

                    yield from emit_calls()
                    yield emit(
                        "retrieval",
                        agent="law",
                        query=translated,
                        embedding_ok=embedding_ok,
                        matches=law_agent._trace_rows(law_debug_rows),
                    )
                    yield emit(
                        "retrieval",
                        agent="document",
                        query=translated,
                        embedding_ok=embedding_ok,
                        matches=document_agent._trace_rows(doc_debug_rows),
                    )

                    with start_observation(
                            "chat.general_rag_retrieval",
                            metadata={
                                "query": translated,
                                "law_matches": [
                                    {key: value for key, value in row.items() if key != "content"} for row in
                                    law_debug_rows
                                ],
                                "document_matches": [
                                    {key: value for key, value in row.items() if key != "content"} for row in
                                    doc_debug_rows
                                ],
                            },
                    ):
                        pass

                    if not all_chunks:
                        fallback = _clarifying_prompt(language)
                        accumulated = fallback
                        yield _sse({"type": "response.output_text.delta", "delta": fallback})
                    else:
                        context = "\n\n".join(f"Source {i + 1}:\n{c}" for i, c in enumerate(all_chunks))
                        yield _sse({"type": "thinking", "label": "Composing answer"})
                        answer_request = {
                            "model": resolve_model_name(OPENAI_CHAT_MODEL),
                            "instructions": _rag_instructions(),
                            "input": _response_input_with_user_prompt(
                                messages_snapshot, _rag_user_prompt(context, original_content, translated),
                            ),
                            "temperature": 0,
                        }
                        started = time.perf_counter()
                        usage = None
                        stream = create_chat_completion(
                            client,
                            **answer_request,
                            stream=True,
                            name="chat.stream.rag_answer"
                        )
                        for event in stream:
                            if event.type == "response.output_text.delta" and event.delta:
                                accumulated += event.delta
                                yield _sse({"type": event.type, "delta": event.delta})
                            elif event.type == "response.completed":
                                usage = response_usage(event.response)
                            elif event.type == "response.failed":
                                raise RuntimeError("Model response failed")
                            elif event.type == "error":
                                raise RuntimeError(event.message)

                        recorder.record(
                            kind="llm",
                            name="Answer generation (streamed)",
                            **answer_request,
                            reasoning_effort=reasoning_effort("chat.stream.rag_answer") or None,
                            output=accumulated,
                            usage=usage,
                            duration_ms=round((time.perf_counter() - started) * 1000),
                        )
                        yield from emit_calls()

                        suffix = _format_sources(sources)
                        if suffix:
                            accumulated += suffix
                            yield _sse({"type": "response.output_text.delta", "delta": suffix})

                else:
                    # ── Multi-agent feasibility path ───────────────────────────
                    yield _sse({"type": "tool_call", "name": "law_agent",
                                "input": f"location={location}, units={units}, type={project_type}"})
                    law_agent = LawAgent(db, client, recorder)
                    document_agent = DocumentAgent(db, client, recorder)
                    orchestrator = Orchestrator(law_agent, document_agent)

                    yield _sse({"type": "tool_call", "name": "document_agent", "input": f"location={location}"})
                    result = orchestrator.analyze(location, project_type, units, language=language)
                    yield _sse({"type": "tool_result", "name": "law_agent",
                                "result": f"confidence={result.get('confidence', '?')}%"})
                    yield _sse({"type": "tool_result", "name": "document_agent",
                                "result": result.get("feasibility", "unknown")})

                    yield from emit_calls()
                    for agent_name, output in result.get("agent_outputs", {}).items():
                        retrieval = output.get("retrieval", {})
                        yield emit(
                            "retrieval",
                            agent=agent_name,
                            query=retrieval.get("query"),
                            embedding_ok=None,
                            matches=retrieval.get("matches", []),
                        )
                        yield emit("agent_output", agent=agent_name, output=_agent_output_for_trace(output))
                    yield emit(
                        "verdict",
                        feasibility=result.get("feasibility"),
                        confidence=result.get("confidence"),
                        summary=result.get("summary"),
                    )

                    yield _sse({"type": "thinking", "label": "Formatting analysis"})
                    full_text = format_response(result, language) + _format_sources(result.get("sources", []))

                    # Emit word-by-word so the frontend renders progressively
                    words = full_text.split(" ")
                    for i, word in enumerate(words):
                        token = word if i == len(words) - 1 else word + " "
                        accumulated += token
                        yield _sse({"type": "response.output_text.delta", "delta": token})

            except AgentStopped:  # the user stopped the answer: no error, the worker saves it as "stopped"
                return
            except Exception as e:
                logger.error("Stream generation failed", exc_info=True)
                yield _sse({"type": "error", "message": public_error(e)})
                return

            # The background worker below persists the message from the streamed events
            stream_obs.update(output={"length": len(accumulated)})
            yield _sse({"type": "response.completed"})
            yield _sse({"type": "done", "session_id": session_id})

    events: queue.Queue[str | None] = queue.Queue()

    stop = _stop_flags.setdefault(assistant_id, threading.Event())

    def run_in_background() -> None:
        """Generate the answer whatever happens to the HTTP connection (tab closed, other chat opened), and keep
        the assistant message up to date in the DB: partial text every 2 s, final text + trace + status at the end.

        A stop (AID-79) is seen between two events of the answer: the generation is closed there, the partial text
        and trace are kept with the status "stopped", and the stream ends with a "stopped" event instead of "done"."""
        try:
            with openrouter_key(user_key):  # this thread starts with an empty context
                _generate_and_save()
        finally:
            _stop_flags.pop(assistant_id, None)

    def _generate_and_save() -> None:
        worker_db = SessionLocal()
        content, trace, status, last_save = "", [], "streaming", time.monotonic()

        def save(final_status: str | None = None) -> None:
            saved = worker_db.query(models.ChatMessage).filter(models.ChatMessage.id == assistant_id)
            values = {"content": content, "trace": json.loads(json.dumps(trace, default=str))}
            if final_status:
                saved.update({**values, "status": final_status}, synchronize_session=False)
            # Never over a "stopping" mark: a stop asked from another process is seen here
            elif not saved.filter(models.ChatMessage.status != "stopping").update(
                    {**values, "status": "streaming"}, synchronize_session=False) and saved.count():
                stop.set()
            worker_db.commit()

        answer = generate(worker_db)
        try:
            for chunk in answer:
                if stop.is_set():
                    break
                if not chunk.startswith("data: "):
                    events.put(chunk)
                    continue
                event = json.loads(chunk[len("data: "):])
                kind = event.get("type")
                if kind == "response.output_text.delta":
                    content += event.get("delta") or ""
                elif kind == "token":
                    content += event.get("token") or ""
                elif kind == "pipeline":
                    trace.append({"stage": event.get("stage"), "data": event.get("data")})
                elif kind == "error":
                    status = "error"
                    content = content or f"Error: {event.get('message')}"
                elif kind == "done":
                    status = "done"
                # Saved before it is relayed: a question sent during a long step (the claim check, #137) reads the
                # whole answer and its trace
                starts_a_long_step = kind == "thinking"
                if starts_a_long_step or time.monotonic() - last_save > 2:
                    save()
                    last_save = time.monotonic()
                events.put(chunk)
                if stop.is_set():
                    break
            if stop.is_set() and status == "streaming":
                answer.close()  # ends the model call where it is
                status = "stopped"
                events.put(_sse({"type": "stopped", "session_id": session_id}))
        except Exception as exc:
            logger.error("Background answer generation failed", exc_info=True)
            status = "error"
            message = public_error(exc)
            content = content or f"Error: {message}"
            events.put(_sse({"type": "error", "message": message}))
        finally:
            try:
                save(status if status != "streaming" else "error")
            except Exception:
                logger.error("Could not save the assistant message", exc_info=True)
            if is_new_session and status == "done":  # named after its first answer (AID-122)
                title = _name_chat(worker_db, session_id, original_content, content)
                if title:
                    events.put(_sse({"type": "title", "session_id": session_id, "title": title}))
            worker_db.close()
            events.put(None)

    threading.Thread(target=run_in_background, name=f"chat-{assistant_id}", daemon=True).start()

    def relay() -> Generator[str, None, None]:
        # If the client disconnects, this generator just stops; the worker keeps going
        while True:
            try:
                chunk = events.get(timeout=SSE_HEARTBEAT_S)
            except queue.Empty:
                # A comment line: proxies drop idle streams (the Next.js dev rewrite after 30 s), and an
                # agent turn or the corpus preload can send nothing for longer than that
                yield ": keep-alive\n\n"
                continue
            if chunk is None:
                return
            yield chunk

    return StreamingResponse(
        relay(),
        media_type="text/event-stream",
        headers={
            "X-Accel-Buffering": "no",
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
        },
    )


# The earlier messages the agent gets with a question, newest first while they fit: ~10k tokens (4 characters each),
# work notes included. At 6 messages, "which source did you use earlier" was answered "I gave no such rule" and
# "summarise the whole chat" covered its last three questions (live run, 2026-12-13). The history goes with each model
# turn, so a full budget adds ~10k input tokens to each
HISTORY_CHARS = 40_000
OLDER_MESSAGES = ("[Earlier messages of this chat are not shown here. When the user refers to something that is not in "
                  "the messages below, say that you cannot see that part of the conversation, never that it was not "
                  "said.]")


def _agent_history(session_id: str, before_id: int, db: Session) -> tuple[list[dict], list[str], list[str]]:
    """The agent's history for a question (AID-125): the chat's messages before it, as saved, the newest ones that fit
    in HISTORY_CHARS (the latest always), each earlier answer citing [c:<id>] as the agent wrote it, not [n]
    (agentic.service.cited_text), and followed by its work note (agentic.service.work_note),
    after OLDER_MESSAGES when older ones are left out; the chunk ids those notes name; and the data of the places
    those answers looked up (AID-129). An answer that failed is left out."""
    from agentic.service import cited_text, work_note

    newest = db.query(models.ChatMessage).filter(
        models.ChatMessage.session_id == session_id, models.ChatMessage.id < before_id,
        models.ChatMessage.role.in_(("user", "assistant")), models.ChatMessage.content != "",
        or_(models.ChatMessage.status.is_(None), models.ChatMessage.status != "error"),
    ).order_by(models.ChatMessage.created_at.desc(), models.ChatMessage.id.desc()).yield_per(10)
    taken, used, older = [], 0, False
    for message in newest:  # read a few rows at a time: a long chat's older traces are never loaded
        assistant = message.role == "assistant"
        note, ids = work_note(message.trace) if assistant else ("", [])
        content = cited_text(message.content, message.trace) if assistant else message.content
        content = f"{content}\n\n{note}" if note else content
        if taken and used + len(content) > HISTORY_CHARS:
            older = True
            break
        taken.append((message, content, ids))
        used += len(content)
    history, known, places = ([{"role": "user", "content": OLDER_MESSAGES}] if older else []), [], []
    for message, content, ids in reversed(taken):
        history.append({"role": message.role, "content": content})
        known += [chunk_id for chunk_id in ids if chunk_id not in known]
        for event in (message.trace or []) if message.role == "assistant" else []:
            if event.get("stage") == "places":
                places += [text for text in (event.get("data") or {}).get("places") or [] if text not in places]
    return history, known, places


def _replace_last_answer(session_id: str, question: schemas.ChatMessage, db: Session) -> models.ChatMessage:
    """Regenerate (AID-79): delete the session's last answer and return the saved question it answered, which the new
    answer will answer again. 409 when the chat does not end with that question (and its finished answer)."""
    messages = db.query(models.ChatMessage).filter(models.ChatMessage.session_id == session_id).order_by(
        models.ChatMessage.created_at.desc(), models.ChatMessage.id.desc()).limit(2).all()
    answer = messages[0] if messages and messages[0].role == "assistant" else None
    asked = messages[1] if answer is not None and len(messages) > 1 else (messages[0] if messages else None)
    if asked is None or asked.role != "user" or question.role != "user" or asked.content != question.content:
        raise HTTPException(status_code=409, detail="The chat does not end with this question")
    if answer is not None:
        if answer.status in GENERATING:
            raise HTTPException(status_code=409, detail="The answer is still being generated")
        db.delete(answer)
        db.commit()
    return asked


def _user_message(message_id: int, user_id: str, db: Session) -> models.ChatMessage:
    """The message, when it is in one of the user's chats; 404 otherwise."""
    message = db.get(models.ChatMessage, message_id)
    if message is None or message.session_id is None:
        raise HTTPException(status_code=404, detail="Message not found")
    _get_user_session(message.session_id, user_id, db)
    return message


@router.post("/chat/messages/{message_id}/stop")
def stop_answer(message_id: int, db: Session = Depends(get_db), user: models.User = Depends(get_current_user)) -> dict:
    """Stop an answer being generated (AID-79). The worker stops at the answer's next event, keeps the partial text
    and saves the status "stopped". Answers with the message's status: "stopping" once the stop is asked, else the
    status of an answer that had already ended (nothing to stop). 404 when it is not an answer in the user's chats."""
    message = _user_message(message_id, user.id, db)
    if message.role != "assistant":
        raise HTTPException(status_code=404, detail="Message not found")
    # Only over "streaming", in one statement: an answer that ends meanwhile keeps its final status
    db.query(models.ChatMessage).filter(models.ChatMessage.id == message_id,
                                        models.ChatMessage.status == "streaming").update(
        {"status": "stopping"}, synchronize_session=False)
    db.commit()
    db.refresh(message)
    flag = _stop_flags.get(message_id)
    if flag is not None and message.status == "stopping":
        flag.set()
    return {"id": message.id, "status": message.status}


@router.put("/chat/messages/{message_id}/rating")
def rate_answer(message_id: int, request: schemas.RatingRequest, db: Session = Depends(get_db),
                user: models.User = Depends(get_current_user)) -> dict:
    """Thumbs up (1) or down (-1) on a finished answer, or None to clear it (AID-79); saved with the message, so the
    history brings it back. 404 when it is not a message in the user's chats, 409 for a question, an answer still
    being generated or one that failed."""
    message = _user_message(message_id, user.id, db)
    if message.role != "assistant" or message.status in (*GENERATING, "error"):
        raise HTTPException(status_code=409, detail="Only a finished answer can be rated")
    message.rating = request.rating
    db.commit()
    return {"id": message.id, "rating": message.rating}


@router.post("/chat/messages/{message_id}/claim-check")
def retry_claim_check(message_id: int, db: Session = Depends(get_db),
                      user: models.User = Depends(get_current_user)) -> dict:
    """Run again the claim check of an answer whose check could not run (#139), and answer with the data of its
    "claim_check" event, as `ClaimCheck.as_event()` gives it for a check that ran and `_failed_check` for one that
    again could not.

    The check is the one the chat runs after an answer has streamed, on the raw answer, the chunks read and the place
    data saved in the failed event's `retry`, with the user's own OpenRouter key when they set one. Its result takes
    the place of the failed event in the message's saved trace; the answer's text and status are left as they are.
    Waits for the check (about a second, CLAIM_CHECK_TIMEOUT_S at most).

    404 when the message does not exist or its chat session is not the user's. 409 when the message has no failed
    check that can be run again: its check ran, it was never checked, or it failed before `retry` was saved."""
    message = db.get(models.ChatMessage, message_id)
    if message is None or message.session_id is None:
        raise HTTPException(status_code=404, detail="Message not found")
    _get_user_session(message.session_id, user.id, db)
    trace = list(message.trace or [])
    at = next((index for index, event in enumerate(trace) if event.get("stage") == "claim_check"), None)
    failed = trace[at]["data"] if at is not None else {}
    retry = failed.get("retry")
    if failed.get("status") != "failed" or not retry:
        raise HTTPException(status_code=409, detail="This answer has no failed claim check to run again")
    run = SimpleNamespace(answer=retry["answer"], seen_chunks=retry.get("seen_chunks") or [])
    with openrouter_key(user_keys.key_for(db, user.id)):
        check = _check_claims(run, retry.get("place"))
    if check["status"] == "failed":
        return failed  # as it was: the next retry needs the same data
    trace[at] = {**trace[at], "data": check}
    message.trace = trace
    db.commit()
    return check


@router.get("/history", response_model=list[schemas.MessageResponse])
def get_history(db: Session = Depends(get_db), _user: models.User = Depends(get_current_user)):
    return (
        db.query(models.ChatMessage)
        .join(models.ChatSession, models.ChatSession.id == models.ChatMessage.session_id)
        .filter(models.ChatSession.user_id == _user.id)
        .order_by(models.ChatMessage.created_at)
        .all()
    )
