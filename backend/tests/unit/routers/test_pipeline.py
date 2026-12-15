"""routers.pipeline: the Pipeline page, built from the corpus files or read from the saved national page, and the
search test routes, on a fake corpus and a fake model."""

import importlib
import json
import threading
import time

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import agents.base
import llm
import models
import user_keys
from corpus import pdf_filter
from db.database import get_db
from dependencies import get_current_user
from localrag import service
from routers import pipeline
from tests.unit.localrag.fake_corpus import (
    PLAN_TEXT,
    PLANS,
    FakeCorpus,
    FakeModel,
    fail_on,
    law_chunk,
    plan_chunk,
)

SHARED_KEY = "sk-or-v1-" + "s" * 64
USER_KEY = "sk-or-v1-" + "u" * 64


@pytest.fixture
def no_corpus(tmp_path, monkeypatch):
    """An install without the corpus files: no check.json."""
    monkeypatch.setattr(pipeline, "DATA_DIR", tmp_path / "corpus")


@pytest.fixture
def local_corpus(tmp_path, monkeypatch):
    """The smallest corpus folder the page can be built from, with no document in it."""
    folder = tmp_path / "corpus"
    folder.mkdir()
    (folder / "check.json").write_text("{}")
    (folder / "municipalities.json").write_text("[]")
    monkeypatch.setattr(pipeline, "DATA_DIR", folder)
    monkeypatch.setattr(pipeline, "WEB_DIR", folder / "raw" / "web")
    monkeypatch.setattr(pipeline, "MUNICIPALITIES_PATH", folder / "municipalities.json")
    monkeypatch.setattr(pdf_filter, "DECISIONS_PATH", folder / "decisions.jsonl")
    return folder


# --- the page -----------------------------------------------------------------------------------------------------

def test_install_without_the_corpus_shows_the_national_snapshot(no_corpus, tmp_path, monkeypatch):
    """Corpus on Neon: no check.json here, so the page is the versioned one of the national corpus."""
    snapshot = tmp_path / "pipeline-national.json"
    snapshot.write_text(json.dumps({"corpus": "data", "steps": [], "snapshot": {"built": "2026-11-01"}}))
    monkeypatch.setattr(pipeline, "SNAPSHOT_PATH", snapshot)
    assert pipeline.pipeline(None)["snapshot"] == {"built": "2026-11-01"}


def test_machine_with_the_corpus_measures_it_live(local_corpus):
    """With a check.json here, the page is built from the corpus files and not read from the saved one."""
    result = pipeline.pipeline(None)
    assert (result["corpus"], "snapshot" in result) == (local_corpus.parent.name, False)


def marked_sections(steps):
    return [(step["id"], section["title"]) for step in steps for section in step["sections"]
            if section.get("search_test")]


SEARCH_QUALITY = [("tools", "Search quality (retrieval evaluation)")]


def test_the_page_built_here_marks_the_search_quality_section(local_corpus):
    """The view learns from the page which section holds the search test."""
    assert marked_sections(pipeline.pipeline(None)["steps"]) == SEARCH_QUALITY


def test_the_saved_national_page_marks_the_search_quality_section(no_corpus):
    """An install without the corpus files shows the saved page, and can still run the test."""
    assert marked_sections(pipeline.pipeline(None)["steps"]) == SEARCH_QUALITY


def test_the_steps_of_the_saved_page_are_numbered_one_to_six(no_corpus):
    """The costs never take a step number of their own."""
    assert [step["step"] for step in pipeline.pipeline(None)["steps"]] == [1, 2, 3, 4, 5, 6]


def test_the_rebuild_costs_sit_apart_from_the_steps(no_corpus):
    """The costs cover running every step: they come beside the steps, without a number, snapshot or not."""
    costs = pipeline.pipeline(None)["costs"]
    assert (costs["id"], "step" in costs) == ("costs", False)


def test_the_costs_card_leads_with_the_rebuild_time(no_corpus):
    """The card's key number is the approximate length of a full rebuild."""
    assert pipeline.pipeline(None)["costs"]["flow"]["value"].startswith("≈ ")


def test_the_costs_card_reads_the_versioned_timings(no_corpus):
    """The versioned file builds one section per table."""
    titles = [section["title"] for section in pipeline.pipeline(None)["costs"]["sections"]]
    assert titles == ["Each step on the laptop", "Full rebuild: the options", "Running it locally", "Updates",
                      "Price sources"]


