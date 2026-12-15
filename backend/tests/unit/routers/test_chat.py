"""
POST /api/chat/stream. The streamed answer must survive the client leaving: the generation runs in a background worker
that saves the assistant message (partial, then final) whatever happens to the HTTP connection.

Runs against a temporary SQLite database with a fake, slow LLM: no network, no Neon.
"""

import json
import os
import threading
import time
import types
import unittest

import pytest

os.environ.setdefault("JWT_SECRET_KEY", "test-secret")
os.environ["RETRIEVAL_BACKEND"] = "pgvector"
os.environ["CHAT_MODE"] = "rag"
os.environ.pop("ACCESS_GATE_PASSWORD", None)
os.environ.pop("DEV_ACCESS_PASSWORD", None)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import agentic.service
import models
from agentic.agent import AgentRun
from agentic.claim_check import ClaimCheck
from agents.base import BaseRAGAgent
from answer_language import LANGUAGE_RULE, REWRITE_LANGUAGE_INSTRUCTION
from db.database import get_db
from dependencies import get_current_user
from place.context import NO_PIN_HINT
from routers import chat
from tests.unit.agentic.claims import (
    FEE,
    FEE_UNSUPPORTED,
    HOUSE,
    HOUSE_SUPPORTED,
    RAW,
    A,
    B,
    C,
    get_chunk,
)
from tests.unit.agentic.test_service import EARLIER_TRACE
from tests.unit.place.snapshot import PIN

ANSWER_PARTS = [f"part{i} " for i in range(12)]


def fake_completion(client, **kwargs):
    if kwargs.get("stream"):
        def events():
            for part in ANSWER_PARTS:
                time.sleep(0.25)  # slow model: the client leaves in the middle
                yield types.SimpleNamespace(type="response.output_text.delta", delta=part)
            yield types.SimpleNamespace(type="response.completed", response=types.SimpleNamespace(usage=None))
        return events()
    return types.SimpleNamespace(output_text="What is the building permit process?", usage=None)


class BackgroundAnswerTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        tables = [models.User.__table__, models.ChatSession.__table__, models.ChatMessage.__table__]
        models.Base.metadata.create_all(engine, tables=tables)
        self.Session = sessionmaker(bind=engine)
        with self.Session() as db:
            db.add(models.User(id="u1", name="Test", email="test@example.com"))
            db.commit()

        self.patches = [
            (chat, "SessionLocal", self.Session),
            (chat, "create_chat_completion", fake_completion),
            (chat, "recorded_chat_completion", lambda recorder, client, **kw: fake_completion(client, **kw)),
            (chat, "get_openai_client", lambda: object()),
            (BaseRAGAgent, "_embed", lambda self, text: [0.0]),
            (BaseRAGAgent, "_retrieve_debug_rows_from_embedding",
             lambda self, embedding, k=5: [{"source": "PBL", "chunk_index": 0, "distance": 0.1,
                                            "content": "Det krävs bygglov för nybyggnad.", "preview": ""}]),
        ]
        self.originals = [(obj, name, getattr(obj, name)) for obj, name, _ in self.patches]
        for obj, name, value in self.patches:
            setattr(obj, name, value)

        app = FastAPI()
        app.include_router(chat.router, prefix="/api")

        def db_override():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = db_override
        app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id="u1")
        self.client = TestClient(app)

    def tearDown(self):
        for obj, name, value in self.originals:
            setattr(obj, name, value)

    def assistant_message(self):
        with self.Session() as db:
            return db.query(models.ChatMessage).filter(models.ChatMessage.role == "assistant").one()

    def wait_until_done(self, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            message = self.assistant_message()
            if message.status != "streaming":
                return message
            time.sleep(0.2)
        return self.assistant_message()

    def answer_after_disconnect(self):
        """Leave the stream in the middle of the answer, then wait for the saved message."""
        body = {"messages": [{"role": "user", "content": "Hur söker man bygglov?"}], "session_id": None}
        with self.client.stream("POST", "/api/chat/stream", json=body) as response:
            seen = 0
            for line in response.iter_lines():
                if line.startswith("data:") and "output_text.delta" in line:
                    seen += 1
                    if seen == 2:
                        break  # leave in the middle of the answer
        return self.wait_until_done()

    def test_answer_completes_when_client_disconnects(self):
        self.assertEqual(self.answer_after_disconnect().status, "done")

    def test_full_answer_saved_when_client_disconnects(self):
        message = self.answer_after_disconnect()
        self.assertEqual(message.content.split("\n\n---")[0], "".join(ANSWER_PARTS))

    def test_trace_saved_when_client_disconnects(self):
        stages = [event["stage"] for event in (self.answer_after_disconnect().trace or [])]
        self.assertIn("retrieval", stages)

    def full_stream_event_types(self):
        body = {"messages": [{"role": "user", "content": "Hur söker man bygglov?"}], "session_id": None}
        events = []
        with self.client.stream("POST", "/api/chat/stream", json=body) as response:
            for line in response.iter_lines():
                if line.startswith("data:"):
                    events.append(json.loads(line[5:]))
        return [event["type"] for event in events]

    def test_full_stream_starts_with_the_session_id(self):
        self.assertEqual(self.full_stream_event_types()[0], "session_id")

    def test_full_stream_ends_with_done(self):
        self.assertIn("done", self.full_stream_event_types())

    def test_full_stream_saves_the_answer(self):
        self.full_stream_event_types()
        self.assertEqual(self.wait_until_done().status, "done")


if __name__ == "__main__":
    unittest.main()


# --- A pinned place (#37): what the agent gets and what the answer keeps ---

QUESTION = "What can I build here?"


@pytest.fixture
def harness(monkeypatch, profile_of):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    models.Base.metadata.create_all(engine, tables=[models.User.__table__, models.ChatSession.__table__,
                                                    models.ChatMessage.__table__])
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(models.User(id="u1", name="Test", email="test@example.com"))
        db.commit()
    asked, choices, allowed = [], [], []

    def fake_stream_agent(question, history, record, sse, flush=list, allow_ask=True, stop=None, known=(),
                          words=None):
        asked.append(question)
        allowed.append(allow_ask)
        yield sse({"type": "response.output_text.delta", "delta": "An answer."})
        return {"answer": "An answer.", "law_rows": [], "local_rows": [], "sources": [], "citations": [],
                "questions": [{"question": "Which place do you mean?", "options": list(choices)}] if choices else [],
                "run": None}

    monkeypatch.setattr(chat, "SessionLocal", Session)
    monkeypatch.setattr(chat, "get_openai_client", lambda: object())
    monkeypatch.setattr(chat, "agent_enabled", lambda: True)
    monkeypatch.setattr(agentic.service, "stream_agent", fake_stream_agent)

    app = FastAPI()
    app.include_router(chat.router, prefix="/api")

    def db_override():
        db = Session()
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_db] = db_override
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id="u1")
    app.dependency_overrides[chat.get_place_profile] = lambda: profile_of
    app.dependency_overrides[chat.get_law_text] = lambda: (
        lambda law, section: "[c:aa11bb22cc33dd44] Miljöbalk 7 kap. 7 §" if (law, section) == ("MB", "7 kap. 7 §") else None)
    return types.SimpleNamespace(client=TestClient(app), Session=Session, asked=asked, choices=choices, allowed=allowed)


