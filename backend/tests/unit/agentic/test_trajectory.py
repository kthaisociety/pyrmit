"""agentic.trajectory and the agent's transcript (AID-124): the whole agent loop of an answer, every model call with
the input it was sent and every tool result whole, saved as one JSON file per answer. Fake model and tools: no real
services (PCR-0011)."""

import json

import pytest

from agentic import agent, trajectory
from agentic.tools import ToolResult
from tests.unit.agentic.test_agent_images import FakeClient

LONG = "x" * 9000  # longer than the 4,000 characters the pipeline trace keeps


@pytest.fixture
def recorded(monkeypatch):
    """A recorded run of the image fake: page view, search (a long result), answer_ready, streamed answer."""
    client = FakeClient()
    monkeypatch.setattr(agent, "get_openai_client", lambda: client)
    monkeypatch.setattr(agent, "run_tool", lambda tools, name, arguments: ToolResult(
        LONG if name == "search" else "Page 1/1 attached as an image.",
        image_png=b"png" if name == "view_pdf_page" else None))
    return agent.run_agent("Får jag bygga?", tools=None, model="test/model", max_steps=5, record=True), client


def test_a_run_is_not_recorded_unless_asked(monkeypatch):
    monkeypatch.setattr(agent, "get_openai_client", FakeClient)
    monkeypatch.setattr(agent, "run_tool", lambda tools, name, arguments: ToolResult("ok"))
    assert agent.run_agent("Får jag bygga?", tools=None, model="test/model", max_steps=5).transcript == {}


def test_every_model_call_is_a_turn(recorded):
    run, client = recorded
    assert len(run.transcript["turns"]) == len(client.inputs) == 4


def test_each_turn_keeps_the_input_it_was_sent(recorded):
    run, client = recorded
    assert [turn["input"] for turn in run.transcript["turns"]] == client.inputs


def test_the_instructions_and_tool_schemas_are_kept(recorded):
    transcript = recorded[0].transcript
    assert "search" in {tool["name"] for tool in transcript["tools"]} and transcript["instructions"]


def test_a_long_tool_output_is_kept_whole(recorded):
    results = [result for turn in recorded[0].transcript["turns"] for result in turn["tool_results"]]
    assert next(result for result in results if result["name"] == "search")["output"] == LONG


def test_the_streamed_answer_is_the_last_turns_output(recorded):
    assert recorded[0].transcript["turns"][-1]["output_text"] == "Answer."


def test_a_recorded_run_asks_for_the_reasoning_summary(monkeypatch):
    sent = []
    client = FakeClient()
    create = client.create
    client.responses.create = lambda **kwargs: sent.append(kwargs["reasoning"]) or create(**kwargs)
    monkeypatch.setattr(agent, "get_openai_client", lambda: client)
    monkeypatch.setattr(agent, "run_tool", lambda tools, name, arguments: ToolResult("ok"))
    agent.run_agent("Får jag bygga?", tools=None, model="test/model", max_steps=5, record=True)
    assert all(reasoning.get("summary") == "auto" for reasoning in sent)


def test_saving_is_off_without_the_setting(monkeypatch):
    monkeypatch.delenv(trajectory.ENV, raising=False)
    assert trajectory.trajectory_dir() is None


def test_a_chat_is_one_folder_with_a_file_per_answer(tmp_path, recorded):
    first = trajectory.save_trajectory(tmp_path, "chat-a", 41, {"transcript": recorded[0].transcript})
    second = trajectory.save_trajectory(tmp_path, "chat-a", 42, {"transcript": recorded[0].transcript})
    assert (first, second) == (tmp_path / "chat-a" / "41.json", tmp_path / "chat-a" / "42.json")
    assert json.loads(second.read_text())["transcript"]["turns"]


def test_an_image_is_saved_as_a_file_beside_it(tmp_path, recorded):
    path = trajectory.save_trajectory(tmp_path, "chat-a", 42, {"transcript": recorded[0].transcript})
    images = list((tmp_path / "chat-a" / "42").glob("*.png"))
    assert len(images) == 1 and images[0].read_bytes() == b"png" and "base64" not in path.read_text()
