"""Acceptance tests of issue #124: test the search modes on the connected corpus, from the Pipeline view.

Temporary, on this issue's branch only: unit-test-ticket folds them into the module test files (PCR-0011).
No real corpus, database or model call: the corpus and the AI client are the fakes below."""

import importlib
import json
import random
import threading
import time
from collections import Counter
from types import SimpleNamespace

import numpy as np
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
from localrag import index, search_modes, service, store
from localrag.analyzer import analyze
from localrag.retriever import Hit
from routers import pipeline

SHARED_KEY = "sk-or-v1-" + "s" * 64
USER_KEY = "sk-or-v1-" + "u" * 64
PBL = "Plan- och bygglag (2010:900)"
DOWN = "could not run"
# A sentence no prompt would hold by chance: how a test fails the model on one chunk only
PLAN_TEXT = "Fastigheten Kragsta 5:125 berörs av detaljplanen."


# --- fakes --------------------------------------------------------------------------------------------------------

def law_chunk(chunk_id, section="9 kap. 6 §", text=None, title=PBL):
    chapter = section.split(" kap.")[0] if " kap." in section else None
    number = section.split("kap. ")[-1].removesuffix(" §")
    return {"chunk_id": chunk_id, "doc_id": f"law:{title}", "chunk_index": 0, "kind": "law", "doc_type": "law",
            "kommun_code": None, "kommun": None, "title": title, "url": "https://data.riksdagen.se/dokument/x.html",
            "section": section, "chapter": chapter, "paragraph": number, "heading": None,
            "header": f"{title}, {section}", "text": text or f"{number} § Bygglov krävs för åtgärden {chunk_id}."}


def plan_chunk(chunk_id, text="Byggnadsarea får vara högst 200 kvadratmeter.", header=None, kommun_code="0115",
               kommun="Vallentuna", kind="pdf"):
    return {"chunk_id": chunk_id, "doc_id": f"{kind}:{kommun_code}:{chunk_id}", "chunk_index": 0, "kind": kind,
            "doc_type": "detaljplan", "kommun_code": kommun_code, "kommun": kommun, "title": "Detaljplan för centrum",
            "url": f"https://example.se/{chunk_id}.pdf", "section": None, "chapter": None, "paragraph": None,
            "heading": None, "header": header or f"{kommun} kommun – Detaljplan för centrum", "text": text}


class FakeCorpus:
    """A retriever holding its chunks in memory, as LocalRetriever does. `ranking` gives the order a retriever mode
    ("dense", "bm25", "hybrid") returns chunks in; a mode without one returns them as held."""

    def __init__(self, chunks, ranking=None, embedding_works=True, readable=True):
        self.held = list(chunks)
        self.ranking = ranking or {}
        self.embedding_works = embedding_works
        self.readable = readable
        self.bm25 = {"stem": True}
        self.reranker = None
        self.model = "fake"
        self.embedder = SimpleNamespace(embed_query=self.embed)
        self.keys_seen = []
        self.searches = []  # what each search was asked, the settings left out at their defaults

    def _check(self):
        if not self.readable:
            raise OSError("the corpus cannot be reached")

    @property
    def chunks(self):
        self._check()
        return self.held

    def embed(self, text):
        self.keys_seen.append(llm.openrouter_api_key())
        if not self.embedding_works:
            raise RuntimeError("no embeddings")
        return [1.0, 0.0]

    def search(self, query, query_sv=None, k=5, mode="dense", kommuner="auto", candidates=50, rerank=False,
               bm25_mode=None, doc_types=None, title_contains=None, **settings):
        self._check()
        self.searches.append(SimpleNamespace(mode=mode, query=query, swedish=query_sv or query, candidates=candidates,
                                             rerank=rerank, bm25_mode=bm25_mode, doc_types=doc_types,
                                             title_contains=title_contains))
        if mode != "bm25":
            self.embed(query)
        ordered = self.ranking.get(mode, self.held)
        every = not kommuner or kommuner == "auto"
        pools = {"law": [c for c in ordered if c["kind"] == "law"],
                 "local": [c for c in ordered if c["kind"] != "law" and (every or c["kommun_code"] in kommuner)]}
        results = {pool: [Hit(c, 1.0 / rank, rank) for rank, c in enumerate(found[:k], start=1)]
                   for pool, found in pools.items()}
        results["kommuner"] = [] if every else list(kommuner)
        return results


class FakeModel:
    """Stands in for llm.OpenAI and the client it builds: each request is answered with `answer(request as text)`."""

    def __init__(self, answer=lambda request: "Vad får man bygga här?"):
        self.answer = answer
        self.requests = []
        self.client_keys = []
        self.responses = SimpleNamespace(create=self.create)

    def __call__(self, api_key=None, **settings):
        self.client_keys.append(api_key)
        return self

    def create(self, **request):
        self.requests.append(request)
        return SimpleNamespace(output_text=self.answer(repr(request)))


def fail_on(word):
    """A model whose request fails for the chunk that holds `word`."""
    def answer(request):
        if word in request:
            raise TimeoutError("the model did not answer")
        return "Vad får man bygga här?"
    return answer