def ask(harness, place=None, **extra):
    body = {"messages": [{"role": "user", "content": QUESTION}], **extra}
    if place:
        body["place"] = place
    response = harness.client.post("/api/chat/stream", json=body)
    response.read()
    return response


def saved_answer(harness, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        with harness.Session() as db:
            message = db.query(models.ChatMessage).filter(models.ChatMessage.role == "assistant").one()
            if message.status != "streaming":
                return message
        time.sleep(0.1)
    raise AssertionError("the answer was not saved")


PINNED = {"lat": PIN[0], "lon": PIN[1], "label": "Uppsala Kungsängen 7:8"}


# --- the agent gets the place ----------------------------------------------------------------------------------

@pytest.mark.parametrize("fact", ["Uppsala Kungsängen 7:8", "0380-P2002/5", "BCK", "Kungsängsängen", "Fyrisån",
                                  "Uppsala 123:1", "Bygglov"])
def test_a_pinned_question_gives_the_agent_the_place_profile(harness, fact):
    """With a pin, the agent's question carries the property, its plans, protections and permits."""
    ask(harness, PINNED)
    [question] = harness.asked
    assert fact in question


def test_a_pinned_question_carries_the_statute_text_of_its_permits(harness):
    """The sections the permits cite come with the place, read from the corpus."""
    ask(harness, PINNED)
    [question] = harness.asked
    assert "[c:aa11bb22cc33dd44] Miljöbalk 7 kap. 7 §" in question


def test_the_question_itself_comes_last_unchanged(harness):
    """The user's own question ends the agent's question, unchanged."""
    ask(harness, PINNED)
    [question] = harness.asked
    assert question.rstrip().endswith(QUESTION)


def test_the_question_itself_comes_after_the_place(harness):
    ask(harness, PINNED)
    [question] = harness.asked
    assert question.index("Uppsala Kungsängen 7:8") < question.index(QUESTION)


def test_a_question_without_pin_is_sent_as_asked(harness):
    ask(harness)
    [question] = harness.asked
    assert QUESTION in question


def test_a_question_without_pin_gets_the_pin_hint(harness):
    """The hint to suggest pinning when the place is unclear."""
    ask(harness)
    [question] = harness.asked
    assert NO_PIN_HINT in question


def test_a_question_without_pin_gets_no_place(harness):
    ask(harness)
    [question] = harness.asked
    assert "Kungsängen" not in question


def test_a_bad_pin_is_rejected(harness):
    """A pin that is not a coordinate is a 422."""
    assert ask(harness, {"lat": 123, "lon": 17.6}).status_code == 422


# --- the answer keeps the place --------------------------------------------------------------------------------

def place_event(harness) -> dict:
    [event] = [e for e in saved_answer(harness).trace if e["stage"] == "place"]
    return event


def test_the_answer_records_the_pin_it_was_asked_about(harness):
    """The saved answer's trace holds the pin it was asked about."""
    ask(harness, PINNED)
    assert place_event(harness)["data"]["pin"] == PINNED


def test_the_answer_records_the_pinned_property(harness):
    ask(harness, PINNED)
    assert place_event(harness)["data"]["profile"]["property"]["designation"] == "Uppsala Kungsängen 7:8"


def test_the_recorded_profile_has_no_geometry(harness):
    """The place in the trace is kept small: no geometry anywhere in it."""
    ask(harness, PINNED)
    [event] = [e for e in saved_answer(harness).trace if e["stage"] == "place"]
    assert '"geometry"' not in json.dumps(event["data"]["profile"])


def test_an_answer_without_pin_records_no_place(harness):
    """Without a pin there is no place event."""
    ask(harness)
    assert not [e for e in saved_answer(harness).trace if e["stage"] == "place"]


def choices_event(harness) -> dict:
    harness.choices.extend(["The pinned Uppsala property", "A site in Södermalm"])
    ask(harness, PINNED)
    [event] = [e for e in saved_answer(harness).trace if e["stage"] == "choices"]
    return event


def test_a_question_with_options_records_them_for_the_buttons(harness):
    """When the agent asks the user to choose, the options are saved with the answer, for the chat's buttons."""
    assert choices_event(harness)["data"]["questions"][0]["options"] == ["The pinned Uppsala property",
                                                                         "A site in Södermalm"]


def test_a_question_with_options_offers_no_pin_unless_asked(harness):
    assert choices_event(harness)["data"]["offer_pin"] is False


def test_an_ordinary_answer_records_no_options(harness):
    ask(harness, PINNED)
    assert not [e for e in saved_answer(harness).trace if e["stage"] == "choices"]


# The agent's question card (#91): saved with its questions, never claim-checked

def card_harness(harness, monkeypatch, questions, offer_pin=False):
    checked = []

    def fake_stream_agent(question, history, record, sse, flush=list, allow_ask=True, stop=None, known=(),
                          words=None):
        yield sse({"type": "response.output_text.delta", "delta": "What will the building be used for?"})
        return {"answer": "What will the building be used for?", "law_rows": [], "local_rows": [], "sources": [],
                "citations": [], "questions": questions, "offer_pin": offer_pin, "run": AgentRun()}

    monkeypatch.setattr(agentic.service, "stream_agent", fake_stream_agent)
    monkeypatch.setattr(chat, "_check_claims", lambda run: checked.append(run) or ({"status": "checked"}, None))
    ask(harness, PINNED)
    return saved_answer(harness), checked


def card_event(message) -> dict:
    [event] = [e for e in message.trace if e["stage"] == "choices"]
    return event["data"]


def test_a_card_is_saved_with_its_questions(harness, monkeypatch):
    """The card's questions and options are saved with the answer, for the chat to show."""
    questions = [{"question": "What will the building be used for?", "options": ["A permanent home"]},
                 {"question": "Roughly how large will it be?", "options": []}]
    message, _ = card_harness(harness, monkeypatch, questions)
    assert card_event(message)["questions"] == questions


def test_an_open_question_is_saved_as_a_card(harness, monkeypatch):
    """A card with only open questions and no pin offer is still a card, not an answer."""
    message, _ = card_harness(harness, monkeypatch, [{"question": "Roughly how large will it be?", "options": []}])
    assert card_event(message)["questions"] == [{"question": "Roughly how large will it be?", "options": []}]


def test_a_card_records_its_pin_offer_beside_its_questions(harness, monkeypatch):
    """A card about the place keeps both its question and the button that opens the map."""
    message, _ = card_harness(harness, monkeypatch, [{"question": "Which plot?", "options": []}], offer_pin=True)
    assert card_event(message) == {"questions": [{"question": "Which plot?", "options": []}], "offer_pin": True}


def test_a_card_is_not_claim_checked(harness, monkeypatch):
    """A question back to the user makes no claims: its claims are not checked."""
    _, checked = card_harness(harness, monkeypatch, [{"question": "Roughly how large will it be?", "options": []}])
    assert checked == []


def test_an_answer_to_the_agents_question_is_marked(harness):
    ask(harness, PINNED, answer_to_question=True)
    assert "answer to your question" in harness.asked[0]


def test_an_answer_to_the_agents_question_cannot_ask_again(harness):
    ask(harness, PINNED, answer_to_question=True)
    assert harness.allowed == [False]


def test_an_ordinary_question_may_be_answered_with_a_question(harness):
    ask(harness, PINNED)
    assert harness.allowed == [True]


# --- the claim check of an agent answer -------------------------------------------------------------------------

@pytest.fixture
def checked_chat(monkeypatch):
    """The streamed chat in agent mode, with a fake agent that answers RAW having read A, B and C. The claim check
    runs for real: script its decision model with the `jev` fixture."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    models.Base.metadata.create_all(engine, tables=[models.User.__table__, models.ChatSession.__table__,
                                                    models.ChatMessage.__table__])
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(models.User(id="u1", name="Test", email="test@example.com"))
        db.commit()
    state = types.SimpleNamespace(choices=[])

    def fake_stream_agent(question, history, record, sse, flush=list, allow_ask=True, stop=None, known=(),
                          words=None):
        numberer = agentic.service.CitationNumberer(get_chunk)
        shown = numberer.feed(RAW) + numberer.close()
        yield sse({"type": "response.output_text.delta", "delta": shown})
        run = types.SimpleNamespace(answer=RAW, seen_chunks=[A, B, C], choices=list(state.choices), offer_pin=False)
        return {"answer": shown, "law_rows": [], "local_rows": [], "sources": numberer.labels,
                "citations": numberer.citations(),
                "questions": [{"question": "Which kommun?", "options": list(state.choices)}] if state.choices else [],
                "offer_pin": False, "run": run}

    monkeypatch.setattr(chat, "SessionLocal", Session)
    monkeypatch.setattr(chat, "get_openai_client", lambda: object())
    monkeypatch.setattr(chat, "agent_enabled", lambda: True)
    monkeypatch.setattr(agentic.service, "stream_agent", fake_stream_agent)
    monkeypatch.setattr(agentic.service, "get_tools", lambda: types.SimpleNamespace(get_chunk=get_chunk))

    app = FastAPI()
    app.include_router(chat.router, prefix="/api")

    def db_override():
        db = Session()
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_db] = db_override
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id="u1")
    app.dependency_overrides[chat.get_place_profile] = lambda: None
    app.dependency_overrides[chat.get_law_text] = lambda: (lambda law, section: None)
    state.client, state.Session = TestClient(app), Session
    return state


def stream_events(checked_chat) -> list[dict]:
    """Ask a question; the SSE events of the answer."""
    response = checked_chat.client.post("/api/chat/stream", json={"messages": [{"role": "user", "content": QUESTION}]})
    return [json.loads(line[len("data: "):]) for line in response.text.splitlines() if line.startswith("data: ")]


def assistant_message(checked_chat) -> models.ChatMessage:
    with checked_chat.Session() as db:
        return db.query(models.ChatMessage).filter(models.ChatMessage.role == "assistant").one()


def claim_events(message: models.ChatMessage) -> list[dict]:
    return [event["data"] for event in message.trace or [] if event["stage"] == "claim_check"]


def while_checking(checked_chat, jev) -> models.ChatMessage:
    """The saved answer while a slow decision model (3 s) checks its claims."""
    fake = jev(delay=3.0)
    asking = threading.Thread(target=stream_events, args=(checked_chat,))
    asking.start()
    try:
        deadline = time.time() + 10
        while not fake.calls and time.time() < deadline:
            time.sleep(0.05)
        assert fake.calls, "the answer was never checked"
        time.sleep(0.5)
        return assistant_message(checked_chat)
    finally:
        asking.join(10)


def test_the_agents_raw_answer_is_checked(checked_chat, jev):
    """The chat puts the claims of the agent's raw answer to the decision model."""
    fake = jev(supported={HOUSE: 0.9})
    stream_events(checked_chat)
    assert sorted(fake.claims_asked()) == sorted([HOUSE, FEE])


def test_the_stream_says_the_claims_are_being_checked(checked_chat, jev):
    """While the check runs, the stream shows that the claims are being checked."""
    jev(supported={HOUSE: 0.9})
    assert {"type": "thinking", "label": "Checking the claims"} in stream_events(checked_chat)


def test_the_citations_are_sent_before_the_claims_are_checked(checked_chat, jev):
    """The citation chips open their sources while the check runs: the citations come before it."""
    jev(supported={HOUSE: 0.9})
    order = [event.get("stage") or event.get("label") for event in stream_events(checked_chat)
             if event.get("stage") in ("citations", "claim_check") or event.get("label") == "Checking the claims"]
    assert order == ["citations", "Checking the claims", "claim_check"]


def test_the_answer_stays_streaming_until_the_check_is_done(checked_chat, jev):
    """An answer whose claims are still being checked is marked streaming."""
    assert while_checking(checked_chat, jev).status == "streaming"


def test_the_answer_is_saved_before_its_check_is_done(checked_chat, jev):
    """The streamed answer is saved while its claims are still being checked."""
    assert HOUSE in while_checking(checked_chat, jev).content


def test_the_verdicts_are_saved_with_the_answer(checked_chat, jev):
    """The check's verdicts and supporting sentences are saved in the answer's trace."""
    jev(supported={HOUSE: 0.9, FEE: 0.1})
    stream_events(checked_chat)
    assert claim_events(saved_answer(checked_chat)) == [{"status": "checked",
                                                         "claims": [HOUSE_SUPPORTED, FEE_UNSUPPORTED]}]


def test_a_failed_check_keeps_the_answer(checked_chat, jev):
    """The answer of a check that could not run is saved as it streamed."""
    jev(error=RuntimeError("model down"))
    stream_events(checked_chat)
    assert saved_answer(checked_chat).content.startswith(f"{HOUSE} [1]. {FEE} [2].")


def test_a_flagged_answer_is_saved_as_it_streamed(checked_chat, jev):
    """The check flags but never rewrites: an answer with an unsupported claim is saved unchanged."""
    jev(supported={HOUSE: 0.9, FEE: 0.1})
    stream_events(checked_chat)
    assert saved_answer(checked_chat).content.startswith(f"{HOUSE} [1]. {FEE} [2].")


def test_the_check_sends_only_its_verdicts(checked_chat, jev):
    """After the answer has streamed, the check sends its verdicts and no replacement text."""
    jev(supported={HOUSE: 0.9, FEE: 0.1})
    sent = [event.get("stage", event["type"]) for event in stream_events(checked_chat)
            if event["type"] == "answer_replaced" or event.get("stage") == "claim_check"]
    assert sent == ["claim_check"]


def test_the_check_gets_the_pinned_place_data(monkeypatch):
    """The place data the agent was given is passed to the claim check as a source."""
    given = {}
    monkeypatch.setattr(agentic.service, "get_tools", lambda: types.SimpleNamespace(get_chunk=get_chunk))
    monkeypatch.setattr(chat, "check_claims", lambda answer, get, place=None: given.update(place=place)
                        or ClaimCheck(status="checked"))
    chat._check_claims(types.SimpleNamespace(answer=RAW, seen_chunks=[A]), "Property: Uppsala Kvarngärdet 27:2.")
    assert given["place"] == "Property: Uppsala Kvarngärdet 27:2."


def test_a_question_back_to_the_user_is_not_checked(checked_chat, jev):
    """Of a question back to the user and an answer, only the answer is checked."""
    fake = jev(supported={HOUSE: 0.9})
    checked_chat.choices.extend(["Ydre", "Linköping"])
    stream_events(checked_chat)
    checked_chat.choices.clear()
    stream_events(checked_chat)
    assert sorted(fake.claims_asked()) == sorted([HOUSE, FEE])


# --- the answer language (RAG mode) ----------------------------------------------------------------------------

SWEDISH_QUESTION = "Behöver jag bygglov för en friggebod på min tomt?"
ENGLISH_REWRITE = "Do I need a building permit for a small shed on my plot?"


@pytest.fixture
def rag(monkeypatch):
    """The chat in RAG mode on pgvector, with a fake model whose rewrite decides Swedish."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    models.Base.metadata.create_all(engine, tables=[models.User.__table__, models.ChatSession.__table__,
                                                    models.ChatMessage.__table__])
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(models.User(id="u1", name="Test", email="test@example.com"))
        db.commit()
    state = types.SimpleNamespace(calls=[], rows=[{"source": "PBL", "chunk_index": 0, "distance": 0.1,
                                                   "content": "Det krävs bygglov för nybyggnad.", "preview": ""}])

    def completion(client, **kwargs):
        state.calls.append(kwargs)
        if kwargs.get("stream"):
            def events():
                yield types.SimpleNamespace(type="response.output_text.delta", delta="Ja.")
                yield types.SimpleNamespace(type="response.completed", response=types.SimpleNamespace(usage=None))
            return events()
        if "instructions" in kwargs:  # the answer of /api/chat
            return types.SimpleNamespace(output_text="Ja.", usage=None)
        return types.SimpleNamespace(output_text=f"{ENGLISH_REWRITE}\nLANG: sv", usage=None)

    monkeypatch.setattr(chat, "SessionLocal", Session)
    monkeypatch.setattr(chat, "create_chat_completion", completion)
    monkeypatch.setattr(chat, "recorded_chat_completion", lambda recorder, client, **kw: completion(client, **kw))
    monkeypatch.setattr(chat, "get_openai_client", lambda: object())
    monkeypatch.setattr(chat, "agent_enabled", lambda: False)
    monkeypatch.setattr(BaseRAGAgent, "_embed", lambda self, text: [0.0])
    monkeypatch.setattr(BaseRAGAgent, "_retrieve_debug_rows_from_embedding", lambda self, embedding, k=5: state.rows)

    app = FastAPI()
    app.include_router(chat.router, prefix="/api")

    def db_override():
        db = Session()
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_db] = db_override
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id="u1")
    state.client = TestClient(app)
    state.Session = Session
    return state


def stream_swedish(rag) -> str:
    body = {"messages": [{"role": "user", "content": SWEDISH_QUESTION}], "session_id": None}
    rag.client.post("/api/chat/stream", json=body).read()
    deadline = time.time() + 10
    while time.time() < deadline:
        with rag.Session() as db:
            message = db.query(models.ChatMessage).filter(models.ChatMessage.role == "assistant").one_or_none()
            if message is not None and message.status != "streaming":
                return message.content
        time.sleep(0.1)
    raise AssertionError("the answer was not saved")


def post_swedish(rag) -> str:
    body = {"messages": [{"role": "user", "content": SWEDISH_QUESTION}], "session_id": None}
    return rag.client.post("/api/chat", json=body).json()["content"]


def answer_call(rag) -> dict:
    return next(call for call in rag.calls if "instructions" in call)


def rewrite_call(rag) -> dict:
    return next(call for call in rag.calls if "instructions" not in call)


def test_the_streamed_answer_is_asked_the_users_own_words(rag):
    """The answer gets the question as written, not its English rewrite."""
    stream_swedish(rag)
    assert SWEDISH_QUESTION in answer_call(rag)["input"][-1]["content"]


def test_the_streamed_answer_follows_the_language_rule(rag):
    stream_swedish(rag)
    assert LANGUAGE_RULE and LANGUAGE_RULE in answer_call(rag)["instructions"]


def test_the_streamed_answer_is_not_told_to_answer_in_english(rag):
    stream_swedish(rag)
    assert "Answer in English" not in answer_call(rag)["instructions"]


def test_the_streamed_rewrite_asks_for_the_language(rag):
    stream_swedish(rag)
    assert REWRITE_LANGUAGE_INSTRUCTION and REWRITE_LANGUAGE_INSTRUCTION in rewrite_call(rag)["input"]


def test_the_streamed_clarifying_prompt_follows_a_swedish_decision(rag):
    """With nothing retrieved, a question decided Swedish gets the clarifying prompt in Swedish."""
    rag.rows = []
    assert "I need a bit more information" not in stream_swedish(rag)


def test_the_answer_is_asked_the_users_own_words(rag):
    post_swedish(rag)
    assert SWEDISH_QUESTION in answer_call(rag)["input"][-1]["content"]


def test_the_answer_follows_the_language_rule(rag):
    post_swedish(rag)
    assert LANGUAGE_RULE and LANGUAGE_RULE in answer_call(rag)["instructions"]


def test_the_rewrite_asks_for_the_language(rag):
    post_swedish(rag)
    assert REWRITE_LANGUAGE_INSTRUCTION and REWRITE_LANGUAGE_INSTRUCTION in rewrite_call(rag)["input"]


def test_the_clarifying_prompt_follows_a_swedish_decision(rag):
    rag.rows = []
    assert "I need a bit more information" not in post_swedish(rag)


def test_the_streamed_rewrite_starts_with_the_language_instruction(rag):
    """Asked for first, the LANG line is about the user's words, not the English rewrite."""
    stream_swedish(rag)
    assert rewrite_call(rag)["input"].startswith(REWRITE_LANGUAGE_INSTRUCTION)


def test_the_rewrite_starts_with_the_language_instruction(rag):
    post_swedish(rag)
    assert rewrite_call(rag)["input"].startswith(REWRITE_LANGUAGE_INSTRUCTION)


def test_the_answer_turn_repeats_the_language_rule(rag):
    """The answer's last turn says to answer in the user's language whatever the sources' language."""
    post_swedish(rag)
    assert "whatever the language of the sources" in answer_call(rag)["input"][-1]["content"]


# --- an off-topic answer (#102) ---------------------------------------------------------------------------------------

def test_an_off_topic_answer_is_not_claim_checked(harness, monkeypatch):
    """A short answer to an off-topic question cites nothing by design: the claim check would strip or flag it."""
    checked = []

    def fake_stream_agent(question, history, record, sse, flush=list, allow_ask=True, stop=None, known=(),
                          words=None):
        yield sse({"type": "response.output_text.delta", "delta": "Hej! Vad kan jag hjälpa dig med?"})
        return {"answer": "Hej! Vad kan jag hjälpa dig med?", "law_rows": [], "local_rows": [], "sources": [],
                "citations": [], "questions": [], "offer_pin": False, "run": AgentRun(mode="off_topic")}

    monkeypatch.setattr(agentic.service, "stream_agent", fake_stream_agent)
    monkeypatch.setattr(chat, "_check_claims", lambda run: checked.append(run) or ({"status": "checked"}, None))
    ask(harness, PINNED)
    assert checked == [] and saved_answer(harness).content.startswith("Hej!")


# --- the user's own OpenRouter key (issue #108) -------------------------------------------------------------------

USER_KEY = "sk-or-v1-" + "ab12" * 16


@pytest.fixture
def user_key(harness, monkeypatch):
    """User u1 stored USER_KEY; the shared key is sk-or-shared."""
    from cryptography.fernet import Fernet

    import user_keys

    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-shared")
    models.UserApiKey.__table__.create(harness.Session.kw["bind"])
    with harness.Session() as db:
        user_keys.save(db, "u1", USER_KEY)


def agent_recording_keys(monkeypatch, error: Exception | None = None) -> list[str]:
    """Replace the agent with one that records the OpenRouter key it would use (and raises `error`, if given)."""
    import llm

    keys = []

    def fake_stream_agent(question, history, record, sse, flush=list, allow_ask=True, stop=None, known=(),
                          words=None):
        keys.append(llm.openrouter_api_key())
        if error:
            raise error
        yield sse({"type": "response.output_text.delta", "delta": "An answer."})
        return {"answer": "An answer.", "law_rows": [], "local_rows": [], "sources": [], "citations": [],
                "questions": [], "run": None}

    monkeypatch.setattr(agentic.service, "stream_agent", fake_stream_agent)
    return keys


def test_the_answer_is_generated_on_the_users_own_key(harness, user_key, monkeypatch):
    keys = agent_recording_keys(monkeypatch)
    ask(harness)
    saved_answer(harness)
    assert keys == [USER_KEY]


def test_without_an_own_key_the_answer_is_generated_on_the_shared_key(harness, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-shared")
    keys = agent_recording_keys(monkeypatch)
    ask(harness)
    saved_answer(harness)
    assert keys == ["sk-or-shared"]


def test_a_refused_own_key_tells_the_user_what_to_do_without_showing_it(harness, user_key, monkeypatch):
    class Refused(Exception):
        status_code = 401

    agent_recording_keys(monkeypatch, error=Refused(f"Error code: 401, key {USER_KEY}"))
    response = ask(harness)
    message = saved_answer(harness)
    assert message.status == "error"
    assert "Settings" in message.content
    assert USER_KEY not in message.content and USER_KEY not in response.text


def test_no_model_key_is_refused_with_a_reason(harness, monkeypatch):
    """No shared key and none of the user's: a 400 saying what to do, not a 500 the chat shows as nothing."""
    def no_key():
        raise RuntimeError("OPENROUTER_API_KEY is required for LLM_PROVIDER=openrouter")
    monkeypatch.setattr(chat, "get_openai_client", no_key)
    monkeypatch.setattr(chat, "chat_provider", lambda: "openrouter")
    monkeypatch.setattr(chat.user_keys, "enabled", lambda: True)
    monkeypatch.setattr(chat.user_keys, "key_for", lambda db, user_id: None)
    response = ask(harness)
    assert response.status_code == 400
    assert response.json()["detail"] == "No OpenRouter API key: add yours in Settings to chat."


def test_no_model_key_on_a_server_without_user_keys_points_to_an_owner(monkeypatch):
    monkeypatch.setattr(chat, "chat_provider", lambda: "openrouter")
    monkeypatch.setattr(chat.user_keys, "enabled", lambda: False)
    assert "ask an owner" in chat.missing_key_message()


# --- retrying a claim check that could not run (#139) ----------------------------------------------------------

CHECKED = {"status": "checked", "claims": [HOUSE_SUPPORTED, FEE_UNSUPPORTED]}


def failed_answer(checked_chat, jev) -> models.ChatMessage:
    """An answer saved with a check that could not run (the decision model was down)."""
    jev(error=RuntimeError("model down"))
    stream_events(checked_chat)
    return saved_answer(checked_chat)


def retry(checked_chat, message_id: int):
    return checked_chat.client.post(f"/api/chat/messages/{message_id}/claim-check")


def test_a_failed_check_names_its_message(checked_chat, jev):
    """A check that could not run says which chat message it belongs to, so the chat can ask for it again."""
    message = failed_answer(checked_chat, jev)
    assert claim_events(message)[0]["message_id"] == message.id


def test_a_failed_check_is_saved_with_what_a_retry_needs(checked_chat, jev):
    """A check that could not run keeps the raw answer, the chunks read and the place data it was given."""
    message = failed_answer(checked_chat, jev)
    assert claim_events(message)[0]["retry"] == {"answer": RAW, "seen_chunks": [A, B, C], "place": None}


def test_a_failed_check_is_still_failed_with_no_claims(checked_chat, jev):
    """The retry data sits beside the failed status and the empty claims, which stay as they were."""
    event = claim_events(failed_answer(checked_chat, jev))[0]
    assert (event["status"], event["claims"]) == ("failed", [])


def test_a_check_that_ran_keeps_no_retry_data(checked_chat, jev):
    """Only a check that could not run keeps what a retry needs."""
    jev(supported={HOUSE: 0.9, FEE: 0.1})
    stream_events(checked_chat)
    assert claim_events(saved_answer(checked_chat)) == [CHECKED]


def test_a_retry_answers_with_the_verdicts(checked_chat, jev):
    """Retrying a failed check, with the decision model back, gives the verdicts of the answer's claims."""
    message = failed_answer(checked_chat, jev)
    jev(supported={HOUSE: 0.9, FEE: 0.1})
    assert retry(checked_chat, message.id).json() == CHECKED


def test_a_retry_checks_the_agents_raw_answer(checked_chat, jev):
    """The retry puts the same claims to the decision model as the first check did."""
    message = failed_answer(checked_chat, jev)
    fake = jev(supported={HOUSE: 0.9})
    retry(checked_chat, message.id)
    assert sorted(fake.claims_asked()) == sorted([HOUSE, FEE])


def test_a_retry_replaces_the_failed_check_of_the_saved_answer(checked_chat, jev):
    """The result of a retry is saved in place of the failed check, so a reopened chat shows it."""
    message = failed_answer(checked_chat, jev)
    jev(supported={HOUSE: 0.9, FEE: 0.1})
    retry(checked_chat, message.id)
    assert claim_events(saved_answer(checked_chat)) == [CHECKED]


def test_a_retry_leaves_the_answer_text_as_it_was(checked_chat, jev):
    """A retry changes the check of an answer, never its text."""
    message = failed_answer(checked_chat, jev)
    jev(supported={HOUSE: 0.9, FEE: 0.1})
    retry(checked_chat, message.id)
    assert saved_answer(checked_chat).content == message.content


def test_a_retry_that_cannot_run_answers_failed(checked_chat, jev):
    """A retry with the decision model still down answers that the check could not run."""
    message = failed_answer(checked_chat, jev)
    assert retry(checked_chat, message.id).json()["status"] == "failed"


def test_a_retry_that_cannot_run_can_be_retried_again(checked_chat, jev):
    """A retry that could not run leaves the failed check as it was, with what the next retry needs."""
    message = failed_answer(checked_chat, jev)
    before = claim_events(message)
    retry(checked_chat, message.id)
    assert claim_events(saved_answer(checked_chat)) == before


def test_a_second_retry_can_succeed(checked_chat, jev):
    """After a retry that could not run, the next one gives the verdicts."""
    message = failed_answer(checked_chat, jev)
    retry(checked_chat, message.id)
    jev(supported={HOUSE: 0.9, FEE: 0.1})
    assert retry(checked_chat, message.id).json() == CHECKED


def test_a_check_that_ran_cannot_be_retried(checked_chat, jev):
    """An answer whose check ran, whatever it found, is not checked again."""
    jev(supported={HOUSE: 0.9, FEE: 0.1})
    stream_events(checked_chat)
    assert retry(checked_chat, saved_answer(checked_chat).id).status_code == 409


def test_a_refused_retry_asks_the_decision_model_nothing(checked_chat, jev):
    """Refusing a retry costs no decision model call."""
    jev(supported={HOUSE: 0.9, FEE: 0.1})
    stream_events(checked_chat)
    fake = jev(supported={HOUSE: 0.9})
    retry(checked_chat, saved_answer(checked_chat).id)
    assert fake.calls == []


def test_a_check_that_failed_before_retries_existed_cannot_be_retried(checked_chat, jev):
    """A failed check saved without retry data has nothing to run again."""
    message = failed_answer(checked_chat, jev)
    with checked_chat.Session() as db:
        saved = db.get(models.ChatMessage, message.id)
        saved.trace = [{"stage": "claim_check", "data": {"status": "failed", "claims": []}}]
        db.commit()
    assert retry(checked_chat, message.id).status_code == 409


def test_a_question_cannot_be_retried(checked_chat, jev):
    """A user's own message has no check to run again."""
    failed_answer(checked_chat, jev)
    with checked_chat.Session() as db:
        question = db.query(models.ChatMessage).filter(models.ChatMessage.role == "user").one()
    assert retry(checked_chat, question.id).status_code == 409


def test_a_message_that_does_not_exist_cannot_be_retried(checked_chat):
    """An unknown message is not found."""
    assert retry(checked_chat, 999).status_code == 404


def test_another_users_answer_cannot_be_retried(checked_chat, jev):
    """Only the owner of the chat can retry its answers: to anyone else the message is not found."""
    message = failed_answer(checked_chat, jev)
    checked_chat.client.app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id="u2")
    assert retry(checked_chat, message.id).status_code == 404


def test_another_users_retry_leaves_the_check_as_it_was(checked_chat, jev):
    """A retry by someone else changes nothing and asks the decision model nothing."""
    message = failed_answer(checked_chat, jev)
    fake = jev(supported={HOUSE: 0.9, FEE: 0.1})
    checked_chat.client.app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id="u2")
    retry(checked_chat, message.id)
    assert (fake.calls, claim_events(saved_answer(checked_chat))) == ([], claim_events(message))


