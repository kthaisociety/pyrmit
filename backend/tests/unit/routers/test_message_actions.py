"""
Message actions (AID-79): stop an answer being generated, rate a finished answer, regenerate the last answer.

Runs against a temporary SQLite database with a fake, slow LLM: no network, no Neon.
"""

import json
import os
import threading
import time
import types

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

import agentic.agent
import agentic.service
import models
from agentic.agent import AgentRun
from agents.base import BaseRAGAgent
from db.database import get_db
from dependencies import get_current_user
from routers import chat

ANSWER_PARTS = [f"part{i} " for i in range(20)]
QUESTION = "Hur söker man bygglov?"


class FakeModel:
    """A streamed answer of 20 parts, `delay` s apart (slow for the stop tests); each answer starts with the number of
    the call. `writing` is set once the answer has sent a few parts."""

    def __init__(self):
        self.answers, self.delay, self.writing = 0, 0.0, threading.Event()

    def __call__(self, client, **kwargs):
        if not kwargs.get("stream"):
            return types.SimpleNamespace(output_text="What is the building permit process?", usage=None)
        self.answers += 1
        number = self.answers

        def events():
            yield types.SimpleNamespace(type="response.output_text.delta", delta=f"answer{number} ")
            for index, part in enumerate(ANSWER_PARTS):
                time.sleep(self.delay)
                yield types.SimpleNamespace(type="response.output_text.delta", delta=part)
                if index == 2:
                    self.writing.set()
            yield types.SimpleNamespace(type="response.completed", response=types.SimpleNamespace(usage=None))
        return events()


@pytest.fixture
def app(monkeypatch, tmp_path):
    # A file, so each session has its own connection: with one shared in-memory connection, a session the test closes
    # rolls back the worker's last save before it commits, and the answer stays "stopping"
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
    tables = [models.User.__table__, models.ChatSession.__table__, models.ChatMessage.__table__]
    models.Base.metadata.create_all(engine, tables=tables)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add_all([models.User(id="u1", name="Test", email="test@example.com"),
                    models.User(id="u2", name="Other", email="other@example.com")])
        db.commit()

    model = FakeModel()
    monkeypatch.setattr(chat, "SessionLocal", Session)
    monkeypatch.setattr(chat, "create_chat_completion", model)
    monkeypatch.setattr(chat, "recorded_chat_completion", lambda recorder, client, **kw: model(client, **kw))
    monkeypatch.setattr(chat, "get_openai_client", lambda: object())
    monkeypatch.setattr(BaseRAGAgent, "_embed", lambda self, text: [0.0])
    monkeypatch.setattr(BaseRAGAgent, "_retrieve_debug_rows_from_embedding",
                        lambda self, embedding, k=5: [{"source": "PBL", "chunk_index": 0, "distance": 0.1,
                                                       "content": "Det krävs bygglov.", "preview": ""}])

    api = FastAPI()
    api.include_router(chat.router, prefix="/api")

    def db_override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    api.dependency_overrides[get_db] = db_override
    api.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id="u1")
    return types.SimpleNamespace(client=TestClient(api), Session=Session, model=model)


def events_of(response) -> list[dict]:
    return [json.loads(line[len("data: "):]) for line in response.iter_lines() if line.startswith("data: ")]


def ask(app, body=None) -> list[dict]:
    """Ask a question and read the whole stream."""
    body = body or {"messages": [{"role": "user", "content": QUESTION}], "session_id": None}
    with app.client.stream("POST", "/api/chat/stream", json=body) as response:
        assert response.status_code == 200, response.read()
        return events_of(response)


def messages(app, session_id=None) -> list[models.ChatMessage]:
    with app.Session() as db:
        query = db.query(models.ChatMessage)
        if session_id:
            query = query.filter(models.ChatMessage.session_id == session_id)
        return query.order_by(models.ChatMessage.id).all()


def wait_until_finished(app, message_id, timeout=15) -> models.ChatMessage:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with app.Session() as db:
            message = db.get(models.ChatMessage, message_id)
            if message.status not in chat.GENERATING:
                return message
        time.sleep(0.1)
    raise AssertionError("the answer never finished")


