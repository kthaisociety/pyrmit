import json

import pytest

from corpus import pdf_filter
from routers import pipeline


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


def test_the_rebuild_costs_sit_apart_from_the_numbered_steps(tmp_path, monkeypatch):
    """The costs cover running every step: they come beside the steps, never as a step of their own, snapshot or not."""
    monkeypatch.setattr(pipeline, "DATA_DIR", tmp_path / "corpus")
    monkeypatch.setattr(pipeline, "SNAPSHOT_PATH", pipeline.AGENTIC_DIR / "pipeline-national.json")
    result = pipeline.pipeline(None)
    assert [step["step"] for step in result["steps"]] == [1, 2, 3, 4, 5, 6]
    assert result["costs"]["id"] == "costs" and "step" not in result["costs"]


def test_costs_card_reads_the_versioned_timings(no_corpus):
    """The versioned file builds a card whose tables the view renders as they are."""
    step = pipeline.pipeline(None)["costs"]
    assert step["id"] == "costs"
    assert step["flow"]["value"].startswith("≈ ")
    titles = [section["title"] for section in step["sections"]]
    assert titles == ["Each step on the laptop", "Full rebuild: the options", "Running it locally", "Updates",
                      "Price sources"]
    for section in step["sections"]:
        table = section["table"]
        assert all(len(row) == len(table["columns"]) for row in table["rows"]), section["title"]


def test_no_costs_file_no_costs_card(no_corpus, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "COSTS_PATH", tmp_path / "missing.json")
    assert pipeline.pipeline(None)["costs"] is None