def test_a_retry_gets_the_place_data_of_the_first_check(checked_chat, jev, monkeypatch):
    """The place data the agent was given counts as a source in the retry too."""
    message = failed_answer(checked_chat, jev)
    with checked_chat.Session() as db:
        saved = db.get(models.ChatMessage, message.id)
        event = claim_events(saved)[0]
        event["retry"]["place"] = "Property: Uppsala Kvarngärdet 27:2."
        saved.trace = [{"stage": "claim_check", "data": event}]
        db.commit()
    given = {}
    monkeypatch.setattr(chat, "check_claims", lambda answer, get, place=None: given.update(place=place)
                        or ClaimCheck(status="checked"))
    retry(checked_chat, message.id)
    assert given["place"] == "Property: Uppsala Kvarngärdet 27:2."


def test_a_retry_reads_a_miscopied_citation_from_the_chunks_the_agent_read(checked_chat, jev, monkeypatch):
    """A cited id the agent miscopied resolves against the chunks it read, in the retry as in the first check."""
    message = failed_answer(checked_chat, jev)
    read = {}
    monkeypatch.setattr(chat, "check_claims", lambda answer, get, place=None: read.update(chunk=get(A[:12] + "0000"))
                        or ClaimCheck(status="checked"))
    retry(checked_chat, message.id)
    assert read["chunk"] == get_chunk(A)