def answered(app) -> tuple[str, models.ChatMessage]:
    """A chat with one finished answer: (session id, the answer)."""
    events = ask(app)
    session_id = next(e["session_id"] for e in events if e["type"] == "done")
    return session_id, wait_until_finished(app, messages(app, session_id)[-1].id)


def while_streaming(app, during) -> tuple[list[dict], models.ChatMessage]:
    """Ask a slow question in another thread (the test client reads a stream whole), call `during(answer_id)` once the
    answer is being written, then return the stream's events and the saved message once it is finished."""
    app.model.delay = 0.15
    result = {}
    asking = threading.Thread(target=lambda: result.update(events=ask(app)))
    asking.start()
    assert app.model.writing.wait(10)
    answer_id = messages(app)[-1].id
    during(answer_id)
    asking.join(15)
    return result["events"], wait_until_finished(app, answer_id)


def stop_while_streaming(app) -> tuple[list[dict], models.ChatMessage]:
    def stop(answer_id):
        assert app.client.post(f"/api/chat/messages/{answer_id}/stop").json()["status"] == "stopping"
    return while_streaming(app, stop)


# --- the stream names its messages -------------------------------------------------------------------------------------

def ids_event(events: list[dict]) -> dict:
    return next(event for event in events if event["type"] == "message_ids")


def test_the_stream_names_the_saved_messages_right_after_the_session(app):
    events = ask(app)
    question, answer = messages(app)
    assert [event["type"] for event in events[:2]] == ["session_id", "message_ids"]
    assert events[1] == {"type": "message_ids", "user_message_id": question.id, "assistant_message_id": answer.id}


# --- stop --------------------------------------------------------------------------------------------------------------

def test_a_stopped_answer_keeps_its_partial_text(app):
    _, message = stop_while_streaming(app)
    assert message.status == "stopped"
    assert message.content.startswith("answer1 part0 part1")
    assert "part19" not in message.content


def test_a_stopped_stream_ends_with_stopped_instead_of_done(app):
    events, _ = stop_while_streaming(app)
    kinds = [e["type"] for e in events]
    assert kinds[-1] == "stopped"
    assert "done" not in kinds


def test_a_stopped_answer_keeps_its_trace(app):
    _, message = stop_while_streaming(app)
    assert any(event["stage"] == "retrieval" for event in message.trace)


def test_a_stop_asked_from_another_worker_process_is_seen(app):
    """No in-process flag (the stop reached another worker): the "stopping" status read at a save stops the answer."""
    def mark_stopping(answer_id):
        with app.Session() as db:
            db.get(models.ChatMessage, answer_id).status = "stopping"
            db.commit()

    events, message = while_streaming(app, mark_stopping)
    assert message.status == "stopped"
    assert "part19" not in message.content
    assert events[-1]["type"] == "stopped"


def test_stopping_a_finished_answer_changes_nothing(app):
    _, message = answered(app)
    response = app.client.post(f"/api/chat/messages/{message.id}/stop")
    assert response.json() == {"id": message.id, "status": "done"}
    assert wait_until_finished(app, message.id).content == message.content


def test_another_users_answer_cannot_be_stopped(app):
    with app.Session() as db:
        db.add(models.ChatSession(id="s2", title="Theirs", user_id="u2"))
        db.add(models.ChatMessage(id=50, session_id="s2", role="assistant", content="…", status="streaming"))
        db.commit()
    assert app.client.post("/api/chat/messages/50/stop").status_code == 404
    with app.Session() as db:
        assert db.get(models.ChatMessage, 50).status == "streaming"


def test_a_question_cannot_be_stopped(app):
    session_id, _ = answered(app)
    question = messages(app, session_id)[0]
    assert app.client.post(f"/api/chat/messages/{question.id}/stop").status_code == 404


def test_closing_the_agents_stream_stops_the_agent_at_its_next_event(monkeypatch):
    """A stopped answer makes no more model calls: the agent's thread fails at its next event once nobody reads it."""
    from types import SimpleNamespace

    reached, finished = [], threading.Event()

    def run_agent(*args, on_event, **kwargs):
        try:
            on_event({"type": "tool_call", "name": "search", "input": "{}"})
            time.sleep(0.3)  # the stream is closed meanwhile
            on_event({"type": "tool_result", "name": "search", "result": "", "chunks": 0, "ms": 1})
            reached.append("after the stop")
            return AgentRun(answer="Svar.")
        finally:
            finished.set()

    monkeypatch.setattr(agentic.agent, "run_agent", run_agent)
    monkeypatch.setattr(agentic.service, "get_tools", lambda: SimpleNamespace(get_chunk=lambda chunk_id: None))
    stream = agentic.service.stream_agent("q", [], lambda **call: None, json.dumps)
    next(stream)
    stream.close()
    assert finished.wait(5)
    assert reached == []