def wait_until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


LAWS = [law_chunk(f"law{i}", section=f"9 kap. {i} §") for i in range(1, 11)]
PLANS = [plan_chunk(f"plan{i}") for i in range(10)]


def kinds(chunks):
    return Counter("law" if c["kind"] == "law" else "municipal" for c in chunks)


# --- drawing the chunks -------------------------------------------------------------------------------------------

def test_draws_the_asked_number_of_different_chunks():
    """The draw returns as many chunks as asked, none twice."""
    drawn = search_modes.sample_chunks(FakeCorpus(LAWS + PLANS), 6, random.Random(1))
    assert len({c["chunk_id"] for c in drawn}) == len(drawn) == 6


@pytest.mark.parametrize("count, law, municipal", [(1, 0, 1), (4, 2, 2), (5, 2, 3)])
def test_half_the_draw_is_statute_and_half_municipal(count, law, municipal):
    """Statute and municipal chunks are drawn half each, the odd one municipal."""
    drawn = search_modes.sample_chunks(FakeCorpus(LAWS + PLANS), count, random.Random(1))
    assert (kinds(drawn)["law"], kinds(drawn)["municipal"]) == (law, municipal)


@pytest.mark.parametrize("laws, plans, law, municipal", [(1, 10, 1, 5), (10, 1, 5, 1), (2, 1, 2, 1)])
def test_a_kind_that_runs_short_is_made_up_by_the_other(laws, plans, law, municipal):
    """Fewer chunks than asked come back only when the corpus holds fewer in all."""
    drawn = search_modes.sample_chunks(FakeCorpus(LAWS[:laws] + PLANS[:plans]), 6, random.Random(1))
    assert (kinds(drawn)["law"], kinds(drawn)["municipal"]) == (law, municipal)


def test_web_pages_are_municipal_documents_and_chunks_without_a_municipality_are_left_out():
    """A kommun's web page counts as a municipal chunk; one that names no kommun is never drawn."""
    corpus = FakeCorpus([plan_chunk("page", kind="page"), plan_chunk("nowhere", kommun_code=None, kommun=None)])
    assert [c["chunk_id"] for c in search_modes.sample_chunks(corpus, 2, random.Random(1))] == ["page"]


def test_the_draw_is_random():
    """Different draws pick different chunks."""
    corpus = FakeCorpus(LAWS + PLANS)
    draws = {tuple(sorted(c["chunk_id"] for c in search_modes.sample_chunks(corpus, 4, random.Random(seed))))
             for seed in range(10)}
    assert len(draws) > 1


@pytest.fixture
def disk_corpus(tmp_path, monkeypatch):
    """A real disk store of three statute and three municipal chunks, built in a temporary folder."""
    monkeypatch.setattr(index, "INDEX_DIR", tmp_path)
    monkeypatch.setattr(store, "STORE_DIR", tmp_path / "store")
    monkeypatch.setattr(store, "CHUNKS_PATH", tmp_path / "chunks.jsonl")
    chunks = [dict(c, place=c["kommun"] or "national", fetched_at="2026-10-22T14:08:43+00:00")
              for c in LAWS[:3] + PLANS[:3]]
    (tmp_path / "chunks.jsonl").write_text("".join(json.dumps(c) + "\n" for c in chunks), encoding="utf-8")
    vectors = index.VectorStore("m", writable=True)
    vectors.add(chunks, np.eye(len(chunks), 8, dtype=np.float32))
    vectors.save()
    store.build("m")
    return SimpleNamespace(store=store.DiskStore("m"))


def test_draws_from_a_corpus_kept_in_a_store(disk_corpus):
    """A corpus served from a store is drawn from through it, each chunk with its text."""
    drawn = search_modes.sample_chunks(disk_corpus, 4, random.Random(1))
    assert kinds(drawn) == {"law": 2, "municipal": 2}
    assert all(c["chunk_id"] and c["header"] and c["text"] for c in drawn)


@pytest.mark.parametrize("corpus", [FakeCorpus([]), FakeCorpus(PLANS, readable=False)], ids=["empty", "unreachable"])
def test_an_empty_or_unreachable_corpus_stops_the_draw(corpus):
    """With nothing to draw from, the draw says the corpus is unavailable."""
    with pytest.raises(search_modes.CorpusUnavailable):
        search_modes.sample_chunks(corpus, 4)


# --- the natural question -----------------------------------------------------------------------------------------

def test_the_natural_question_is_the_models_answer_on_one_line():
    """The question comes back trimmed and on one line."""
    model = FakeModel(lambda request: "  Hur stor\nfår byggnaden vara?  ")
    question = search_modes.write_natural_question(plan_chunk("a"), model, "test/model")
    assert question.startswith("Hur stor") and question.endswith("vara?") and "\n" not in question


def test_one_request_to_the_given_model_per_question():
    """One question costs one request, to the model asked for."""
    model = FakeModel()
    search_modes.write_natural_question(plan_chunk("a"), model, "test/model")
    assert [request["model"] for request in model.requests] == ["test/model"]