def test_the_costs_tables_have_a_cell_per_column(no_corpus):
    """The view renders each table as it is."""
    sections = pipeline.pipeline(None)["costs"]["sections"]
    assert [section["title"] for section in sections
            if any(len(row) != len(section["table"]["columns"]) for row in section["table"]["rows"])] == []


def test_no_costs_file_no_costs_card(no_corpus, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "COSTS_PATH", tmp_path / "missing.json")
    assert pipeline.pipeline(None)["costs"] is None


# --- the search test ----------------------------------------------------------------------------------------------

class Api:
    """The Pipeline routes as a signed-in user calls them, on a fake corpus and a fake model. Clearing `gate` holds
    every model request until it is set again, which keeps a run going."""

    def __init__(self, monkeypatch):
        self.gate = threading.Event()
        self.gate.set()
        self.model = FakeModel(self._answer)
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(llm, "OpenAI", self.model)
        self.corpus = self.use_corpus(FakeCorpus([law_chunk("law"), plan_chunk("plan", text=PLAN_TEXT)]))
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        models.Base.metadata.create_all(self.engine, tables=[models.User.__table__, models.UserApiKey.__table__])
        self.sign_in("developer")
        app = FastAPI()
        app.include_router(pipeline.router, prefix="/api")
        app.dependency_overrides[get_db] = self._database
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(app, raise_server_exceptions=False)

    def _answer(self, request):
        assert self.gate.wait(5), "the test never released the model"
        return "Vad får man bygga här?"

    def _database(self):
        with Session(self.engine) as session:
            yield session

    def use_corpus(self, corpus):
        self.monkeypatch.setattr(service, "get_retriever", lambda: corpus)
        self.corpus = corpus
        return corpus

    def sign_in(self, role, user_id=None):
        user_id = user_id or role
        self.user = models.User(id=user_id, name=user_id, email=f"{user_id}@kth.se", role=role)

    def save_key(self, key):
        with Session(self.engine) as session:
            user_keys.save(session, self.user.id, key)

    def start(self, **body):
        return self.client.post("/api/pipeline/search-test", json=body)

    def read(self):
        return self.client.get("/api/pipeline/search-test")

    def finish(self):
        """The run once it is no longer running."""
        deadline = time.monotonic() + 5
        while True:
            response = self.read()
            assert response.status_code == 200, response.text
            if response.json()["status"] != "running":
                return response.json()
            assert time.monotonic() < deadline, "the run did not end"
            time.sleep(0.01)

    def run_to_the_end(self, chunks=2):
        response = self.start(chunks=chunks)
        assert response.status_code == 200, response.text
        return self.finish()


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", SHARED_KEY)
    monkeypatch.delenv("OPENROUTER_KEY", raising=False)
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(agents.base, "OPENAI_CHAT_MODEL", "test/chat-model")
    # The one run lives in the process: reloading gives each test a backend that has just started
    importlib.reload(pipeline)
    api = Api(monkeypatch)
    yield api
    api.gate.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:  # let a run's thread end before the fakes are removed
        response = api.read()
        if response.status_code != 200 or not response.json() or response.json()["status"] != "running":
            break
        time.sleep(0.01)


def test_starting_answers_at_once_with_a_running_run_of_40_chunks(api):
    """The start does not wait for the run, and samples 40 chunks unless told otherwise."""
    api.gate.clear()
    response = api.start()
    body = response.json()
    assert (response.status_code, body["status"], body["chunks"], body["result"]) == (200, "running", 40, None)


def test_a_run_samples_the_number_of_chunks_asked_for(api):
    """The number typed is the number drawn."""
    run_state = api.run_to_the_end(chunks=1)
    assert (run_state["chunks"], run_state["sampled"], run_state["chunks_done"]) == (1, 1, 1)


@pytest.mark.parametrize("number", [0, 201])
def test_a_number_of_chunks_outside_1_to_200_is_refused(api, number):
    """Nothing is started."""
    assert api.start(chunks=number).status_code == 422


@pytest.mark.parametrize("number", [1, 200])
def test_the_limits_of_1_and_200_chunks_are_accepted(api, number):
    """Both limits are included."""
    assert api.run_to_the_end(chunks=number)["status"] == "done"


def test_a_finished_run_is_done_without_a_message(api):
    """A run that ends well has nothing to explain."""
    run_state = api.run_to_the_end()
    assert (run_state["status"], run_state["message"]) == ("done", None)