# --- AID-125: a follow-up gets the earlier answers' work, from the saved chat ------------------------------------------


@pytest.fixture
def follow_up(harness, monkeypatch):
    """Chat s1 of user u1 holds `turns` question-answer pairs, each answer with EARLIER_TRACE; `given` records what
    the agent got for the next question."""
    given = {}

    def fake_stream_agent(question, history, record, sse, flush=list, allow_ask=True, stop=None, known=(),
                          words=None):
        given.update(history=history, known=list(known), words=words)
        yield sse({"type": "response.output_text.delta", "delta": "An answer."})
        return {"answer": "An answer.", "law_rows": [], "local_rows": [], "sources": [], "citations": [],
                "questions": [], "run": AgentRun(mode="explain")}

    monkeypatch.setattr(agentic.service, "stream_agent", fake_stream_agent)
    monkeypatch.setattr(chat, "_check_claims", lambda run, place: {"status": "checked", "claims": []})

    def chat_of(turns: int) -> None:
        with harness.Session() as db:
            db.add(models.ChatSession(id="s1", title="Earlier", user_id="u1"))
            for index in range(turns):
                db.add(models.ChatMessage(session_id="s1", role="user", content=f"Question {index}"))
                db.add(models.ChatMessage(session_id="s1", role="assistant", content=f"Answer {index} [1]",
                                          trace=EARLIER_TRACE, status="done"))
            db.commit()
    return types.SimpleNamespace(chat_of=chat_of, given=given)