def test_the_model_reads_the_chunks_title_line_and_text():
    """The model is given the chunk's header and text to write from."""
    model = FakeModel()
    chunk = plan_chunk("a", text="Nockhöjden är högst nio meter.", header="Vallentuna kommun – Unik rubrik")
    search_modes.write_natural_question(chunk, model, "test/model")
    assert "Nockhöjden är högst nio meter." in repr(model.requests) and "Unik rubrik" in repr(model.requests)


def test_a_failed_request_gives_no_question():
    """A request that fails is reported as no question written."""
    with pytest.raises(search_modes.QuestionNotWritten):
        search_modes.write_natural_question(plan_chunk("a", text="Kragsta"), FakeModel(fail_on("Kragsta")), "m")


@pytest.mark.parametrize("answer", ["", "  \n "])
def test_an_empty_answer_gives_no_question(answer):
    """An answer with nothing in it is no question."""
    with pytest.raises(search_modes.QuestionNotWritten):
        search_modes.write_natural_question(plan_chunk("a"), FakeModel(lambda request: answer), "m")


# --- reference questions ------------------------------------------------------------------------------------------

def references(chunk, seed=1):
    return [(q.kind, q.spelling, q.text) for q in search_modes.reference_questions(chunk, random.Random(seed))]


def test_a_statute_section_is_asked_in_four_spellings():
    """A statute chunk's own section is written the four ways, in order."""
    assert references(law_chunk("a", "9 kap. 6 §")) == [
        ("statute", "N kap. N § LAW", "9 kap. 6 § PBL"),
        ("statute", "N kap N", "9 kap 6"),
        ("statute", "N:N", "9:6"),
        ("statute", "LAW N:N", "PBL 9:6"),
    ]


def test_a_sections_letter_stays_with_its_number():
    """A lettered section keeps its letter in every spelling."""
    assert [text for *_, text in references(law_chunk("a", "9 kap. 6 a §"))] == [
        "9 kap. 6 a § PBL", "9 kap 6 a", "9:6 a", "PBL 9:6 a"]


@pytest.mark.parametrize("title, short", [("Miljöbalk (1998:808)", "MB"), ("Jordabalk (1970:994)", "JB"),
                                          ("Plan- och byggförordning (2011:338)", "PBF")])
def test_each_law_is_written_with_its_own_short_name(title, short):
    """The short name is the law's own."""
    assert references(law_chunk("a", "7 kap. 5 §", title=title))[-1][2] == f"{short} 7:5"


def test_a_law_without_a_known_short_name_gets_the_two_spellings_without_it():
    """No short name, no spelling that needs one."""
    chunk = law_chunk("a", "2 kap. 1 §", title="Expropriationslag (1972:719)")
    assert references(chunk) == [("statute", "N kap N", "2 kap 1"), ("statute", "N:N", "2:1")]


def test_a_section_without_a_chapter_has_no_reference_question():
    """A chapterless section such as "13 §" gets the natural question only."""
    assert references(law_chunk("a", "13 §", title="Anläggningslag (1973:1149)")) == []


def test_a_statute_chunk_gives_only_its_own_section():
    """A property label quoted in a law text is not a question about that chunk."""
    chunk = law_chunk("a", text="6 § Se fastigheten Kragsta 5:125 och dnr P2015/12.")
    assert {kind for kind, *_ in references(chunk)} == {"statute"}


@pytest.mark.parametrize("name", ["Kragsta", "KRAGSTA"])
def test_a_property_label_is_asked_with_the_municipality_and_without_the_property_name(name):
    """The user types the municipality and the label."""
    chunk = plan_chunk("a", text=f"Planområdet omfattar fastigheten {name} 5:125.")
    assert references(chunk) == [("property", "Municipality N:N", "Vallentuna 5:125")]


@pytest.mark.parametrize("text", ["Plankarta i skala 1:1000.", "Skala 1:500 (A1)", "Mötet börjar kl. 18:30.",
                                  "Enligt PBL 4:2 krävs detaljplan."])
def test_scales_times_and_law_references_are_not_property_labels(text):
    """Only a number written after a property name counts."""
    assert references(plan_chunk("a", text=text)) == []


def test_one_of_several_property_labels_is_picked_at_random():
    """A chunk with two labels asks about one of them, not always the same."""
    chunk = plan_chunk("a", text="Planen rör Kragsta 5:125 och Veda 2:3.")
    picks = [references(chunk, seed) for seed in range(30)]
    assert all(len(pick) == 1 for pick in picks)
    assert {pick[0][2] for pick in picks} == {"Vallentuna 5:125", "Vallentuna 2:3"}


@pytest.mark.parametrize("text, full, bare", [
    ("Diarienummer P2015/12.", "P2015/12", "2015/12"),
    ("Detaljplanen DP 2015-3 antogs.", "DP 2015-3", "2015-3"),
    ("Se plan p2015/12.", "p2015/12", "2015/12"),
])
def test_a_plan_identifier_is_asked_with_and_without_its_letters(text, full, bare):
    """The identifier as written, then without its prefix."""
    assert references(plan_chunk("a", text=text)) == [("plan", "full", full), ("plan", "without prefix", bare)]