@pytest.mark.parametrize("part", ["rows", "misses"])
def test_a_finished_run_holds_the_table_and_the_misses(api, part):
    """The result is read with the run."""
    assert part in api.run_to_the_end()["result"]


def test_a_finished_run_counts_its_questions(api):
    """Every question searched is counted."""
    assert api.run_to_the_end()["questions_done"] == 7


def test_the_result_can_be_read_again(api):
    """Reading does not consume the run."""
    first = api.run_to_the_end()
    assert api.read().json() == first == api.read().json()


@pytest.fixture
def half_done(api):
    """A run of two chunks held while the model works on the second, as the page reads it then."""
    api.gate.clear()
    held = threading.Event()

    def answer(request):
        if len(api.model.requests) > 1:
            held.set()
            assert api.gate.wait(5)
        return "Vad får man bygga här?"

    api.model.answer = answer
    assert api.start(chunks=2).status_code == 200
    assert held.wait(5), "the second chunk was never reached"
    return api.read().json()


def test_progress_can_be_read_while_the_run_goes(half_done):
    """The page sees how far the run is before it ends."""
    assert (half_done["status"], half_done["sampled"], half_done["chunks_done"]) == ("running", 2, 1)


def test_a_running_run_counts_the_questions_searched_so_far(half_done):
    """The first chunk's questions are already counted."""
    assert half_done["questions_done"] > 0


def test_a_running_run_has_no_result_yet(half_done):
    """No partial result is shown."""
    assert half_done["result"] is None


def test_a_second_start_while_one_runs_is_refused(api):
    """One run at a time."""
    api.gate.clear()
    api.start(chunks=1)
    second = api.start(chunks=2)
    assert (second.status_code, second.json()["detail"]) == (409, "A search test is already running")


def test_a_refused_start_leaves_the_running_run_alone(api):
    """The first run goes on to its end."""
    api.gate.clear()
    api.start(chunks=1)
    api.start(chunks=2)
    api.gate.set()
    run_state = api.finish()
    assert (run_state["status"], run_state["chunks"]) == ("done", 1)


def test_a_finished_run_is_replaced_by_the_next(api):
    """Only the latest run is kept."""
    api.run_to_the_end(chunks=1)
    assert api.run_to_the_end(chunks=2)["chunks"] == 2


def test_a_failed_run_is_replaced_by_the_next(api):
    """A failure does not block another start, which reads the corpus connected then."""
    api.use_corpus(FakeCorpus([]))
    api.run_to_the_end()
    api.use_corpus(FakeCorpus(PLANS))
    assert api.run_to_the_end()["status"] == "done"


def test_before_any_start_there_is_no_run(api):
    """A backend that has run nothing answers null."""
    response = api.read()
    assert (response.status_code, response.json()) == (200, None)


def test_every_owner_and_developer_reads_the_same_run(api):
    """The run is not private to the one who started it."""
    started = api.run_to_the_end()
    api.sign_in("owner")
    assert api.read().json() == started


def test_a_user_cannot_start_a_run(api):
    """A plain user gets 403."""
    api.sign_in("user")
    assert api.start(chunks=1).status_code == 403


def test_a_user_cannot_read_a_run(api):
    """A plain user gets 403."""
    api.sign_in("user")
    assert api.read().status_code == 403


@pytest.mark.parametrize("role", ["owner", "developer"])
def test_owners_and_developers_can_start_and_read_a_run(api, role):
    """Staff get through."""
    api.sign_in(role)
    assert api.run_to_the_end(chunks=1)["status"] == "done"


@pytest.mark.parametrize("chunks, readable", [([], True), (PLANS, False)], ids=["empty", "unreachable"])
def test_an_empty_or_unreachable_corpus_fails_the_run_without_a_result(api, chunks, readable):
    """The run stops and shows no partial result."""
    api.use_corpus(FakeCorpus(chunks, readable=readable))
    run_state = api.run_to_the_end()
    assert (run_state["status"], run_state["result"]) == ("failed", None)


@pytest.mark.parametrize("chunks, readable", [([], True), (PLANS, False)], ids=["empty", "unreachable"])
def test_an_empty_or_unreachable_corpus_says_why_the_run_failed(api, chunks, readable):
    """The message names the corpus."""
    api.use_corpus(FakeCorpus(chunks, readable=readable))
    assert "corpus" in api.run_to_the_end()["message"]


def test_a_corpus_that_cannot_be_opened_fails_the_run_with_a_message(api):
    """A retriever that cannot be built is reported as an unreadable corpus."""
    def unopenable():
        raise FileNotFoundError("no store")

    api.monkeypatch.setattr(service, "get_retriever", unopenable)
    assert api.run_to_the_end()["message"] == "The corpus cannot be read. The backend log has the reason."


