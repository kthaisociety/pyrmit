"""agentic/service.py: what the chat router gets back from an agent run (fake agent, no corpus)."""

import json
from types import SimpleNamespace

import agentic.agent
import agentic.service
from agentic.agent import AgentRun, AskedQuestion


def test_the_agent_service_returns_the_card_of_the_run(monkeypatch):
    """stream_agent hands the router the run's questions as plain data."""
    run = AgentRun(answer="What will the building be used for?",
                   questions=[AskedQuestion("What will the building be used for?", ["A permanent home"])])
    monkeypatch.setattr(agentic.agent, "run_agent", lambda *args, **kwargs: run)
    monkeypatch.setattr(agentic.service, "get_tools", lambda: SimpleNamespace(get_chunk=lambda chunk_id: None))
    stream = agentic.service.stream_agent("q", [], lambda **call: None, json.dumps)
    try:
        while True:
            next(stream)
    except StopIteration as done:
        outcome = done.value
    assert outcome["questions"] == [{"question": "What will the building be used for?",
                                     "options": ["A permanent home"]}]


def test_an_off_topic_reply_shows_no_sources(monkeypatch):
    """A reply in the off_topic mode lists no retrieval rows, also when the agent searched before declining."""
    chunk = {"chunk_id": "a" * 16, "kind": "law", "text": "Text", "header": "PBL", "title": "PBL"}
    run = AgentRun(answer="Det ligger utanför vad jag hjälper till med.", mode="off_topic", seen_chunks=["a" * 16])
    monkeypatch.setattr(agentic.agent, "run_agent", lambda *args, **kwargs: run)
    monkeypatch.setattr(agentic.service, "get_tools", lambda: SimpleNamespace(get_chunk=lambda chunk_id: chunk))
    stream = agentic.service.stream_agent("Får jag ROT-avdrag?", [], lambda **call: None, json.dumps)
    try:
        while True:
            next(stream)
    except StopIteration as done:
        outcome = done.value
    assert (outcome["law_rows"], outcome["local_rows"]) == ([], [])


def test_the_agent_runs_on_the_users_own_key(monkeypatch):
    """The agent's thread keeps the request's OpenRouter key (#108): its model calls are billed to the user."""
    import llm

    keys = []

    def run_agent(*args, **kwargs):
        keys.append(llm.openrouter_api_key())
        return AgentRun(answer="Svar.")

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-shared")
    monkeypatch.setattr(agentic.agent, "run_agent", run_agent)
    monkeypatch.setattr(agentic.service, "get_tools", lambda: SimpleNamespace(get_chunk=lambda chunk_id: None))
    with llm.openrouter_key("sk-or-user"):
        for _ in agentic.service.stream_agent("q", [], lambda **call: None, json.dumps):
            pass
    assert keys == ["sk-or-user"]


# --- AID-125: an earlier answer's work note, for the follow-ups --------------------------------------------------

def tool_call(tool: str, arguments: dict) -> dict:
    return {"stage": "call", "data": {"kind": "tool", "tool": tool, "input": json.dumps(arguments),
                                      "name": f"{tool}(...)"}}


EARLIER_TRACE = [
    {"stage": "intent", "data": {"route": "agent"}},
    {"stage": "place", "data": {"pin": {"lat": 59.85, "lon": 17.64, "label": "Uppsala Kungsängen 7:8"}}},
    tool_call("search", {"query": "attefallshus bygglov"}),
    tool_call("law_section", {"law": "PBL", "section": "9 kap. 4 §"}),
    {"stage": "mode", "data": {"mode": "explain"}},
    {"stage": "citations", "data": {"items": [
        {"n": 1, "label": "Plan- och bygglag, 9 kap. 4 §", "chunks": [{"chunk_id": "a" * 16}]},
        {"n": 2, "label": "0380 – Taxa", "chunks": [{"chunk_id": "b" * 16}, {"chunk_id": "c" * 16}]}]}},
]


def test_a_work_note_names_each_source_by_its_chunk_ids_and_the_number_the_user_sees():
    """The note gives each source's chunk ids first, with its label and the [n] the user sees for it."""
    note, _ = agentic.service.work_note(EARLIER_TRACE)
    assert f"c:{'a' * 16} = Plan- och bygglag, 9 kap. 4 § (shown as [1])" in note
    assert f"c:{'b' * 16}, c:{'c' * 16} = 0380 – Taxa (shown as [2])" in note


# --- an earlier answer in the agent's own citation form (follow-ups that translate lost their citations) ----------

EARLIER_ANSWER = ("PBL 9 kap. 4 § allows it [1]. The fee is set by the taxa [2; PBL 12 kap. 8 §]. See [3].\n\n"
                  "---\n**Sources**\n- [1] Plan- och bygglag, 9 kap. 4 §\n- [2] 0380 – Taxa")


def test_an_earlier_answer_cites_its_sources_by_chunk_id_again():
    """Each [n] of an earlier answer goes back to the [c:<id>] the agent wrote, so a follow-up that copies the text
    (a translation, a summary) cites in the form the server numbers: copied as "[1]", it showed no chip, no sources
    and no claim check (live chat, 2026-12-14)."""
    text = agentic.service.cited_text(EARLIER_ANSWER, EARLIER_TRACE)
    assert f"allows it [c:{'a' * 16}]." in text
    assert f"[c:{'b' * 16}, c:{'c' * 16}; PBL 12 kap. 8 §]" in text