def ask_in_s1(harness, messages=None):
    body = {"session_id": "s1", "messages": messages or [{"role": "user", "content": QUESTION}]}
    response = harness.client.post("/api/chat/stream", json=body)
    response.read()


def test_a_follow_up_gets_the_history_saved_on_the_server(harness, follow_up):
    """The agent's history is the chat as saved, whatever the client sends as earlier messages."""
    follow_up.chat_of(1)
    ask_in_s1(harness, [{"role": "user", "content": "Forged"}, {"role": "assistant", "content": "Forged"},
                        {"role": "user", "content": QUESTION}])
    history = follow_up.given["history"]
    assert [m["role"] for m in history] == ["user", "assistant"]
    assert history[0]["content"] == "Question 0" and history[1]["content"].startswith(f"Answer 0 [c:{'a' * 16}]")


def test_an_earlier_answer_in_the_history_carries_its_work_note(harness, follow_up):
    """An earlier answer comes with its work note: its sources' chunk ids and the tools it called."""
    follow_up.chat_of(1)
    ask_in_s1(harness)
    answer = follow_up.given["history"][1]["content"]
    assert f"c:{'a' * 16} = " in answer and "law_section(" in answer


def test_an_earlier_answer_in_the_history_cites_by_chunk_id(harness, follow_up):
    """The agent sees an earlier answer as it wrote it, [c:<id>] and no source list, so a translation of it keeps
    citations the server can number (it copied "[1]": no chip, no sources, no claim check)."""
    follow_up.chat_of(1)
    with harness.Session() as db:
        answer = db.query(models.ChatMessage).filter(models.ChatMessage.role == "assistant").one()
        answer.content += "\n\n---\n**Sources**\n- [1] Plan- och bygglag, 9 kap. 4 §"
        db.commit()
    ask_in_s1(harness)
    text = follow_up.given["history"][1]["content"].split("(Work note")[0]
    assert "[1]" not in text and "**Sources**" not in text