def test_a_corpus_failure_never_shows_the_drivers_text_on_the_page(api):
    """Host, user and SQL of a database error stay in the log."""
    def unopenable():
        raise ConnectionError('connection to server at "db.internal" (10.0.0.5) failed: password for "pyrmit"')

    api.monkeypatch.setattr(service, "get_retriever", unopenable)
    assert "db.internal" not in api.run_to_the_end()["message"]


def refuse_the_client(api, error):
    """Makes building the AI client fail: `error` gets the key it was built with."""
    def refuse(api_key=None, **settings):
        raise error(api_key)

    api.monkeypatch.setattr(llm, "OpenAI", refuse)


def test_a_failure_without_a_message_is_named_by_its_type(api):
    """The page always has something to show."""
    refuse_the_client(api, lambda api_key: RuntimeError())
    assert api.run_to_the_end()["message"] == "RuntimeError"


def test_a_thread_stopped_by_more_than_an_exception_still_leaves_the_run_failed(api):
    """A run is never left "running" for good, which would refuse every later start."""
    refuse_the_client(api, lambda api_key: SystemExit())
    assert api.run_to_the_end()["status"] == "failed"


def test_the_failure_message_says_what_went_wrong(api):
    """The error's own words reach the page."""
    refuse_the_client(api, lambda api_key: RuntimeError("the provider is down"))
    assert "the provider is down" in api.run_to_the_end()["message"]


@pytest.mark.parametrize("key", [USER_KEY, SHARED_KEY], ids=["saved", "shared"])
def test_the_failure_message_never_shows_an_api_key(api, key):
    """A key quoted by an error is removed before the page reads it."""
    api.save_key(USER_KEY)
    refuse_the_client(api, lambda api_key: RuntimeError(f"rejected {api_key} and {SHARED_KEY}"))
    assert key not in api.run_to_the_end()["message"]


def test_the_ai_requests_use_the_callers_saved_key(api):
    """Whoever saved a key pays for their run's questions."""
    api.save_key(USER_KEY)
    api.run_to_the_end()
    assert set(api.model.client_keys) == {USER_KEY}


def test_the_question_embeddings_use_the_callers_saved_key(api):
    """The searches of the run embed on the same key."""
    api.save_key(USER_KEY)
    api.run_to_the_end()
    assert set(api.corpus.keys_seen) == {USER_KEY}


def test_without_a_saved_key_the_shared_key_pays_for_the_questions(api):
    """No key of one's own means the shared one."""
    api.run_to_the_end()
    assert set(api.model.client_keys) == {SHARED_KEY}


def test_without_a_saved_key_the_shared_key_pays_for_the_embeddings(api):
    """The searches fall back to the shared key too."""
    api.run_to_the_end()
    assert set(api.corpus.keys_seen) == {SHARED_KEY}


def test_the_chat_model_writes_the_questions(api):
    """The model is the one LLM_MODEL names."""
    api.run_to_the_end()
    assert {request["model"] for request in api.model.requests} == {"test/chat-model"}


def test_the_result_of_a_run_counts_its_skipped_chunks(api):
    """A chunk the model failed on shows in the finished run."""
    api.model.answer = fail_on(PLAN_TEXT)
    run_state = api.run_to_the_end()
    assert (run_state["status"], run_state["result"]["skipped"]) == ("done", 1)


def test_a_run_whose_every_request_fails_ends_failed_with_the_reason(api):
    """A bad key or no credits is shown as the reason, not as a finished run with an empty table."""
    def refuse(request):
        raise RuntimeError("Payment required: no credits left")

    api.model.answer = refuse
    run_state = api.run_to_the_end()
    assert (run_state["status"], run_state["result"], "no credits left" in run_state["message"]) == ("failed", None, True)


def test_the_snapshot_command_writes_the_page_with_its_build_date(local_corpus, tmp_path, monkeypatch):
    """`python -m routers.pipeline --snapshot` saves the page of this corpus, marked as a snapshot of it."""
    target = tmp_path / "pipeline-national.json"
    monkeypatch.setattr(pipeline, "SNAPSHOT_PATH", target)
    result = pipeline._write_snapshot()
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert (saved["snapshot"]["corpus"], saved["snapshot"]["corpus"] == result["corpus"]) == (local_corpus.parent.name, True)