def test_an_earlier_answer_loses_the_source_list_the_server_appended():
    """The server appends the numbered source list to every answer: the agent copied it into its own answer."""
    text = agentic.service.cited_text(EARLIER_ANSWER, EARLIER_TRACE)
    assert "**Sources**" not in text and text.endswith("See [3].")


def test_an_earlier_answer_without_citations_stays_as_it_was():
    """Without a citations event (an older answer, a RAG answer) nothing says what [n] stands for: the text stays."""
    assert agentic.service.cited_text(EARLIER_ANSWER, []) == EARLIER_ANSWER
    assert agentic.service.cited_text(EARLIER_ANSWER, None) == EARLIER_ANSWER


def test_a_work_note_returns_the_chunk_ids_it_names():
    """The ids of the earlier answer's sources come back with the note, to count as read."""
    _, ids = agentic.service.work_note(EARLIER_TRACE)
    assert ids == ["a" * 16, "b" * 16, "c" * 16]


def test_a_work_note_names_the_tools_called_with_their_arguments():
    """Each tool call of the earlier answer is listed with what it asked, so a follow-up need not call it again."""
    note, _ = agentic.service.work_note(EARLIER_TRACE)
    assert 'search({"query": "attefallshus bygglov"})' in note
    assert 'law_section({"law": "PBL", "section": "9 kap. 4 §"})' in note


def test_a_work_note_names_the_mode_and_the_pinned_place():
    """The note keeps the earlier answer's mode and the place it was about."""
    note, _ = agentic.service.work_note(EARLIER_TRACE)
    assert "explain" in note and "Uppsala Kungsängen 7:8" in note


def test_an_answer_without_a_trace_has_no_work_note():
    """An answer saved without a trace (an older one, an error) gives no note and no ids."""
    assert agentic.service.work_note(None) == ("", [])


def test_the_chunk_ids_of_earlier_answers_count_as_seen(monkeypatch):
    """stream_agent hands the known ids to the agent, so a miscopied earlier id still resolves against them."""
    given = {}

    def fake_run_agent(*args, **kwargs):
        given.update(kwargs)
        return AgentRun(answer="Svar.")
    monkeypatch.setattr(agentic.agent, "run_agent", fake_run_agent)
    monkeypatch.setattr(agentic.service, "get_tools", lambda: SimpleNamespace(get_chunk=lambda chunk_id: None))
    stream = agentic.service.stream_agent("Och på engelska?", [], lambda **call: None, json.dumps, known=["a" * 16])
    for _ in stream:
        pass
    assert given["known"] == ["a" * 16]


# --- review of AID-125 / AID-129 ----------------------------------------------------------------------------------------

def test_a_work_note_names_an_unlabelled_pin_by_its_point():
    note, _ = agentic.service.work_note([{"stage": "place", "data": {"pin": {"lat": 59.85, "lon": 17.64, "label": None}}}])
    assert "None" not in note and "59.85" in note


def test_a_work_note_names_the_places_the_answer_looked_up():
    """A follow-up knows the earlier answer's site facts came from a place it looked up (AID-129)."""
    text = "[Place found for 'Kungsgatan 47 (Kungsgatan 47A, Uppsala)' with look_up_place: ...]\nProperty: Dragarbrunn."
    trace = [{"stage": "places", "data": {"places": [text]}}]
    note, _ = agentic.service.work_note(trace)
    assert "Looked up: Kungsgatan 47 (Kungsgatan 47A, Uppsala)" in note


class CardClient:
    """A fake model that asks the user straight away."""

    def __init__(self):
        self.responses = SimpleNamespace(create=self.create)

    def create(self, input, stream=False, tools=None, **kwargs):
        from tests.unit.agentic.test_agent_images import FakeCall

        usage = SimpleNamespace(input_tokens=1, output_tokens=1, output_tokens_details=None, cost=0)
        call = FakeCall(name="ask_user", arguments=json.dumps({"questions": [{"question": "Which place?", "options": []}],
                                                               "offer_pin": True}), call_id="1")
        return SimpleNamespace(output=[call], output_text="", usage=usage)


def test_an_earlier_answers_sources_are_not_shown_as_this_answers_retrieval(monkeypatch):
    """Chunks known from the work notes may be cited, but a reply that cites nothing did not retrieve them."""
    from agentic.tools import CorpusTools, _MemoryCorpus

    law = {"chunk_id": "e" * 16, "doc_id": "law:pbl", "chunk_index": 0, "section": "9 kap. 4 §", "text": "Text",
           "header": "", "title": "PBL", "kind": "law", "doc_type": None, "kommun": None, "kommun_code": None,
           "url": None}
    tools = CorpusTools.__new__(CorpusTools)
    tools.corpus = _MemoryCorpus([law])
    monkeypatch.setattr(agentic.agent, "get_openai_client", lambda: CardClient())
    monkeypatch.setattr(agentic.service, "get_tools", lambda: tools)
    monkeypatch.setenv("AGENT_MODEL", "test/model")
    stream = agentic.service.stream_agent("Kan jag bygga?", [], lambda **c: None, json.dumps, known=["e" * 16])
    try:
        while True:
            next(stream)
    except StopIteration as stop:
        outcome = stop.value
    assert outcome["questions"] and outcome["law_rows"] == []