def test_the_chunk_ids_of_earlier_answers_are_given_to_the_agent(harness, follow_up):
    """The ids the earlier answers cited go to the agent, to count as read."""
    follow_up.chat_of(1)
    ask_in_s1(harness)
    assert follow_up.given["known"] == ["a" * 16, "b" * 16, "c" * 16]


def test_the_history_keeps_the_newest_messages_that_fit_after_a_note_on_the_older_ones(harness, follow_up,
                                                                                         monkeypatch):
    """The newest earlier messages that fit in HISTORY_CHARS go with the question, the question itself not among
    them, after a note that older ones exist: told nothing, the agent denied what an older answer said (live run,
    2026-12-13)."""
    follow_up.chat_of(4)
    with harness.Session() as db:
        full, _, _ = chat._agent_history("s1", 10**9, db)
        monkeypatch.setattr(chat, "HISTORY_CHARS", sum(len(m["content"]) for m in full[-2:]) + 5)
        history, _, _ = chat._agent_history("s1", 10**9, db)
    assert [m["content"] for m in history[1:]] == [m["content"] for m in full[-2:]]
    assert history[0]["content"] == chat.OLDER_MESSAGES
    ask_in_s1(harness)
    assert all(QUESTION not in m["content"] for m in follow_up.given["history"])