@pytest.mark.parametrize("text", ["Beslutad 2015-03-12.", "Byggnadsplan B 45/12."])
def test_dates_and_other_numbers_are_not_plan_identifiers(text):
    """Only "P" or "DP", a four-digit year and a number count."""
    assert references(plan_chunk("a", text=text)) == []


def test_one_of_several_plan_identifiers_is_picked_with_both_its_spellings():
    """The two plan questions are about the same identifier, picked at random."""
    chunk = plan_chunk("a", text="Planen P2015/12 ersätter P2008/4.")
    picks = {tuple(text for *_, text in references(chunk, seed)) for seed in range(30)}
    assert picks == {("P2015/12", "2015/12"), ("P2008/4", "2008/4")}


def test_references_are_read_from_the_title_line_too():
    """A label or identifier in the chunk's header counts."""
    chunk = plan_chunk("a", header="Vallentuna kommun – Detaljplan för Kragsta 5:125, P2015/12")
    assert [text for *_, text in references(chunk)] == ["Vallentuna 5:125", "P2015/12", "2015/12"]


def test_a_municipal_chunk_citing_a_law_gets_no_statute_question():
    """A statute section is a reference only for the law chunk itself."""
    assert references(plan_chunk("a", text="Enligt 9 kap. 6 § PBL krävs bygglov.")) == []


# --- searching one question ---------------------------------------------------------------------------------------

def natural(text="Vad får man bygga?"):
    return search_modes.Question(text, "natural")


def statute(text="9:6", spelling="N:N"):
    return search_modes.Question(text, "statute", spelling)


def others(count):
    return [plan_chunk(f"other{i}") for i in range(count)]


def test_each_mode_says_where_the_chunk_came():
    """Semantic, keyword and hybrid are searched and ranked apart."""
    target, rest = plan_chunk("target"), others(5)
    corpus = FakeCorpus([target, *rest], ranking={"dense": [target, *rest], "bm25": [*rest[:4], target],
                                                  "hybrid": [rest[0], target]})
    found = search_modes.search_question(corpus, natural(), target)
    assert {mode: result.rank for mode, result in found.items()} == {"semantic": 1, "keyword": 5, "hybrid": 2}


def test_found_means_in_the_top_ten():
    """Tenth counts, eleventh does not."""
    target, rest = plan_chunk("target"), others(12)
    corpus = FakeCorpus([target, *rest], ranking={"dense": [*rest[:9], target], "bm25": [*rest[:10], target]})
    found = search_modes.search_question(corpus, natural(), target)
    assert (found["semantic"].rank, found["keyword"].rank) == (10, None)


def test_each_mode_keeps_its_first_three_results():
    """The three best results of a mode are kept, best first."""
    target, rest = plan_chunk("target"), others(5)
    corpus = FakeCorpus([*rest, target])
    found = search_modes.search_question(corpus, natural(), target)
    assert [c["chunk_id"] for c in found["keyword"].top] == ["other0", "other1", "other2"]


def test_a_municipal_chunk_is_searched_within_its_own_municipality():
    """Another municipality's chunks do not compete, as if the user had named the kommun."""
    target = plan_chunk("target")
    stranger = plan_chunk("stranger", kommun_code="0180", kommun="Stockholm")
    found = search_modes.search_question(FakeCorpus([stranger, target]), natural(), target)
    assert {result.rank for result in found.values()} == {1}


def searches_of_one_question(text):
    """The searches one question makes, by retriever mode."""
    target = plan_chunk("target")
    corpus = FakeCorpus([target])
    search_modes.search_question(corpus, natural(text), target)
    return {search.mode: search for search in corpus.searches}


def test_every_mode_searches_the_question_as_the_chat_does():
    """The question as written, 50 candidates, no reranker and no document filter, in all three modes."""
    asked = {mode: (s.query, s.swedish, s.candidates, s.rerank, s.doc_types, s.title_contains)
             for mode, s in searches_of_one_question("Vad får man bygga?").items()}
    chat = ("Vad får man bygga?", "Vad får man bygga?", 50, False, None, None)
    assert asked == {"dense": chat, "bm25": chat, "hybrid": chat}


def test_keyword_and_hybrid_search_match_swedish_stems():
    """Both match words by their Swedish stems, as the chat's keyword search does."""
    searches = searches_of_one_question("Vad får man bygga?")
    assert (searches["bm25"].bm25_mode, searches["hybrid"].bm25_mode) == ("stem", "stem")


HEAD = law_chunk("head", text="6 § Bygglov krävs för nybyggnad.")
LATER = law_chunk("later", text="Det gäller även tillbyggnad.")