# --- rating ------------------------------------------------------------------------------------------------------------

def test_an_answer_can_be_rated(app):
    _, message = answered(app)
    response = app.client.put(f"/api/chat/messages/{message.id}/rating", json={"rating": 1})
    assert response.json() == {"id": message.id, "rating": 1}


def test_a_rating_comes_back_with_the_chat(app):
    """Saved with the message: a reload or another device shows it."""
    session_id, message = answered(app)
    app.client.put(f"/api/chat/messages/{message.id}/rating", json={"rating": -1})
    history = app.client.get(f"/api/sessions/{session_id}").json()
    assert [m["rating"] for m in history] == [None, -1]


def test_a_rating_can_be_changed_and_cleared(app):
    _, message = answered(app)
    url = f"/api/chat/messages/{message.id}/rating"
    app.client.put(url, json={"rating": 1})
    assert app.client.put(url, json={"rating": -1}).json()["rating"] == -1
    assert app.client.put(url, json={"rating": None}).json()["rating"] is None
    with app.Session() as db:
        assert db.get(models.ChatMessage, message.id).rating is None


def test_a_stopped_answer_can_be_rated(app):
    _, message = stop_while_streaming(app)
    assert app.client.put(f"/api/chat/messages/{message.id}/rating", json={"rating": 1}).status_code == 200


@pytest.mark.parametrize("rating", [0, 2, 5, "up"])
def test_only_thumbs_up_or_down_is_a_rating(app, rating):
    _, message = answered(app)
    assert app.client.put(f"/api/chat/messages/{message.id}/rating", json={"rating": rating}).status_code == 422


def test_another_users_answer_cannot_be_rated(app):
    with app.Session() as db:
        db.add(models.ChatSession(id="s2", title="Theirs", user_id="u2"))
        db.add(models.ChatMessage(id=50, session_id="s2", role="assistant", content="Svar.", status="done"))
        db.commit()
    assert app.client.put("/api/chat/messages/50/rating", json={"rating": -1}).status_code == 404
    with app.Session() as db:
        assert db.get(models.ChatMessage, 50).rating is None


def test_a_missing_message_cannot_be_rated(app):
    assert app.client.put("/api/chat/messages/999/rating", json={"rating": 1}).status_code == 404


@pytest.mark.parametrize(("role", "status"), [("user", None), ("assistant", "streaming"),
                                              ("assistant", "stopping"), ("assistant", "error")])
def test_only_a_finished_answer_can_be_rated(app, role, status):
    with app.Session() as db:
        db.add(models.ChatSession(id="s1", title="Mine", user_id="u1"))
        db.add(models.ChatMessage(id=50, session_id="s1", role=role, content="…", status=status))
        db.commit()
    assert app.client.put("/api/chat/messages/50/rating", json={"rating": 1}).status_code == 409


# --- regenerate --------------------------------------------------------------------------------------------------------

def regenerate(app, session_id, question=QUESTION):
    body = {"messages": [{"role": "user", "content": question}], "session_id": session_id, "regenerate": True}
    return app.client.post("/api/chat/stream", json=body)


def test_regenerating_replaces_the_last_answer(app):
    session_id, _ = answered(app)
    events = events_of(regenerate(app, session_id))
    question, answer = messages(app, session_id)
    assert (question.role, question.content) == ("user", QUESTION)  # the question is not saved a second time
    assert wait_until_finished(app, answer.id).content.startswith("answer2 ")
    assert ids_event(events)["assistant_message_id"] == answer.id
    assert ids_event(events)["user_message_id"] == question.id


def test_regenerating_drops_the_old_answers_rating(app):
    session_id, first = answered(app)
    app.client.put(f"/api/chat/messages/{first.id}/rating", json={"rating": -1})
    events_of(regenerate(app, session_id))
    assert messages(app, session_id)[-1].rating is None