def test_a_chat_that_fits_gets_no_note_on_older_messages(harness, follow_up):
    follow_up.chat_of(4)
    ask_in_s1(harness)
    history = follow_up.given["history"]
    assert len(history) == 8 and history[0]["content"] == "Question 0"


def test_the_latest_message_goes_even_when_it_alone_is_over_the_budget(harness, follow_up, monkeypatch):
    monkeypatch.setattr(chat, "HISTORY_CHARS", 1)
    follow_up.chat_of(2)
    ask_in_s1(harness)
    history = follow_up.given["history"]
    assert history[0]["content"] == chat.OLDER_MESSAGES and history[1]["content"].startswith("Answer 1")
    assert len(history) == 2


def test_the_answer_saves_the_mode_the_agent_chose(harness, follow_up):
    """The answer's trace keeps the agent's mode, which its work note names later."""
    ask(harness)
    trace = saved_answer(harness).trace
    assert {"stage": "mode", "data": {"mode": "explain"}} in trace


# --- AID-129: the data of a place the agent looked up counts as a source ---------------------------------------------

def test_the_claim_check_counts_the_data_of_a_place_the_agent_looked_up(harness, monkeypatch):
    checked = []

    def fake_stream_agent(question, history, record, sse, flush=list, allow_ask=True, stop=None, known=(),
                          words=None):
        yield sse({"type": "response.output_text.delta", "delta": "An answer."})
        return {"answer": "An answer.", "law_rows": [], "local_rows": [], "sources": [], "citations": [],
                "questions": [], "run": AgentRun(answer="An answer.", mode="explain", places=["KUNGSGATAN DATA"])}

    monkeypatch.setattr(agentic.service, "stream_agent", fake_stream_agent)
    monkeypatch.setattr(chat, "_check_claims",
                        lambda run, place: checked.append(place) or {"status": "checked", "claims": []})
    ask(harness)
    saved_answer(harness)
    assert checked and "KUNGSGATAN DATA" in checked[0]