@pytest.mark.parametrize("sampled, results, rank, heading", [
    (LATER, [LAWS[0], HEAD], 2, True),
    (HEAD, [LATER], 1, False),
    (HEAD, [LAWS[0], LATER, LAWS[1], HEAD], 2, True),
])
def test_any_chunk_of_the_section_answers_a_statute_reference(sampled, results, rank, heading):
    """The best placed chunk of the section gives the rank, and the heading chunk is reported."""
    found = search_modes.search_question(FakeCorpus(results), statute(), sampled)
    assert (found["keyword"].rank, found["keyword"].heading) == (rank, heading)


def test_the_same_section_number_of_another_law_does_not_answer():
    """9:6 of another law is not the sampled section."""
    other_law = law_chunk("jb", title="Jordabalk (1970:994)")
    found = search_modes.search_question(FakeCorpus([other_law]), statute(), HEAD)
    assert found["keyword"].rank is None


def test_a_natural_question_needs_the_sampled_chunk_itself():
    """For a natural question another chunk of the section is no find, and no heading is reported."""
    found = search_modes.search_question(FakeCorpus([LATER]), natural(), HEAD)
    assert (found["keyword"].rank, found["keyword"].heading) == (None, None)


def test_keyword_search_still_runs_when_the_question_cannot_be_embedded():
    """Without an embedding, semantic and hybrid could not run."""
    target = plan_chunk("target")
    found = search_modes.search_question(FakeCorpus([target], embedding_works=False), natural(), target)
    assert (found["semantic"], found["hybrid"], found["keyword"].rank) == (None, None, 1)


def test_an_unreachable_corpus_stops_the_search():
    """A corpus that cannot be read is not reported as a miss."""
    target = plan_chunk("target")
    with pytest.raises(search_modes.CorpusUnavailable):
        search_modes.search_question(FakeCorpus([target], readable=False), natural(), target)


# --- the report ---------------------------------------------------------------------------------------------------

def searched(question, chunk, semantic=1, keyword=1, hybrid=1, heading=None):
    """One searched question; a rank per mode, None for a miss, DOWN for a mode that could not run."""
    results = {mode: None if rank == DOWN else search_modes.ModeResult(rank, (chunk,), heading)
               for mode, rank in (("semantic", semantic), ("keyword", keyword), ("hybrid", hybrid))}
    return question, chunk, results


def report_of(*rows, skipped=0):
    return search_modes.build_report(list(rows), skipped)


def test_the_table_gives_the_share_found_in_the_top_1_5_and_10_per_mode():
    """Each mode's shares are counted over the row's questions."""
    rows = [searched(natural(f"q{i}"), plan_chunk(f"c{i}"), semantic=rank) for i, rank in enumerate([1, 3, 8, None])]
    (row,) = report_of(*rows).rows
    semantic, keyword = row.modes["semantic"], row.modes["keyword"]
    assert (row.kind, row.spelling, row.questions) == ("natural", None, 4)
    assert (semantic.questions, semantic.top1, semantic.top5, semantic.top10) == (4, 0.25, 0.5, 0.75)
    assert (keyword.top1, keyword.top5, keyword.top10) == (1.0, 1.0, 1.0)


def test_rank_five_is_in_the_top_five_and_rank_ten_in_the_top_ten():
    """The limits of each share are included."""
    rows = [searched(natural(f"q{i}"), plan_chunk(f"c{i}"), semantic=rank) for i, rank in enumerate([5, 10])]
    score = report_of(*rows).rows[0].modes["semantic"]
    assert (score.top1, score.top5, score.top10) == (0.0, 0.5, 1.0)


def test_rows_come_per_kind_then_per_spelling():
    """Each kind has its row, reference kinds one more per spelling, in a fixed order."""
    questions = [search_modes.Question("2015/12", "plan", "without prefix"), statute(), natural(),
                 search_modes.Question("Vallentuna 5:125", "property", "Municipality N:N"),
                 statute("9 kap. 6 § PBL", "N kap. N § LAW"), search_modes.Question("P2015/12", "plan", "full")]
    report = report_of(*[searched(question, HEAD, heading=True) for question in questions])
    assert [(row.kind, row.spelling, row.questions) for row in report.rows] == [
        ("natural", None, 1),
        ("statute", None, 2), ("statute", "N kap. N § LAW", 1), ("statute", "N:N", 1),
        ("property", None, 1), ("property", "Municipality N:N", 1),
        ("plan", None, 2), ("plan", "full", 1), ("plan", "without prefix", 1),
    ]


def test_a_spelling_row_counts_only_its_own_questions():
    """The shares of a spelling are counted over the questions written that way."""
    report = report_of(searched(statute("9:6", "N:N"), HEAD, keyword=None, heading=False),
                       searched(statute("PBL 9:6", "LAW N:N"), HEAD, heading=True))
    assert [(row.spelling, row.modes["keyword"].top10) for row in report.rows] == [
        (None, 0.5), ("N:N", 0.0), ("LAW N:N", 1.0)]


def test_statute_rows_count_the_finds_of_the_heading_chunk():
    """The heading count is per mode, on statute rows only."""
    report = report_of(searched(statute(), HEAD, heading=True), searched(statute(), HEAD, heading=False),
                       searched(natural(), HEAD))
    assert [(row.kind, row.modes["keyword"].heading) for row in report.rows] == [
        ("natural", None), ("statute", 1), ("statute", 1)]