def test_a_failed_answer_can_be_retried(app):
    session_id, first = answered(app)
    with app.Session() as db:
        db.get(models.ChatMessage, first.id).status = "error"
        db.commit()
    assert regenerate(app, session_id).status_code == 200
    assert len(messages(app, session_id)) == 2


def test_an_answer_being_generated_cannot_be_regenerated(app):
    session_id, first = answered(app)
    with app.Session() as db:
        db.get(models.ChatMessage, first.id).status = "streaming"
        db.commit()
    assert regenerate(app, session_id).status_code == 409


def test_only_the_last_question_can_be_regenerated(app):
    session_id, _ = answered(app)
    assert regenerate(app, session_id, question="Another question").status_code == 409
    assert len(messages(app, session_id)) == 2


def test_a_new_chat_has_nothing_to_regenerate(app):
    assert regenerate(app, None).status_code == 400
    assert messages(app) == []


def test_another_users_answer_cannot_be_regenerated(app):
    with app.Session() as db:
        db.add(models.ChatSession(id="s2", title="Theirs", user_id="u2"))
        db.add_all([models.ChatMessage(session_id="s2", role="user", content=QUESTION),
                    models.ChatMessage(session_id="s2", role="assistant", content="Svar.", status="done")])
        db.commit()
    assert regenerate(app, "s2").status_code == 404
    assert len(messages(app, "s2")) == 2


def test_a_stop_reaches_the_agent_while_its_reader_waits(monkeypatch):
    """The reader is blocked waiting for the agent's next event (a tool call running, a model turn): the stop flag
    still fails the agent at that event, so it starts no new model turn."""
    from types import SimpleNamespace

    stop, reached, finished = threading.Event(), [], threading.Event()

    def run_agent(*args, on_event, **kwargs):
        try:
            on_event({"type": "tool_call", "name": "search", "input": "{}"})
            assert stop.wait(5)  # the tool runs while the user stops the answer
            on_event({"type": "tool_result", "name": "search", "result": "", "chunks": 0, "ms": 1})
            reached.append("a new model turn")
            return AgentRun(answer="Svar.")
        finally:
            finished.set()

    monkeypatch.setattr(agentic.agent, "run_agent", run_agent)
    monkeypatch.setattr(agentic.service, "get_tools", lambda: SimpleNamespace(get_chunk=lambda chunk_id: None))
    stream = agentic.service.stream_agent("q", [], lambda **call: None, json.dumps, stop=stop)
    next(stream)
    raised = []

    def wait_for_the_next_event():
        try:
            next(stream, None)
        except agentic.service.AgentStopped:
            raised.append(True)

    waiting = threading.Thread(target=wait_for_the_next_event, daemon=True)
    waiting.start()
    stop.set()
    assert finished.wait(5)
    waiting.join(5)
    assert reached == []
    assert raised == [True]


def test_an_agent_answer_stopped_mid_tool_call_is_saved_as_stopped(app, monkeypatch, caplog):
    """The agent fails with AgentStopped at its next event: the answer is "stopped", not an error, and no failure is
    logged."""
    def stream_agent(question, history, record, sse, flush=list, allow_ask=True, stop=None, known=(), words=None):
        yield sse({"type": "tool_call", "name": "search", "input": "{}"})
        assert stop.wait(10)
        raise agentic.service.AgentStopped

    monkeypatch.setattr(chat, "agent_enabled", lambda: True)
    monkeypatch.setattr(agentic.service, "stream_agent", stream_agent)
    result = {}
    asking = threading.Thread(target=lambda: result.update(events=ask(app)))
    asking.start()
    deadline = time.time() + 10
    while time.time() < deadline and not (messages(app) and messages(app)[-1].role == "assistant"):
        time.sleep(0.05)
    answer_id = messages(app)[-1].id
    time.sleep(0.3)  # the tool call is under way
    assert app.client.post(f"/api/chat/messages/{answer_id}/stop").json()["status"] == "stopping"
    asking.join(15)
    message = wait_until_finished(app, answer_id)
    assert message.status == "stopped"
    assert [e["type"] for e in result["events"]][-1] == "stopped"
    assert "error" not in [e["type"] for e in result["events"]]
    assert "Stream generation failed" not in caplog.text
