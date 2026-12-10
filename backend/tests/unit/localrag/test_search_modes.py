"""localrag.search_modes: draw chunks from the corpus, write questions from them, search each in the three modes and
report the finds. The corpus and the model are fakes, or real ones with only the embedding model faked."""

import json
import random
import sqlite3
from collections import Counter
from types import SimpleNamespace

import numpy as np
import pytest

from localrag import index, search_modes, store
from localrag import retriever as memory
from localrag.analyzer import analyze
from tests.unit.localrag.fake_corpus import (
    LAWS,
    PLAN_TEXT,
    PLANS,
    FakeCorpus,
    FakeModel,
    fail_on,
    law_chunk,
    plan_chunk,
)

DOWN = "could not run"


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


@pytest.mark.parametrize("corpus", [FakeCorpus([]), FakeCorpus(PLANS, readable=False)], ids=["empty", "unreachable"])
def test_an_empty_or_unreachable_corpus_stops_the_draw(corpus):
    """With nothing to draw from, the draw says the corpus is unavailable."""
    with pytest.raises(search_modes.CorpusUnavailable):
        search_modes.sample_chunks(corpus, 4)


@pytest.mark.parametrize("count", [0, -1])
def test_a_draw_of_no_chunks_is_refused(count):
    """A count below 1 is a mistake, not an empty draw."""
    with pytest.raises(ValueError, match="at least 1"):
        search_modes.sample_chunks(FakeCorpus(LAWS + PLANS), count)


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


def test_a_corpus_kept_in_a_store_is_drawn_from_through_it(disk_corpus):
    """Half of each kind comes from a store too."""
    assert kinds(search_modes.sample_chunks(disk_corpus, 4, random.Random(1))) == {"law": 2, "municipal": 2}


def test_a_chunk_drawn_from_a_store_comes_with_its_text(disk_corpus):
    """Each chunk read from a store carries its id, title line and text."""
    drawn = search_modes.sample_chunks(disk_corpus, 4, random.Random(1))
    assert all(c["chunk_id"] and c["header"] and c["text"] for c in drawn)


class SqlStore:
    """A corpus store on SQLite in memory: (rowid, chunk) pairs, so that a test chooses how far apart the rowids are."""

    def __init__(self, rows):
        self.chunks = dict(rows)
        self.database = sqlite3.connect(":memory:")
        self.database.execute("CREATE TABLE chunks (rowid INTEGER PRIMARY KEY, kind TEXT, kommun_code TEXT)")
        self.database.executemany("INSERT INTO chunks VALUES (?, ?, ?)",
                                  [(rowid, c["kind"], c["kommun_code"]) for rowid, c in self.chunks.items()])

    def query(self, sql, params=()):
        return self.database.execute(sql, params).fetchall()

    def chunks_by_rowid(self, rowids):
        return {rowid: self.chunks[rowid] for rowid in rowids}


def stored_corpus(rows):
    return SimpleNamespace(store=SqlStore(rows))


# Rowids further apart than 50,000 make a corpus large: its municipal chunks are looked up at random rowids
LARGE = 60_000


def test_a_large_corpus_gives_half_of_each_kind():
    """Where most rowids are municipal, the random lookups find enough of them."""
    rows = [(i, plan_chunk(f"plan{i}")) for i in range(1, LARGE)]
    rows += [(LARGE + i, law_chunk(f"law{i}")) for i in range(5)]
    drawn = search_modes.sample_chunks(stored_corpus(rows), 6, random.Random(1))
    assert (kinds(drawn), len({c["chunk_id"] for c in drawn})) == ({"law": 3, "municipal": 3}, 6)