def test_a_mode_that_could_not_run_is_left_out_of_its_shares():
    """Shares count only the questions the mode searched."""
    report = report_of(searched(natural("a"), plan_chunk("a")),
                       searched(natural("b"), plan_chunk("b"), semantic=DOWN, hybrid=DOWN))
    row = report.rows[0]
    assert (row.modes["semantic"].questions, row.modes["semantic"].top1, row.modes["keyword"].questions) == (1, 1.0, 2)
    assert report.without_embedding == 1


def test_a_mode_that_searched_no_question_has_no_score():
    """No share is shown for a mode that never ran."""
    row = report_of(searched(natural(), plan_chunk("a"), semantic=DOWN, hybrid=DOWN)).rows[0]
    assert (row.modes["semantic"], row.modes["hybrid"], row.modes["keyword"].top1) == (None, None, 1.0)


def test_a_mode_that_could_not_run_is_not_a_miss():
    """A question found by every mode that ran is not listed."""
    assert report_of(searched(natural(), plan_chunk("a"), semantic=DOWN, hybrid=DOWN)).misses == []


def test_misses_list_the_questions_some_mode_did_not_find():
    """Only questions with a miss are listed, in the order searched."""
    report = report_of(searched(natural("first"), plan_chunk("a"), keyword=None),
                       searched(natural("found"), plan_chunk("b")),
                       searched(natural("second"), plan_chunk("c"), hybrid=None))
    assert [miss.question for miss in report.misses] == ["first", "second"]


def test_a_miss_shows_the_sampled_chunk_and_its_rank_in_each_mode():
    """The miss names the question, the chunk it was written from and where each mode had it."""
    chunk = plan_chunk("target")
    (miss,) = report_of(searched(natural("Vad gäller?"), chunk, semantic=2, keyword=None)).misses
    assert (miss.question, miss.kind, miss.chunk.chunk_id) == ("Vad gäller?", "natural", "target")
    assert "Vallentuna" in miss.chunk.source and "Detaljplan för centrum" in miss.chunk.source
    assert chunk["text"] in miss.chunk.text
    assert miss.ranks == {"semantic": 2, "keyword": None, "hybrid": 1}


def test_a_statute_chunk_is_named_by_its_law_and_section():
    """A law chunk's source reads as its law and section."""
    (miss,) = report_of(searched(statute(), HEAD, keyword=None, heading=False)).misses
    assert "Plan- och bygglag" in miss.chunk.source and "9 kap. 6 §" in miss.chunk.source


def test_a_miss_shows_the_top_results_of_each_mode_that_ran():
    """The results of each mode sit beside the miss; a mode that did not run has no entry."""
    target, first, second = plan_chunk("target"), plan_chunk("first"), plan_chunk("second")
    results = {"semantic": None, "keyword": search_modes.ModeResult(None, (first, second)),
               "hybrid": search_modes.ModeResult(1, (target,))}
    (miss,) = report_of((natural(), target, results)).misses
    assert {mode: [hit.chunk_id for hit in hits] for mode, hits in miss.top.items()} == {
        "keyword": ["first", "second"], "hybrid": ["target"]}
    assert set(miss.ranks) == {"keyword", "hybrid"}


def test_a_miss_marks_the_tokens_keyword_search_discards():
    """A token with punctuation inside is shown and marked as not searched."""
    (miss,) = report_of(searched(statute("PBL 9:6", "LAW N:N"), HEAD, keyword=None, heading=False)).misses
    assert [(token.token, token.searched) for token in miss.question_tokens] == [("pbl", True), ("9:6", False)]


def test_a_miss_lists_each_question_token_once():
    """A repeated word is one token."""
    (miss,) = report_of(searched(natural("bygglov bygglov"), plan_chunk("a"), keyword=None)).misses
    assert len(miss.question_tokens) == 1


def test_a_miss_shows_the_tokens_of_the_chunks_title_line_and_text():
    """The sampled chunk's tokens come from what keyword search reads, each once."""
    chunk = plan_chunk("a", text="Kragsta 5:125 får bebyggas, Kragsta.", header="Vallentuna kommun – Unik rubrik")
    (miss,) = report_of(searched(natural(), chunk, keyword=None)).misses
    assert sorted(miss.chunk_tokens) == sorted(set(analyze(f"{chunk['header']}\n\n{chunk['text']}", "stem")))


def test_the_result_counts_the_skipped_chunks():
    """Chunks without a question are counted in the result."""
    assert report_of(skipped=3).skipped == 3


# --- a whole run --------------------------------------------------------------------------------------------------

def two_chunk_corpus(**settings):
    return FakeCorpus([law_chunk("law"), plan_chunk("plan", text=PLAN_TEXT)], **settings)


def run(corpus, model=None, **settings):
    return search_modes.run_search_test(corpus, model or FakeModel(), "test/model", 2, rng=random.Random(1),
                                        **settings)


def totals(report):
    return {row.kind: row.questions for row in report.rows if row.spelling is None}