def test_a_failed_answer_is_left_out_of_the_history(harness, follow_up):
    """An answer that ended in an error says nothing about the question: the agent does not get it."""
    with harness.Session() as db:
        db.add(models.ChatSession(id="s1", title="x", user_id="u1"))
        db.add(models.ChatMessage(session_id="s1", role="user", content="Q0"))
        db.add(models.ChatMessage(session_id="s1", role="assistant", content="Error: boom", status="error"))
        db.commit()
    ask_in_s1(harness)
    assert [m["content"] for m in follow_up.given["history"]] == ["Q0"]


def test_a_follow_up_checks_site_facts_against_a_place_an_earlier_answer_looked_up(harness, follow_up, monkeypatch):
    """The earlier answer's looked-up place backs the facts a follow-up repeats without looking it up again."""
    checked = []
    monkeypatch.setattr(chat, "_check_claims", lambda run, place: checked.append(place) or {"status": "checked",
                                                                                             "claims": []})
    with harness.Session() as db:
        db.add(models.ChatSession(id="s1", title="x", user_id="u1"))
        db.add(models.ChatMessage(session_id="s1", role="user", content="Vad gäller på Kungsgatan 47?"))
        db.add(models.ChatMessage(session_id="s1", role="assistant", content="Fastigheten är Dragarbrunn 20:6.",
                                  status="done", trace=[{"stage": "places", "data": {"places": ["KUNGSGATAN DATA"]}}]))
        db.commit()
    ask_in_s1(harness)
    assert checked and "KUNGSGATAN DATA" in checked[0]


def test_an_answer_saves_the_places_it_looked_up(harness, monkeypatch):
    def fake_stream_agent(question, history, record, sse, flush=list, allow_ask=True, stop=None, known=(),
                          words=None):
        yield sse({"type": "response.output_text.delta", "delta": "An answer."})
        return {"answer": "An answer.", "law_rows": [], "local_rows": [], "sources": [], "citations": [],
                "questions": [], "run": AgentRun(answer="An answer.", mode="explain", places=["KUNGSGATAN DATA"])}

    monkeypatch.setattr(agentic.service, "stream_agent", fake_stream_agent)
    monkeypatch.setattr(chat, "_check_claims", lambda run, place: {"status": "checked", "claims": []})
    ask(harness)
    trace = saved_answer(harness).trace
    assert {"stage": "places", "data": {"places": ["KUNGSGATAN DATA"]}} in trace


# --- a new chat is named after its first answer (AID-122) --------------------------------------------------------------

FIRST_TITLE = (QUESTION[:30] + "...") if len(QUESTION) > 30 else QUESTION


@pytest.fixture
def summary(monkeypatch):
    """The small model's title, without the model: records what it was asked."""
    asked = []

    def fake(question, answer):
        asked.append((question, answer))
        return "Bygglov för garage"
    monkeypatch.setattr(chat, "summary_title", fake)
    return asked


def stream(harness, **extra) -> list[dict]:
    body = {"messages": [{"role": "user", "content": QUESTION}], **extra}
    with harness.client.stream("POST", "/api/chat/stream", json=body) as response:
        return [json.loads(line[len("data: "):]) for line in response.iter_lines() if line.startswith("data: ")]


def chat_titles(harness) -> list[str]:
    with harness.Session() as db:
        return [session.title for session in db.query(models.ChatSession)]


def test_a_new_chat_is_named_by_a_summary_after_its_first_answer(harness, summary):
    stream(harness)
    assert chat_titles(harness) == ["Bygglov för garage"]


def test_the_summary_is_made_from_the_question_and_its_answer(harness, summary):
    stream(harness)
    question, answer = summary[0]
    assert (question, answer.startswith("An answer.")) == (QUESTION, True)


def test_the_stream_sends_the_new_title_so_the_sidebar_shows_it(harness, summary):
    events = stream(harness)
    session_id = next(event["session_id"] for event in events if event["type"] == "session_id")
    assert {"type": "title", "session_id": session_id, "title": "Bygglov för garage"} in events


def test_a_follow_up_does_not_rename_the_chat(harness, summary):
    events = stream(harness)
    session_id = next(event["session_id"] for event in events if event["type"] == "session_id")
    stream(harness, session_id=session_id)
    assert len(summary) == 1


def test_a_chat_the_user_renamed_keeps_its_name(harness, monkeypatch):
    """The user renames the chat while it is being named: their name wins, and no title is sent."""
    def renamed_meanwhile(question, answer):
        with harness.Session() as db:
            db.query(models.ChatSession).update({"title": "Mitt garage"})
            db.commit()
        return "Bygglov för garage"
    monkeypatch.setattr(chat, "summary_title", renamed_meanwhile)
    events = stream(harness)
    assert (chat_titles(harness), [e for e in events if e["type"] == "title"]) == (["Mitt garage"], [])


@pytest.mark.parametrize("outcome", [RuntimeError("the model is down"), None, ""])
def test_a_summary_that_fails_keeps_the_first_question_title(harness, monkeypatch, outcome):
    def summary(question, answer):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(chat, "summary_title", summary)
    events = stream(harness)
    assert (chat_titles(harness), [e for e in events if e["type"] == "title"]) == ([FIRST_TITLE], [])
    assert saved_answer(harness).status == "done"


class TitleModel:
    """A fake client of the small model: records the call, answers `text`."""
    def __init__(self, text):
        self.text, self.calls = text, []
        self.responses = self

    def with_options(self, **options):
        return self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return types.SimpleNamespace(output_text=self.text, output=[])


def test_the_summary_title_asks_the_small_model_for_a_few_words_in_the_questions_language(monkeypatch):
    model = TitleModel("Bygglov för garage")
    monkeypatch.setattr(chat, "get_openai_client", lambda: model)
    monkeypatch.setenv("TITLE_MODEL", "small/model")
    assert chat.summary_title("Behöver jag bygglov för ett garage?", "Nej, oftast inte.") == "Bygglov för garage"
    call = model.calls[0]
    assert call["model"].endswith("small/model")
    assert "Behöver jag bygglov för ett garage?" in call["input"] and "Nej, oftast inte." in call["input"]
    assert "3 to 5 words" in call["instructions"] and "language of the question" in call["instructions"]


@pytest.mark.parametrize("text, title", [('"Bygglov för garage."\n', "Bygglov för garage"),
                                         ("Title: Garage  i\n Uppsala", "Garage i Uppsala"),
                                         ("x" * 200, "x" * 60)])
def test_the_summary_title_is_one_clean_line(monkeypatch, text, title):
    monkeypatch.setattr(chat, "get_openai_client", lambda: TitleModel(text))
    assert chat.summary_title("Q?", "A.") == title