def test_a_large_corpus_with_few_municipal_chunks_still_gives_them():
    """Chunks the random lookups miss are found by listing the municipal ones."""
    rows = [(1, plan_chunk("first")), (LARGE, plan_chunk("last", kind="page")), (LARGE // 2, law_chunk("law"))]
    drawn = search_modes.sample_chunks(stored_corpus(rows), 4, random.Random(1))
    assert {c["chunk_id"] for c in drawn} == {"first", "last", "law"}


def test_a_large_corpus_leaves_out_chunks_without_a_municipality():
    """A chunk that names no kommun is never drawn by a random lookup either."""
    rows = [(i, plan_chunk(f"nowhere{i}", kommun_code=None, kommun=None)) for i in range(1, LARGE, 2)]
    rows += [(i, plan_chunk(f"plan{i}")) for i in range(2, LARGE, 2)]
    drawn = search_modes.sample_chunks(stored_corpus(rows), 20, random.Random(1))
    assert [c["chunk_id"] for c in drawn if c["chunk_id"].startswith("nowhere")] == []


def test_a_store_without_chunks_stops_the_draw():
    """An empty store is an unavailable corpus."""
    with pytest.raises(search_modes.CorpusUnavailable, match="empty"):
        search_modes.sample_chunks(stored_corpus([]), 4)


# --- the natural question -----------------------------------------------------------------------------------------

def test_the_natural_question_is_the_models_answer_on_one_line():
    """The question comes back trimmed and on one line."""
    model = FakeModel(lambda request: "  Hur stor\nfår byggnaden vara?  ")
    question = search_modes.write_natural_question(plan_chunk("a"), model, "test/model")
    assert question == "Hur stor får byggnaden vara?"


def test_one_request_to_the_given_model_per_question():
    """One question costs one request, to the model asked for."""
    model = FakeModel()
    search_modes.write_natural_question(plan_chunk("a"), model, "test/model")
    assert [request["model"] for request in model.requests] == ["test/model"]


@pytest.mark.parametrize("part", ["Nockhöjden är högst nio meter.", "Vallentuna kommun – Unik rubrik"],
                         ids=["text", "title line"])
def test_the_model_reads_the_chunks_title_line_and_text(part):
    """The model is given the chunk's header and text to write from."""
    model = FakeModel()
    chunk = plan_chunk("a", text="Nockhöjden är högst nio meter.", header="Vallentuna kommun – Unik rubrik")
    search_modes.write_natural_question(chunk, model, "test/model")
    assert part in repr(model.requests)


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


def test_a_law_chunk_without_a_section_has_no_reference_question():
    """Nothing to spell."""
    assert references(dict(law_chunk("a"), section=None)) == []


def test_a_statute_chunk_gives_only_its_own_section():
    """A property label quoted in a law text is not a question about that chunk."""
    chunk = law_chunk("a", text="6 § Se fastigheten Kragsta 5:125 och dnr P2015/12.")
    assert {kind for kind, *_ in references(chunk)} == {"statute"}


@pytest.mark.parametrize("name", ["Kragsta", "KRAGSTA"])
def test_a_property_label_is_asked_with_the_municipality_and_without_the_property_name(name):
    """The user types the municipality and the label."""
    chunk = plan_chunk("a", text=f"Planområdet omfattar fastigheten {name} 5:125.")
    assert references(chunk) == [("property", "Municipality N:N", "Vallentuna 5:125")]


def test_a_property_label_on_the_line_after_its_name_counts():
    """A name and its label broken over two lines are still one property."""
    chunk = plan_chunk("a", text="Planen rör Kragsta\n5:125.")
    assert [text for *_, text in references(chunk)] == ["Vallentuna 5:125"]


@pytest.mark.parametrize("text", [
    "Plankarta i skala 1:1000.", "Skala 1:500 (A1)", "Mötet börjar kl. 18:30.", "Enligt PBL 4:2 krävs detaljplan.",
    "Miljöbalken 7:15 gäller.", "Se Plankarta 1:1000.", "Boverket 2010:900 ändras.", "marken ligger 5:2 meter bort.",
    "Zon A 1:2 berörs.", "Samråd Vallentuna 13:00.", "Lutning 1:3 på släntlutning.", "Taklutning 1:3 tillåts.",
    "Släntlutning 1:2 gäller.", "Förhållandet 1:4 mellan höjd och bredd.",
], ids=["lowercase scale", "scale", "time word", "law short name", "law name ending", "map ending",
        "statute number", "lowercase word", "single letter", "time", "slope", "roof slope", "embankment slope",
        "ratio"])
def test_scales_times_and_law_references_are_not_property_labels(text):
    """Only a number written after a property name counts."""
    assert references(plan_chunk("a", text=text)) == []


def test_a_title_line_ending_in_a_word_does_not_name_a_label_opening_the_text():
    """The header and the text are read apart."""
    chunk = plan_chunk("a", header="Vallentuna kommun – Detaljplan för Kragsta", text="5:125 meter från vägen.")
    assert references(chunk) == []


def test_a_chunk_without_a_municipality_name_has_no_property_question():
    """The question needs the municipality to be typed."""
    chunk = plan_chunk("a", text="Planen rör Kragsta 5:125.", header="Detaljplan", kommun=None)
    assert references(chunk) == []


def test_one_of_several_property_labels_gives_one_question():
    """A chunk with two labels asks about one of them."""
    chunk = plan_chunk("a", text="Planen rör Kragsta 5:125 och Veda 2:3.")
    assert {len(references(chunk, seed)) for seed in range(30)} == {1}


def test_one_of_several_property_labels_is_picked_at_random():
    """The label asked about is not always the same."""
    chunk = plan_chunk("a", text="Planen rör Kragsta 5:125 och Veda 2:3.")
    picks = {text for seed in range(30) for *_, text in references(chunk, seed)}
    assert picks == {"Vallentuna 5:125", "Vallentuna 2:3"}


@pytest.mark.parametrize("text, full, bare", [
    ("Diarienummer P2015/12.", "P2015/12", "2015/12"),
    ("Detaljplanen DP 2015-3 antogs.", "DP 2015-3", "2015-3"),
    ("Se plan p2015/12.", "p2015/12", "2015/12"),
])
def test_a_plan_identifier_is_asked_with_and_without_its_letters(text, full, bare):
    """The identifier as written, then without its prefix."""
    assert references(plan_chunk("a", text=text)) == [("plan", "full", full), ("plan", "without prefix", bare)]


@pytest.mark.parametrize("text", [
    "Beslutad 2015-03-12.", "Byggnadsplan B 45/12.", "Byggnadsplan B 2015/12.", "Ritning P 2015-03-12.",
], ids=["date", "other number", "other letter", "date after P"])
def test_dates_and_other_numbers_are_not_plan_identifiers(text):
    """Only "P" or "DP", a four-digit year and a number count."""
    assert references(plan_chunk("a", text=text)) == []


def test_one_of_several_plan_identifiers_is_picked_with_both_its_spellings():
    """The two plan questions are about the same identifier, picked at random."""
    chunk = plan_chunk("a", text="Planen P2015/12 ersätter P2008/4.")
    picks = {tuple(text for *_, text in references(chunk, seed)) for seed in range(30)}
    assert picks == {("P2015/12", "2015/12"), ("P2008/4", "2008/4")}


def test_one_identifier_written_two_ways_counts_once_as_first_written():
    """Other spacing or case does not make a second identifier."""
    chunk = plan_chunk("a", text="Planen DP 2015/12, även skriven dp2015/12.")
    picks = {tuple(text for *_, text in references(chunk, seed)) for seed in range(30)}
    assert picks == {("DP 2015/12", "2015/12")}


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


@pytest.fixture
def memory_corpus(tmp_path, monkeypatch):
    """Builds a real in-memory retriever over municipal chunks, with only the embedding model faked: `vectors` gives
    each chunk's vector by its id, every question embeds as [1, 0] and is kept in `embedded`."""
    monkeypatch.setattr(index, "INDEX_DIR", tmp_path)

    def build(vectors, chunks, bm25_modes=("stem",)):
        stored = index.VectorStore("st-bge-m3", writable=True)
        stored.add(chunks, np.array([vectors[c["chunk_id"]] for c in chunks], dtype=np.float32))
        stored.save()
        embedded = []

        class Model:
            def __init__(self, config):
                pass

            def embed_query(self, text):
                embedded.append(text)
                return [1.0, 0.0]

        monkeypatch.setattr(memory, "Embedder", Model)
        retriever = memory.LocalRetriever(chunks, model="st-bge-m3", bm25_modes=bm25_modes, device="cpu")
        retriever.embedded = embedded
        return retriever

    return build


def two_plans(memory_corpus):
    target, other = plan_chunk("target"), plan_chunk("other", text="Nockhöjden är högst nio meter.")
    return memory_corpus({"target": [1.0, 0.0], "other": [0.6, 0.8]}, [target, other]), target


def test_each_mode_embeds_the_question_as_written(memory_corpus):
    """Semantic and hybrid search embed the question itself, as the chat does with its Swedish query."""
    corpus, target = two_plans(memory_corpus)
    search_modes.search_question(corpus, natural("Hur hög får byggnaden vara?"), target)
    assert corpus.embedded == ["Hur hög får byggnaden vara?"] * 2


def test_a_configured_reranker_does_not_reorder_the_results(memory_corpus):
    """The test compares the three modes as they are, without a reranker."""
    corpus, target = two_plans(memory_corpus)

    class PrefersTheOther:
        def predict(self, pairs, **settings):
            return np.array([1.0 if "Nockhöjden" in text else 0.0 for _, text in pairs])

    corpus.reranker = PrefersTheOther()
    found = search_modes.search_question(corpus, natural("Byggnadsarea?"), target)
    assert found["semantic"].rank == 1


def test_keyword_and_hybrid_search_match_swedish_stems(memory_corpus):
    """Both match words by their Swedish stems, as the chat's keyword search does, not by parts of compounds."""
    target = plan_chunk("target", text="En brygga får anläggas.", header="Plan")
    compound = plan_chunk("compound", text="Dispensen från strandskyddet.", header="Plan")
    filler = plan_chunk("filler", header="Plan", text="Bryggor nämns här bland många andra helt orelaterade ord "
                                                      "om vägar, ledningar, träd, parkering och belysning.")
    corpus = memory_corpus({"compound": [1.0, 0.0], "target": [0.8, 0.6], "filler": [0.0, 1.0]},
                           [target, compound, filler], bm25_modes=("compound", "stem"))
    found = search_modes.search_question(corpus, natural("strandskyddsdispens brygga"), target)
    assert (found["keyword"].rank, found["hybrid"].rank) == (1, 1)


def test_an_in_memory_corpus_without_the_stem_index_is_searched_with_the_one_it_has(memory_corpus):
    """Keyword search still runs on a retriever built for compounds only."""
    target, other = plan_chunk("target"), plan_chunk("other", text="Nockhöjden är högst nio meter.")
    corpus = memory_corpus({"target": [1.0, 0.0], "other": [0.6, 0.8]}, [other, target], bm25_modes=("compound",))
    found = search_modes.search_question(corpus, natural("byggnadsarea"), target)
    assert found["keyword"].rank == 1


def test_an_in_memory_corpus_without_a_keyword_index_runs_semantic_search_only(memory_corpus):
    """A retriever built for dense search has no BM25 index: keyword and hybrid could not run, the run goes on."""
    corpus, target = two_plans_without_keyword_index(memory_corpus)
    found = search_modes.search_question(corpus, natural("byggnadsarea"), target)
    assert (found["keyword"], found["hybrid"], found["semantic"].rank) == (None, None, 1)


def two_plans_without_keyword_index(memory_corpus):
    target, other = plan_chunk("target"), plan_chunk("other", text="Nockhöjden är högst nio meter.")
    corpus = memory_corpus({"target": [1.0, 0.0], "other": [0.6, 0.8]}, [target, other], bm25_modes=())
    return corpus, target


HEAD =law_chunk("head", text="6 § Bygglov krävs för nybyggnad.")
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


def test_a_search_that_fails_once_while_the_question_embeds_is_tried_again():
    """One passing failure does not stop the run."""
    target = plan_chunk("target")
    found = search_modes.search_question(FakeCorpus([target], dense_failures=1), natural(), target)
    assert found["semantic"].rank == 1


def test_a_search_that_keeps_failing_while_the_question_embeds_blames_the_corpus():
    """The embedding cannot explain the failure, so the corpus is unavailable."""
    target = plan_chunk("target")
    with pytest.raises(search_modes.CorpusUnavailable):
        search_modes.search_question(FakeCorpus([target], dense_failures=2), natural(), target)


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


def four_ranks():
    """A row of four natural questions: semantic finds them 1st, 3rd, 8th and not at all, keyword always 1st."""
    rows = [searched(natural(f"q{i}"), plan_chunk(f"c{i}"), semantic=rank) for i, rank in enumerate([1, 3, 8, None])]
    (row,) = report_of(*rows).rows
    return row


def test_a_row_names_its_kind_and_counts_its_questions():
    """The natural row has no spelling and holds every natural question."""
    row = four_ranks()
    assert (row.kind, row.spelling, row.questions) == ("natural", None, 4)


def test_the_table_gives_the_share_found_in_the_top_1_5_and_10():
    """Each share is counted over the row's questions."""
    score = four_ranks().modes["semantic"]
    assert (score.questions, score.top1, score.top5, score.top10) == (4, 0.25, 0.5, 0.75)


def test_each_mode_has_its_own_shares():
    """One mode's misses do not lower another's shares."""
    score = four_ranks().modes["keyword"]
    assert (score.top1, score.top5, score.top10) == (1.0, 1.0, 1.0)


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


def one_question_not_embedded():
    return report_of(searched(natural("a"), plan_chunk("a")),
                     searched(natural("b"), plan_chunk("b"), semantic=DOWN, hybrid=DOWN))


def test_a_mode_that_could_not_run_is_left_out_of_its_shares():
    """Shares count only the questions the mode searched."""
    modes = one_question_not_embedded().rows[0].modes
    assert (modes["semantic"].questions, modes["semantic"].top1, modes["keyword"].questions) == (1, 1.0, 2)


def test_the_result_counts_the_questions_without_an_embedding():
    """A question semantic search could not run is counted once."""
    assert one_question_not_embedded().without_embedding == 1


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


def one_miss():
    """The miss of a question semantic search had 2nd and keyword search did not find, with its sampled chunk."""
    chunk = plan_chunk("target")
    (miss,) = report_of(searched(natural("Vad gäller?"), chunk, semantic=2, keyword=None)).misses
    return miss, chunk


def test_a_miss_names_its_question_and_the_chunk_it_was_written_from():
    """The question, its kind and the sampled chunk are kept."""
    miss, _chunk = one_miss()
    assert (miss.question, miss.kind, miss.chunk.chunk_id) == ("Vad gäller?", "natural", "target")


@pytest.mark.parametrize("part", ["Vallentuna", "Detaljplan för centrum"])
def test_a_municipal_chunk_is_named_by_its_municipality_and_title(part):
    """A reader sees where the sampled chunk comes from."""
    assert part in one_miss()[0].chunk.source


def test_a_miss_shows_the_sampled_chunks_text():
    """The text the question was written from is shown."""
    miss, chunk = one_miss()
    assert chunk["text"] in miss.chunk.text


def test_a_miss_shows_the_chunks_rank_in_each_mode():
    """Each mode says where it had the chunk, None for not found."""
    assert one_miss()[0].ranks == {"semantic": 2, "keyword": None, "hybrid": 1}


@pytest.mark.parametrize("part", ["Plan- och bygglag", "9 kap. 6 §"])
def test_a_statute_chunk_is_named_by_its_law_and_section(part):
    """A law chunk's source reads as its law and section."""
    (miss,) = report_of(searched(statute(), HEAD, keyword=None, heading=False)).misses
    assert part in miss.chunk.source


def miss_without_semantic():
    target, first, second = plan_chunk("target"), plan_chunk("first"), plan_chunk("second")
    results = {"semantic": None, "keyword": search_modes.ModeResult(None, (first, second)),
               "hybrid": search_modes.ModeResult(1, (target,))}
    (miss,) = report_of((natural(), target, results)).misses
    return miss


def test_a_miss_shows_the_top_results_of_each_mode_that_ran():
    """The results of each mode sit beside the miss; a mode that did not run has no entry."""
    assert {mode: [hit.chunk_id for hit in hits] for mode, hits in miss_without_semantic().top.items()} == {
        "keyword": ["first", "second"], "hybrid": ["target"]}


def test_a_mode_that_could_not_run_has_no_rank_in_a_miss():
    """Only the modes that searched the question have a rank."""
    assert set(miss_without_semantic().ranks) == {"keyword", "hybrid"}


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


def test_no_searched_question_gives_no_rows():
    """A kind without questions has no row."""
    assert report_of(skipped=2).rows == []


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


def progress_of(model=None):
    calls = []
    run(two_chunk_corpus(), model, on_progress=lambda *progress: calls.append(progress))
    return calls


def test_a_run_searches_a_natural_question_and_the_references_of_each_chunk():
    """Every sampled chunk gets its natural question and its reference questions."""
    assert totals(run(two_chunk_corpus())) == {"natural": 2, "statute": 4, "property": 1}


def test_a_chunk_without_a_natural_question_is_skipped_whole_and_counted():
    """When the model fails on a chunk, none of its questions are searched and the run goes on."""
    report = run(two_chunk_corpus(), FakeModel(fail_on(PLAN_TEXT)))
    assert (report.skipped, totals(report)) == (1, {"natural": 1, "statute": 4})


def test_a_run_that_could_write_no_question_fails_instead_of_showing_an_empty_table():
    """Every chunk skipped leaves nothing to report: the run fails and says why, as a model that answers nothing."""
    with pytest.raises(search_modes.NoQuestionsWritten, match="any of the 2 sampled chunks. The model answered with nothing"):
        run(two_chunk_corpus(), FakeModel(lambda request: ""))


def test_a_run_whose_requests_all_fail_gives_the_reason_of_the_failure():
    """A key without credits reaches the user as its message, not as an empty table."""
    def refuse(request):
        raise RuntimeError("Payment required: no credits left")

    with pytest.raises(search_modes.NoQuestionsWritten, match="no credits left"):
        run(two_chunk_corpus(), FakeModel(refuse))


def test_a_run_whose_model_answers_nothing_stops_after_a_few_chunks():
    """A model that fails every request is not asked for all the chunks: the run stops and says so."""
    asked = []

    def refuse(request):
        asked.append(request)
        raise RuntimeError("Payment required: no credits left")

    corpus = FakeCorpus([plan_chunk(str(number), text=f"Kragsta {number}:1 får bebyggas.") for number in range(12)])
    with pytest.raises(search_modes.NoQuestionsWritten, match="first 5 of the 12 sampled chunks.*no credits left"):
        search_modes.run_search_test(corpus, FakeModel(refuse), "test/model", 12, rng=random.Random(1))
    assert len(asked) == 5


def test_progress_starts_at_the_draw():
    """The first report has the chunks drawn and nothing done."""
    assert progress_of()[0] == (2, 0, 0)


def test_progress_ends_with_every_chunk_done():
    """The last report has every chunk done and every question searched."""
    assert progress_of()[-1] == (2, 2, 7)


def test_progress_never_goes_back():
    """The count of questions searched only grows."""
    questions = [done for *_, done in progress_of()]
    assert questions == sorted(questions)


def test_progress_is_reported_as_each_question_finishes():
    """Every count from none to all is reported."""
    assert {done for *_, done in progress_of()} == set(range(8))


def test_a_skipped_chunk_counts_as_done():
    """The progress of a run with a skipped chunk still ends complete."""
    assert progress_of(FakeModel(fail_on(PLAN_TEXT)))[-1] == (2, 2, 5)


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


def test_a_run_without_embeddings_counts_what_semantic_search_could_not_run():
    """Every question is counted as not embedded."""
    assert run(two_chunk_corpus(embedding_works=False)).without_embedding == 7


def test_a_run_without_embeddings_still_reports_keyword_search():
    """Keyword results show, semantic has no score."""
    natural_row = run(two_chunk_corpus(embedding_works=False)).rows[0]
    assert (natural_row.modes["semantic"], natural_row.modes["keyword"].questions) == (None, 2)