def test_a_run_searches_a_natural_question_and_the_references_of_each_chunk():
    """Every sampled chunk gets its natural question and its reference questions."""
    assert totals(run(two_chunk_corpus())) == {"natural": 2, "statute": 4, "property": 1}


def test_a_chunk_without_a_natural_question_is_skipped_whole_and_counted():
    """When the model fails on a chunk, none of its questions are searched and the run goes on."""
    report = run(two_chunk_corpus(), FakeModel(fail_on(PLAN_TEXT)))
    assert (report.skipped, totals(report)) == (1, {"natural": 1, "statute": 4})


def test_progress_is_reported_as_questions_finish():
    """Progress starts at the draw, moves with every question and ends with every chunk done."""
    calls = []
    run(two_chunk_corpus(), on_progress=lambda *progress: calls.append(progress))
    assert calls[0] == (2, 0, 0) and calls[-1] == (2, 2, 7)
    assert [questions for *_, questions in calls] == sorted(questions for *_, questions in calls)
    assert {questions for *_, questions in calls} == set(range(8))


def test_a_skipped_chunk_counts_as_done():
    """The progress of a run with a skipped chunk still ends complete."""
    calls = []
    run(two_chunk_corpus(), FakeModel(fail_on(PLAN_TEXT)), on_progress=lambda *progress: calls.append(progress))
    assert calls[-1] == (2, 2, 5)


@pytest.mark.parametrize("corpus", [FakeCorpus([]), FakeCorpus(PLANS, readable=False)], ids=["empty", "unreachable"])
def test_a_run_on_an_empty_or_unreachable_corpus_has_no_result(corpus):
    """The run stops instead of returning an empty table."""
    with pytest.raises(search_modes.CorpusUnavailable):
        run(corpus)


def test_a_corpus_lost_during_the_run_leaves_no_partial_result():
    """A corpus that stops answering after the draw stops the run."""
    corpus = two_chunk_corpus()

    def lose_the_corpus(request):
        corpus.readable = False
        return "Vad får man bygga?"

    with pytest.raises(search_modes.CorpusUnavailable):
        run(corpus, FakeModel(lose_the_corpus))


def test_a_run_without_embeddings_still_reports_keyword_search():
    """Keyword results show, and the result counts what semantic and hybrid could not search."""
    report = run(two_chunk_corpus(embedding_works=False))
    natural_row = report.rows[0]
    assert report.without_embedding == 7
    assert (natural_row.modes["semantic"], natural_row.modes["keyword"].questions) == (None, 2)


# --- the routes ---------------------------------------------------------------------------------------------------

class Api:
    """The Pipeline routes as a signed-in user calls them, on a fake corpus and a fake model. Clearing `gate` holds
    every model request until it is set again, which keeps a run going."""

    def __init__(self, monkeypatch):
        self.gate = threading.Event()
        self.gate.set()
        self.model = FakeModel(self._answer)
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(llm, "OpenAI", self.model)
        self.corpus = self.use_corpus(two_chunk_corpus())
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
    importlib.reload(search_modes)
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
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["chunks"], response.json()["result"]) == ("running", 40, None)


def test_a_run_samples_the_number_of_chunks_asked_for(api):
    """The number typed is the number drawn."""
    run_state = api.run_to_the_end(chunks=1)
    assert (run_state["chunks"], run_state["sampled"], run_state["chunks_done"]) == (1, 1, 1)


def test_only_1_to_200_chunks_are_accepted(api):
    """Any other number is refused."""
    assert [api.start(chunks=number).status_code for number in (0, 201)] == [422, 422]
    assert api.run_to_the_end(chunks=1)["status"] == "done"
    assert api.run_to_the_end(chunks=200)["status"] == "done"


def test_a_finished_run_holds_the_table_and_the_misses(api):
    """A run that ends is "done" with its result."""
    run_state = api.run_to_the_end()
    assert run_state["status"] == "done" and run_state["message"] is None
    assert run_state["result"]["rows"] and "misses" in run_state["result"]
    assert run_state["questions_done"] == 7


def test_the_result_can_be_read_again(api):
    """Reading does not consume the run."""
    first = api.run_to_the_end()
    assert api.read().json() == first == api.read().json()


def test_progress_can_be_read_while_the_run_goes(api):
    """The page sees how far the run is before it ends."""
    api.gate.clear()
    held = threading.Event()

    def answer(request):
        if len(api.model.requests) > 1:
            held.set()
            assert api.gate.wait(5)
        return "Vad får man bygga här?"

    api.model.answer = answer
    response = api.start(chunks=2)
    assert response.status_code == 200, response.text
    assert held.wait(5), "the second chunk was never reached"
    run_state = api.read().json()
    assert (run_state["status"], run_state["sampled"], run_state["chunks_done"]) == ("running", 2, 1)
    assert run_state["questions_done"] > 0 and run_state["result"] is None


def test_a_second_start_while_one_runs_is_refused(api):
    """One run at a time: the second is refused and the first goes on."""
    api.gate.clear()
    assert api.start(chunks=1).status_code == 200
    second = api.start(chunks=2)
    assert (second.status_code, second.json()["detail"]) == (409, "A search test is already running")
    api.gate.set()
    run_state = api.finish()
    assert (run_state["status"], run_state["chunks"]) == ("done", 1)


def test_a_finished_run_is_replaced_by_the_next(api):
    """Only the latest run is kept."""
    api.run_to_the_end(chunks=1)
    assert api.run_to_the_end(chunks=2)["chunks"] == 2


def test_before_any_start_there_is_no_run(api):
    """A backend that has run nothing answers null."""
    response = api.read()
    assert response.status_code == 200, response.text
    assert response.json() is None


def test_every_owner_and_developer_reads_the_same_run(api):
    """The run is not private to the one who started it."""
    started = api.run_to_the_end()
    api.sign_in("owner")
    assert api.read().json() == started


@pytest.mark.parametrize("role", ["owner", "developer"])
def test_only_owners_and_developers_can_start_and_read_a_run(api, role):
    """A plain user gets 403 on both; staff get through."""
    api.sign_in("user")
    assert (api.start(chunks=1).status_code, api.read().status_code) == (403, 403)
    api.sign_in(role)
    assert api.run_to_the_end(chunks=1)["status"] == "done"


@pytest.mark.parametrize("chunks, readable", [([], True), (PLANS, False)], ids=["empty", "unreachable"])
def test_an_empty_or_unreachable_corpus_fails_the_run_with_a_message(api, chunks, readable):
    """The run stops, says why and shows no partial result."""
    api.use_corpus(FakeCorpus(chunks, readable=readable))
    run_state = api.run_to_the_end()
    assert (run_state["status"], run_state["result"]) == ("failed", None)
    assert run_state["message"]


def test_the_failure_message_never_shows_an_api_key(api):
    """A key quoted by an error is removed before the page reads it."""
    api.save_key(USER_KEY)

    def refuse(api_key=None, **settings):
        raise RuntimeError(f"rejected {api_key} and {SHARED_KEY}")

    api.monkeypatch.setattr(llm, "OpenAI", refuse)
    run_state = api.run_to_the_end()
    assert run_state["status"] == "failed" and run_state["message"]
    assert USER_KEY not in run_state["message"] and SHARED_KEY not in run_state["message"]


def test_the_ai_requests_use_the_callers_saved_key(api):
    """Whoever saved a key pays for their run's questions."""
    api.save_key(USER_KEY)
    assert api.run_to_the_end()["status"] == "done"
    assert set(api.model.client_keys) == {USER_KEY}


def test_the_question_embeddings_use_the_callers_saved_key(api):
    """The searches of the run embed on the same key."""
    api.save_key(USER_KEY)
    api.run_to_the_end()
    assert set(api.corpus.keys_seen) == {USER_KEY}


def test_without_a_saved_key_the_shared_key_pays(api):
    """No key of one's own means the shared one."""
    api.run_to_the_end()
    assert set(api.model.client_keys) == {SHARED_KEY} == set(api.corpus.keys_seen)


def test_the_chat_model_writes_the_questions(api):
    """The model is the one LLM_MODEL names."""
    api.run_to_the_end()
    assert {request["model"] for request in api.model.requests} == {"test/chat-model"}


def test_the_result_of_a_run_counts_its_skipped_chunks(api):
    """A chunk the model failed on shows in the finished run."""
    api.model.answer = fail_on(PLAN_TEXT)
    run_state = api.run_to_the_end()
    assert (run_state["status"], run_state["result"]["skipped"]) == ("done", 1)


# --- where the page shows it --------------------------------------------------------------------------------------

def marked_sections(steps):
    return [(step["id"], section["title"]) for step in steps for section in step["sections"]
            if section.get("search_test")]


SEARCH_QUALITY = [("tools", "Search quality (retrieval evaluation)")]


def test_the_page_built_here_marks_the_search_quality_section(tmp_path, monkeypatch):
    """The view learns from the page which section holds the search test."""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "check.json").write_text("{}")
    (corpus / "municipalities.json").write_text("[]")
    monkeypatch.setattr(pipeline, "DATA_DIR", corpus)
    monkeypatch.setattr(pipeline, "WEB_DIR", corpus / "raw" / "web")
    monkeypatch.setattr(pipeline, "MUNICIPALITIES_PATH", corpus / "municipalities.json")
    monkeypatch.setattr(pdf_filter, "DECISIONS_PATH", corpus / "decisions.jsonl")
    assert marked_sections(pipeline.pipeline(None)["steps"]) == SEARCH_QUALITY


def test_the_saved_national_page_marks_it_too(tmp_path, monkeypatch):
    """An install without the corpus files shows the saved page, and can still run the test."""
    monkeypatch.setattr(pipeline, "DATA_DIR", tmp_path / "corpus")
    monkeypatch.setattr(pipeline, "SNAPSHOT_PATH", pipeline.AGENTIC_DIR / "pipeline-national.json")
    assert marked_sections(pipeline.pipeline(None)["steps"]) == SEARCH_QUALITY
