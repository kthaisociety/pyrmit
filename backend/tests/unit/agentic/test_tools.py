"""agentic.tools on fake corpora: what each tool tells the agent when a call fails or matches nothing, where a result
stops and how to get the rest, the source ids it gives, and that a description names the arguments and limits its
tool has; ids as the model writes them, section formats, document filters, map labels on a scan, miscopied citations,
and reading a pinned plan's documents in memory and through the hosted corpus's SQL. No real services (PCR-0011)."""

import inspect
import json
import re
import sqlite3
from types import SimpleNamespace

import pytest

from agentic import tools as tools_module
from agentic.tools import TOOL_SCHEMAS, CorpusTools, run_tool
from localrag.store import DiskStore

# The kommuner the tools read, with county and website; the gazetteer's are those of tests/unit/conftest.py, where
# Kårsta is a locality of both
KOMMUNER = [
    {"code": "0115", "name": "Vallentuna kommun", "short_name": "Vallentuna", "county": "Stockholms län",
     "website": "https://www.vallentuna.se"},
    {"code": "1880", "name": "Örebro kommun", "short_name": "Örebro", "county": "Örebro län",
     "website": "https://www.orebro.se"},
]


def nothing_found(query, **kwargs):
    """A search service that finds nothing."""
    return {"law": [], "local": [], "kommuner": []}


@pytest.fixture
def build(tmp_path, monkeypatch):
    """Builds the tools as the app does, CorpusTools(retriever): over chunks held in memory, or over `store` (the
    hosted corpus's SQL), with the kommun list and the plan registry read from files in a temp folder and `search`
    as the search service."""
    def build(chunks=(), plans=(), search=nothing_found, store=None):
        kommuner, registry = tmp_path / "kommuner_of_the_tools.json", tmp_path / "plans.jsonl"
        kommuner.write_text(json.dumps(KOMMUNER, ensure_ascii=False), encoding="utf-8")
        registry.write_text("".join(json.dumps(plan, ensure_ascii=False) + "\n" for plan in plans), encoding="utf-8")
        monkeypatch.setattr(tools_module, "MUNICIPALITIES_PATH", kommuner)
        monkeypatch.setattr(tools_module, "PLANS_PATH", registry)
        retriever = SimpleNamespace(bm25={}, places=SimpleNamespace(detect=lambda place: []), search=search)
        if store is None:
            retriever.chunks = list(chunks)
        else:
            retriever.store = store
        return CorpusTools(retriever)
    return build


def _schema(name):
    return next(schema for schema in TOOL_SCHEMAS if schema["name"] == name)


# --- a kommun's documents, the statutes and the plan registry -------------------------------------------------------

PLAN, FIRST = "pdf:0115:aa", "aa00000000000000"  # the plan document of the fake kommun and its first chunk
PBL, MB = "ffff000000000001", "ffff000000000002"


def _chunk_ids(doc, count):
    return [f"{doc}{index:0{16 - len(doc)}d}" for index in range(count)]


def _document(doc, doc_type, title, texts):
    return [{"chunk_id": chunk_id, "doc_id": f"pdf:0115:{doc}", "kind": "pdf", "doc_type": doc_type, "title": title,
             "kommun": "Vallentuna", "kommun_code": "0115", "url": None, "header": "", "text": text, "chunk_index": index}
            for index, (chunk_id, text) in enumerate(zip(_chunk_ids(doc, len(texts)), texts))]


def _law(chunk_id, title, section, text):
    return {"chunk_id": chunk_id, "doc_id": f"law:{chunk_id}", "kind": "law", "title": title, "header": "",
            "text": text, "section": section, "chunk_index": 0}


def _plan(name, documents=(), provisions=(), status="in_force", page=None):
    return {"plan_id": name.lower(), "kommun_code": "0115", "kommun": "Vallentuna", "name": name, "plan_number": None,
            "status": status, "laga_kraft": None, "adopted": None, "page": page, "provisions": list(provisions),
            "documents": [{"doc_id": doc_id, "role": "plankarta", "title": name, "scanned": False}
                          for doc_id in documents]}


def _rule(code, text, topics, chunk_id=FIRST):
    return {"code": code, "text": text, "law_ref": None, "topics": topics, "doc_id": PLAN, "chunk_id": chunk_id}


DOCUMENTS = (_document("aa", "detaljplan", "Planbeskrivning Kårsta", ["Högsta nockhöjd 7 meter", "nockhöjd 5 meter", "x"])
             + _document("bb", "oversiktsplan", "Översiktsplan 2040", ["Ny bebyggelse, nockhöjd anpassas"])
             + _document("cc", "taxa", "Taxa bygglov", ["avgift 5000 kronor"]))
LAWS = [_law(PBL, "Plan- och bygglag (2010:900)", "1 kap. 4 §", "nockhöjd i lagen"),
        _law(MB, "Miljöbalk (1998:808)", "7 kap. 15 §", "Strandskydd")]
PLANS = [_plan("Kårsta", [PLAN], [_rule("e1", "Största byggnadsarea 120 m2", ["building_area"]),
                                  _rule("h1", "Högsta nockhöjd 7 meter", ["height"], chunk_id=None)]),
         _plan("Lindholmen", [f"pdf:0115:l{n}" for n in range(6)]),
         _plan("Ormsta", page={"doc_id": "page:0115:ormsta", "url": "https://www.vallentuna.se/ormsta"})]


@pytest.fixture
def tools(build):
    """Three documents of Vallentuna and two statutes; three plans: one with two provisions (one tied to no chunk),
    one with six documents, one that is only a web page."""
    return build(DOCUMENTS + LAWS, PLANS)


@pytest.fixture
def map_tools(tools, tmp_path, monkeypatch):
    """The plan Kårsta's plankarta as a two-page PDF with a text layer: page 1 the legend, page 2 the map."""
    import pymupdf

    from corpus import pdf_files

    monkeypatch.setattr(pdf_files, "WEB_DIR", tmp_path)
    monkeypatch.setattr(pdf_files, "CACHE_DIR", tmp_path / "cache")
    (tmp_path / "0115" / "pdf").mkdir(parents=True)
    pdf = pymupdf.open()
    pdf.new_page(width=600, height=400).insert_text((100, 100), "Planbestämmelser")
    page = pdf.new_page(width=600, height=400)
    page.insert_text((100, 100), "5:125")
    page.insert_text((140, 100), "e1")
    pdf.save(tmp_path / "0115" / "pdf" / "aa.pdf")
    return tools


@pytest.fixture
def scan_tools(tools, tmp_path, monkeypatch):
    """A plankarta without a text layer and the words the OCR read on it: the property number, read with a point, with
    the code e1 beside it, and the code e2 far from it."""
    import pymupdf

    from corpus import pdf_files

    monkeypatch.setattr(pdf_files, "WEB_DIR", tmp_path)
    (tmp_path / "0115" / "pdf").mkdir(parents=True)
    (tmp_path / "0115" / "ocr").mkdir()
    pdf = pymupdf.open()
    pdf.new_page(width=600, height=400).draw_rect(pymupdf.Rect(50, 50, 550, 350), color=(0, 0, 0))
    pdf.save(tmp_path / "0115" / "pdf" / "dd.pdf")
    (tmp_path / "0115" / "ocr" / "dd.json").write_text(json.dumps({"engine": "rapid-v6-medium", "words": [
        [0, 100, 100, 130, 110, "5.125", 0.9], [0, 140, 100, 150, 110, "e1", 0.9], [0, 500, 300, 520, 310, "e2", 0.8]]}))
    return tools


SCAN = "pdf:0115:dd"


# --- what the agent is told about a tool ------------------------------------------------------------------------------

def test_a_description_names_exactly_the_arguments_its_tool_takes():
    """The parameters the agent is told about are the tool function's, all of them and no other (the old doc_type of
    list_documents aside), so every argument can be reached."""
    def taken(name):
        return set(inspect.signature(getattr(CorpusTools, name)).parameters) - {"self", "doc_type"}
    told = {schema["name"]: set(schema["parameters"]["properties"]) for schema in TOOL_SCHEMAS}
    assert {name: sorted(told[name] ^ taken(name)) for name in told if told[name] != taken(name)} == {}


@pytest.mark.parametrize("name", ["find_kommun", "list_documents", "plans"])
def test_a_lookup_says_its_lines_cannot_be_cited_and_which_tool_gives_a_source(name):
    """The three lookups give no source id: their descriptions say so and name a tool whose result can be cited."""
    description = _schema(name)["description"]
    assert "cited" in description and re.search(r"\b(search|grep|read|plan_rules)\b", description)


def _most_search_hits(build):
    hits = [SimpleNamespace(chunk=chunk) for chunk in _document("aa", "detaljplan", "Planbeskrivning", ["stycke"] * 120)]
    tools = build(search=lambda query, k, **kwargs: {"law": [], "local": hits[:k], "kommuner": ["0115"]})
    return len(tools.search("stycke", scope="kommun", k=999).chunk_ids)


def _most_grep_passages(build):
    tools = build(_document("aa", "detaljplan", "Planbeskrivning", ["stycke"] * 120))
    return len(tools.grep("stycke", kommun="0115", max_results=999).chunk_ids)


def _most_listed_documents(build):
    tools = build([chunk for n in range(120) for chunk in _document(f"d{n:03d}", "detaljplan", f"Plan {n:03d}", ["x"])])
    return tools.list_documents("0115", limit=999).text.count("\npdf:0115:")


def _most_read_chunks(build):
    tools = build(_document("aa", "detaljplan", "Planbeskrivning", ["stycke"] * 120))
    return len(tools.read(doc_id=PLAN, count=999).chunk_ids)


def _most_listed_plans(build):
    tools = build(plans=[_plan(f"Plan {n:03d}") for n in range(120)])
    return sum(line.startswith("plan ") for line in tools.plans("0115", limit=999).text.splitlines())


@pytest.mark.parametrize("name, most", [("search", _most_search_hits), ("grep", _most_grep_passages),
                                        ("list_documents", _most_listed_documents), ("read", _most_read_chunks),
                                        ("plans", _most_listed_plans)])
def test_a_tool_shows_at_most_the_number_its_description_gives(build, name, most):
    """Asked for more than there is room for, a tool shows the most its description says one call gives."""
    assert re.search(rf"\bmax {most(build)}\b", json.dumps(_schema(name)))


# --- find_kommun ------------------------------------------------------------------------------------------------------

def test_find_kommun_says_how_many_documents_the_corpus_holds_of_the_kommun(tools):
    text = tools.find_kommun("Vallentuna").text
    assert text.startswith("Vallentuna (0115)") and "3 documents in the corpus" in text


def test_find_kommun_lists_the_kommun_named_outright_first(tools):
    """Kårsta is a place in two kommuner: the one the question names comes first."""
    assert tools.find_kommun("Kårsta, Örebro").text.startswith("Örebro (1880)")


def test_find_kommun_says_when_the_corpus_holds_nothing_of_a_kommun(tools):
    assert "no documents in this corpus" in tools.find_kommun("Örebro").text


def test_find_kommun_does_not_find_a_place_no_kommun_has(tools):
    assert tools.find_kommun("Atlantis").error == "not_found"


def test_corpus_kommuner_lists_the_kommuner_the_corpus_has_documents_of(tools):
    assert tools.corpus_kommuner() == ["0115"]


# --- search -----------------------------------------------------------------------------------------------------------

def _finds_one_of_each(query, **kwargs):
    """A search service with one hit among the statutes and one among the kommun documents."""
    return {"law": [SimpleNamespace(chunk=LAWS[0])], "local": [SimpleNamespace(chunk=DOCUMENTS[0])], "kommuner": ["0115"]}


def test_search_gives_each_hit_with_its_citation_tag(build):
    assert f"[c:{FIRST}]" in build(DOCUMENTS + LAWS, search=_finds_one_of_each).search("nockhöjd").text


def test_search_returns_the_statutes_before_the_kommun_documents(build):
    assert build(DOCUMENTS + LAWS, search=_finds_one_of_each).search("nockhöjd").chunk_ids == [PBL, FIRST]


def test_a_statute_search_leaves_the_kommun_documents_out(build):
    assert build(DOCUMENTS + LAWS, search=_finds_one_of_each).search("nockhöjd", scope="law").chunk_ids == [PBL]


def test_search_refuses_a_kommun_it_does_not_know(tools):
    """An unknown kommun is an error naming find_kommun, not a search over every kommun."""
    result = tools.search("bygglov", kommun="Atlantis")
    assert result.error == "not_found" and "find_kommun" in result.text


def test_search_refuses_a_scope_it_does_not_have(tools):
    """A scope outside law, kommun and all is refused, never read as 'all'."""
    assert tools.search("bygglov", scope="laws").error == "bad_args"


def test_search_refuses_a_document_type_it_does_not_have(tools):
    assert tools.search("bygglov", doc_types=["plankarta"]).error == "bad_args"


def test_a_search_that_finds_nothing_says_what_to_try(tools):
    """No hit is an answer, not a failed call, and it names another way to look."""
    result = tools.search("bygglov", kommun="0115", doc_types=["taxa"])
    assert not result.error and "No results." in result.text and "grep" in result.text


# --- grep -------------------------------------------------------------------------------------------------------------

def test_grep_over_a_kommun_also_looks_in_the_statutes(tools):
    """Two chunks of the plan, one of the översiktsplan and one of the law."""
    assert tools.grep("nockhöjd", kommun="0115").text.startswith("4 matching chunks")


def test_grep_keeps_to_the_document_types_asked_for(tools):
    assert tools.grep("nockhöjd", kommun="0115", doc_types=["detaljplan"]).chunk_ids == _chunk_ids("aa", 2)


def test_a_document_filter_leaves_the_statutes_out_of_grep(tools):
    """The building act's title holds "bygg" too, and its text the first word."""
    assert tools.grep("nockhöjd|avgift", kommun="0115", title_contains="bygg").chunk_ids == _chunk_ids("cc", 1)


def test_grep_keeps_to_the_documents_whose_title_holds_the_words(tools):
    assert tools.grep("nockhöjd", kommun="0115", title_contains="översikt").text.startswith("1 matching")


def test_grep_refuses_a_document_type_it_does_not_have(tools):
    assert tools.grep("x", kommun="0115", doc_types="plankarta").error == "bad_args"


def test_grep_needs_a_kommun_or_the_statutes_only(tools):
    assert "needs a kommun" in tools.grep("nockhöjd").text


def test_grep_refuses_a_kommun_it_does_not_know(tools):
    assert "Unknown kommun" in tools.grep("nockhöjd", kommun="Atlantis").text


def test_grep_refuses_a_pattern_that_is_no_regex(tools):
    result = tools.grep("(", kommun="0115")
    assert result.error == "bad_args" and result.text.startswith("Invalid regex")


@pytest.mark.parametrize("arguments", [{"scope": "plans"}, {"output": "list"}])
def test_grep_refuses_a_choice_it_does_not_have(tools, arguments):
    """A scope or output outside the listed ones is refused, never read as the default."""
    assert tools.grep("nockhöjd", kommun="0115", **arguments).error == "bad_args"


@pytest.mark.parametrize("pattern", ["", "  "])
def test_grep_refuses_an_empty_pattern(tools, pattern):
    """A pattern with nothing in it would match every chunk: it is refused."""
    assert tools.grep(pattern, kommun="0115").error == "bad_args"


def test_a_statute_grep_ignores_a_kommun_it_does_not_need(tools):
    """With scope='law' a kommun no kommun matches does not fail the call."""
    result = tools.grep("nockhöjd", kommun="Atlantis", scope="law")
    assert not result.error and result.chunk_ids == [PBL]


def test_grep_says_how_many_matches_it_does_not_show_and_how_to_reach_them(tools):
    text = tools.grep("nockhöjd", kommun="0115", max_results=1).text
    assert "3 more not shown" in text and "max_results" in text


def test_grep_says_its_count_is_a_floor_at_the_limit_its_description_gives(build):
    """A count that reaches the number the description says grep counts up to may have stopped there."""
    limit = int(re.search(r"counted up to (\d+)", _schema("grep")["description"]).group(1))
    tools = build(_document("aa", "detaljplan", "Planbeskrivning", ["stycke"] * limit))
    assert tools.grep("stycke", kommun="0115").text.startswith(f"{limit} matching chunks or more")


def test_a_grep_that_finds_nothing_says_what_to_try(tools):
    """No match is an answer, not a failed call, and it names another way to look."""
    result = tools.grep("prickmark", kommun="0115")
    assert not result.error and result.text.startswith("0 matching chunks") and "search" in result.text


def test_grep_by_document_counts_the_chunks_and_the_documents(tools):
    result = tools.grep("nockhöjd", kommun="0115", output="documents")
    assert result.text.startswith("4 matching chunks in 3 documents")


def test_grep_by_document_puts_the_document_with_most_matches_first(tools):
    first = tools.grep("nockhöjd", kommun="0115", output="documents").text.splitlines()[1]
    assert first.startswith(PLAN) and "2 matching chunk(s)" in first


def test_grep_by_document_returns_one_chunk_of_each_document(tools):
    assert len(tools.grep("nockhöjd", kommun="0115", output="documents").chunk_ids) == 3


# --- list_documents ---------------------------------------------------------------------------------------------------

def _listed(result):
    """The doc ids a listing shows, in its order."""
    return [line.split(" | ")[0] for line in result.text.splitlines()[1:]]


def test_list_documents_keeps_to_the_document_types_asked_for(tools):
    """By title: the taxa before the översiktsplan."""
    assert _listed(tools.list_documents("0115", doc_types=["oversiktsplan", "taxa"])) == ["pdf:0115:cc", "pdf:0115:bb"]


def test_list_documents_still_takes_its_old_doc_type_parameter(tools):
    assert _listed(tools.list_documents("0115", doc_type="detaljplan")) == [PLAN]


def test_list_documents_says_where_the_next_page_starts(tools):
    assert "showing 1-2; next page: offset=2" in tools.list_documents("0115", limit=2).text


def test_the_last_page_of_list_documents_names_no_next_page(tools):
    assert "showing 3-3)" in tools.list_documents("0115", limit=2, offset=2).text


def test_list_documents_says_what_the_kommun_holds_when_the_filter_matches_nothing(tools):
    """A filter no document passes gets the counts per type of the documents there are, not an empty list."""
    result = tools.list_documents("0115", doc_types=["avlopp"])
    assert not result.error and result.text.startswith("0 documents") and re.search(r"taxa\W{1,4}1\b", result.text)


def test_list_documents_refuses_a_page_past_the_end(tools):
    result = tools.list_documents("0115", offset=3)
    assert result.error == "bad_args" and "3 documents" in result.text


# --- read: where it stops ---------------------------------------------------------------------------------------------

def test_read_needs_an_id(tools):
    """A call with neither chunk_id nor doc_id says so, instead of an unknown id 'None'."""
    assert tools.read().error == "bad_args"


def test_read_shows_a_chunk_longer_than_its_limit(tools, monkeypatch):
    """A chunk over the character limit is still shown: a read never comes back without text."""
    monkeypatch.setattr(tools_module, "READ_LIMIT", 3)
    assert tools.read(doc_id=PLAN).chunk_ids == [FIRST]


def test_read_ends_with_the_call_that_continues(tools):
    assert f"More to read: read(doc_id='{PLAN}', start=1)" in tools.read(doc_id=PLAN, count=1).text


def test_following_the_call_a_read_ends_with_reads_every_chunk_once(tools):
    seen, start = [], 0
    for _ in range(4):
        result = tools.read(doc_id=PLAN, start=start, count=1)
        seen += result.chunk_ids
        if "start=" not in result.text:
            break
        start = int(result.text.rsplit("start=", 1)[1].split(")")[0])
    assert seen == _chunk_ids("aa", 3)


def test_read_refuses_a_start_past_the_end(tools):
    result = tools.read(doc_id=PLAN, start=99)
    assert result.error == "bad_args" and "past the end" in result.text


# --- read: ids as the model writes them -------------------------------------------------------------------------------

ID_DOC = "pdf:0115:9f7dbdbeeb1b2010"
ID_CHUNKS = ["a1cbd51fb395f18a", "b2cbd51fb395f18a"]


@pytest.fixture
def id_tools(build):
    """One document whose ids look like the corpus's: a 16-character hash for the document and for each chunk."""
    return build([{"chunk_id": chunk_id, "doc_id": ID_DOC, "kind": "pdf", "doc_type": "detaljplan",
                   "title": "Planbeskrivning", "kommun": "Vallentuna", "kommun_code": "0115", "url": None, "header": "",
                   "text": text, "chunk_index": index}
                  for index, (chunk_id, text) in enumerate(zip(ID_CHUNKS, ["first", "second"]))])


@pytest.mark.parametrize("chunk_id", ["a1cbd51fb395f18a", "c:a1cbd51fb395f18a", "[c:a1cbd51fb395f18a]", "a1cbd51f",
                                      "pdf:0115:9f7dbdbeeb1b2010", "0115:9f7dbdbeeb1b2010",
                                      "c:9f7dbdbeeb1b2010", "doc pdf:0115:9f7dbdbeeb1b2010",
                                      "doc:pdf:0115:9f7dbdbeeb1b2010",  # agentic.replay 2026-10-25
                                      "page:0115:a1cbd51fb395f18a"])  # a chunk id glued to a doc prefix
def test_read_accepts_ids_as_written(id_tools, chunk_id):
    assert id_tools.read(chunk_id=chunk_id).chunk_ids == ID_CHUNKS


@pytest.mark.parametrize("doc_id", ["doc pdf:0115:9f7dbdbeeb1b2010", "(doc pdf:0115:9f7dbdbeeb1b2010)",
                                    "c:a1cbd51fb395f18a", "0115:9f7dbdbeeb1b2010"])
def test_read_accepts_a_doc_id_as_written(id_tools, doc_id):
    assert id_tools.read(doc_id=doc_id).chunk_ids == ID_CHUNKS


@pytest.mark.parametrize("chunk_id", ["c:page0115:9f7dbdbeeb1b2010", "c6c0157249a0f646", "a4"])
def test_read_falls_back_on_the_doc_id(id_tools, chunk_id):
    """A stale or invented chunk id next to a valid doc_id (forms found by agentic.replay in stored runs)."""
    result = id_tools.read(chunk_id=chunk_id, doc_id=ID_DOC)
    assert result.chunk_ids == ID_CHUNKS and not result.error


def test_read_names_a_chunk_id_the_corpus_does_not_hold(id_tools):
    assert id_tools.read(chunk_id="nope").text.startswith("Unknown chunk_id")


# --- law_section ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, normalized", [
    ("9 kap. 4 §", "9 kap. 4 §"), ("9 kap 4§", "9 kap. 4 §"), ("9:4", "9 kap. 4 §"), ("9 kap. 4a §", "9 kap. 4 a §"),
    ("7 kap. 18 c § punkt 1", "7 kap. 18 c §"), ("13 §", "13 §"), ("6a kap. 2 §", "6 a kap. 2 §"),
    ("2 kap. 3 § första stycket", "2 kap. 3 §"), ("9 kap. 4 a", "9 kap. 4 a §"),
])
def test_normalize_section(raw, normalized):
    assert tools_module.normalize_section(raw) == normalized


def test_law_section_takes_a_law_named_without_diacritics(tools):
    assert tools.law_section("Miljobalken", "7:15").chunk_ids == [MB]


def test_law_section_says_which_law_it_took_the_name_for_when_the_section_is_missing(tools):
    result = tools.law_section("MB", "99 kap. 1 §")
    assert result.error == "not_found" and "Miljöbalk (1998:808)" in result.text


def test_law_section_lists_the_laws_when_it_knows_none_by_that_name(tools):
    assert "Plan- och bygglag (2010:900)" in tools.law_section("Skogsvårdslagen", "1 §").text


def test_law_section_points_to_the_renumbering_of_the_ninth_chapter_of_the_building_act(tools):
    assert "SFS 2025:974" in tools.law_section("PBL", "9 kap. 30 §").text


# --- plans ------------------------------------------------------------------------------------------------------------

def test_plans_says_which_page_it_shows_and_where_the_next_starts(tools):
    assert tools.plans("0115", limit=2).text.startswith("3 of 3 plans (showing 1-2; next page: offset=2")


def test_following_the_offsets_lists_every_plan_once(tools):
    pages = tools.plans("0115", limit=2).text + tools.plans("0115", limit=2, offset=2).text
    assert [pages.count(f"| {name} |") for name in ("Kårsta", "Lindholmen", "Ormsta")] == [1, 1, 1]


def test_plans_refuses_a_page_past_the_end(tools):
    assert tools.plans("0115", offset=3).error == "bad_args"


def test_plans_keeps_to_the_status_asked_for(build):
    tools = build(plans=[_plan("Kårsta"), _plan("Ormsta", status="adopted")])
    assert tools.plans("0115", status="adopted").text.startswith("1 of 2 plans")


def test_plans_refuses_a_status_it_does_not_have(tools):
    """A status outside the listed ones is refused with the list, instead of matching no plan."""
    result = tools.plans("0115", status="gällande")
    assert result.error == "bad_args" and "in_force" in result.text


def test_plans_reads_any_as_no_status_filter(tools):
    """'any', which the model writes for no filter, is not a status no plan has."""
    assert tools.plans("0115", status="any").text.startswith("3 of 3 plans")


def test_plans_says_how_many_documents_of_a_plan_it_leaves_out(tools):
    assert "+2 more" in tools.plans("0115", query="Lindholmen").text


def test_plans_shows_the_web_page_of_a_plan_without_a_pdf(tools):
    assert "page:0115:ormsta" in tools.plans("0115", query="Ormsta").text


def test_plans_that_match_nothing_say_what_to_try(tools):
    """No plan is an answer, not a failed call, and it names another way to look."""
    result = tools.plans("0115", query="Atlantis")
    assert not result.error and result.text.startswith("0 of 3 plans") and "list_documents" in result.text


def test_plans_says_when_the_registry_holds_no_plan_of_the_kommun(build):
    result = build(DOCUMENTS).plans("0115")
    assert result.error == "no_data" and "list_documents" in result.text


# --- plan_rules -------------------------------------------------------------------------------------------------------

def test_plan_rules_keeps_to_the_topic_asked_for(tools):
    assert "1 provisions: (topic height, of 2 in the plan)" in tools.plan_rules("kårsta", topic="height").text


def test_a_topic_none_of_the_plans_provisions_has_is_not_a_plan_without_provisions(tools):
    """The plan has provisions, so the answer must not say none were extracted."""
    result = tools.plan_rules("kårsta", topic="noise")
    assert result.error == "not_found" and "No provisions extracted" not in result.text


def test_a_topic_without_provisions_gets_the_topics_the_plan_has(tools):
    text = tools.plan_rules("kårsta", topic="noise").text
    assert "building_area" in text and "height" in text


def test_a_plan_without_provisions_says_none_were_extracted(tools):
    """The words the chat's process line looks for."""
    result = tools.plan_rules("lindholmen")
    assert result.error == "no_data" and "No provisions extracted" in result.text


def test_plan_rules_refuses_a_topic_it_does_not_have(tools):
    result = tools.plan_rules("kårsta", topic="parking")
    assert result.error == "bad_args" and "plot_size" in result.text


def test_plan_rules_reads_all_as_no_topic_filter(tools):
    assert "2 provisions" in tools.plan_rules("kårsta", topic="all").text


def test_a_provision_without_a_source_id_carries_no_citation_tag(tools):
    """A provision the registry ties to no chunk is not tagged [c:None], and says there is no source id."""
    text = tools.plan_rules("kårsta").text
    assert "c:None" not in text and "no source id" in text


def test_plan_rules_shows_the_web_page_of_a_plan(tools):
    assert "page:0115:ormsta" in tools.plan_rules("ormsta").text


def test_plan_rules_names_a_plan_id_the_registry_does_not_hold(tools):
    result = tools.plan_rules("atlantis")
    assert result.error == "unknown_id" and "plans" in result.text


# --- view_map_area, view_pdf_page -------------------------------------------------------------------------------------

def test_view_map_area_explains_the_codes_of_an_id_written_without_its_prefix(map_tools):
    assert "e1: Största byggnadsarea 120 m2" in map_tools.view_map_area("0115:aa", "5:125", page=2).text


def test_view_map_area_gives_a_source_id_for_an_id_written_without_its_prefix(map_tools):
    assert map_tools.view_map_area("0115:aa", "5:125", page=2).chunk_ids == [FIRST]


def test_view_map_area_says_how_many_pages_there_are_when_the_label_is_not_on_this_one(map_tools):
    result = map_tools.view_map_area(PLAN, "5:125")
    assert result.error == "not_found" and "2 pages" in result.text


def test_view_pdf_page_returns_the_documents_first_chunk_as_its_source(map_tools):
    assert map_tools.view_pdf_page(PLAN, page=2).chunk_ids == [FIRST]


def test_view_pdf_page_tags_its_text_with_the_source(map_tools):
    assert f"[c:{FIRST}]" in map_tools.view_pdf_page(PLAN, page=2).text


@pytest.mark.parametrize("view", [lambda tools: tools.view_map_area(PLAN, "5:125", page=9),
                                  lambda tools: tools.view_pdf_page(PLAN, page=9)])
def test_a_view_of_a_page_the_pdf_does_not_have_says_how_many_it_has(map_tools, view):
    result = view(map_tools)
    assert result.error == "bad_args" and "2 pages" in result.text


def test_view_map_area_finds_a_label_on_a_scan_among_the_words_the_ocr_read(scan_tools):
    """The property number is found though the OCR read its colon as a point, and the answer says it was read by OCR."""
    result = scan_tools.view_map_area(SCAN, "5:125", size="near")
    assert result.image_png and "read by OCR" in result.text


def test_view_map_area_on_a_scan_lists_only_the_codes_near_the_label(scan_tools):
    text = scan_tools.view_map_area(SCAN, "5:125", size="near").text
    assert "e1:" in text and "e2:" not in text


def test_view_map_area_does_not_find_a_label_the_ocr_did_not_read(scan_tools):
    assert scan_tools.view_map_area(SCAN, "7:1").error == "not_found"


def test_view_map_area_has_nothing_to_show_of_a_scan_the_ocr_has_not_read(scan_tools, tmp_path):
    (tmp_path / "0115" / "ocr" / "dd.json").unlink()
    assert scan_tools.view_map_area(SCAN, "5:125").error == "no_data"


# --- a call through run_tool, and a failed call -----------------------------------------------------------------------

def test_run_tool_runs_the_tool_it_is_given_the_name_of(tools):
    assert run_tool(tools, "law_section", {"law": "MB", "section": "7 kap. 15 §"}).chunk_ids == [MB]


def test_a_tool_that_does_not_exist_gets_the_list_of_tools(tools):
    text = run_tool(tools, "lookup", {}).text
    assert all(schema["name"] in text for schema in TOOL_SCHEMAS)


def test_an_argument_the_tool_does_not_take_gets_the_parameters_it_takes(tools):
    text = run_tool(tools, "read", {"id": FIRST}).text
    assert all(name in text for name in ("chunk_id", "doc_id", "start", "count"))


@pytest.mark.parametrize("name, arguments", [("lookup", {}), ("read", {"id": FIRST})])
def test_a_call_that_cannot_be_made_is_marked_as_bad_arguments(tools, name, arguments):
    """A tool that does not exist and arguments the tool does not take come back as a failed result."""
    assert run_tool(tools, name, arguments).error == "bad_args"


def test_a_bug_inside_a_tool_comes_back_as_a_failed_result(build):
    """A tool that raises does not end the run: the failure is a result marked as an exception."""
    def down(query, **kwargs):
        raise RuntimeError("search service down")
    assert run_tool(build(search=down), "search", {"query": "bygglov"}).error == "exception"


@pytest.mark.parametrize(("call", "advice"), [
    (lambda tools: tools.read(chunk_id="nope"), "doc_id"),
    (lambda tools: tools.read(doc_id="pdf:0115:gone", chunk_id="nope"), "list_documents"),
    (lambda tools: tools.list_documents("Atlantis"), "find_kommun"),
    (lambda tools: tools.plans("Atlantis"), "find_kommun"),
    (lambda tools: tools.read_plan(["pdf:0115:gone"]), "list_documents"),
    (lambda tools: tools.view_pdf_page("page:0115:aa"), "read"),
    (lambda tools: tools.view_pdf_page("pdf:0115:gone"), "read"),
])
def test_a_failed_call_says_what_to_try(map_tools, call, advice):
    """Every failure names a next step: where an id comes from, or which tool finds what was missing."""
    result = call(map_tools)
    assert result.error and re.search(rf"\b{advice}\b", result.text)


# --- document types as the model writes them, miscopied citations -------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    (None, None), ("detaljplan", ["detaljplan"]), (["Översiktsplan", "taxa"], ["oversiktsplan", "taxa"]),
    ("detaljplan, avlopp", ["detaljplan", "avlopp"]),
])
def test_parse_doc_types(value, expected):
    assert tools_module.parse_doc_types(value) == expected


def test_parse_doc_types_refuses_a_type_there_is_not():
    with pytest.raises(ValueError, match="plankarta"):
        tools_module.parse_doc_types("plankarta")


SHOWN, ALIKE = "4463112e3a73206d", "4463112e3a99aaaa"  # two chunk ids with the same first ten characters


@pytest.mark.parametrize("cited, seen, resolved", [
    ("4463112e2b2b1435", [SHOWN], SHOWN),        # the first characters of an id it was shown, the rest invented
    ("4463112e2b2b1435", [], None),              # nothing shown: not resolved
    ("4463112e3a2b1435", [SHOWN, ALIKE], None),  # two equally close: ambiguous
    ("44631100ffffffff", [SHOWN], None),         # under 8 characters in common
])
def test_resolve_cited_takes_a_miscopied_id_for_the_one_shown_chunk_closest_to_it(cited, seen, resolved):
    known = {SHOWN: {"chunk_id": SHOWN}, ALIKE: {"chunk_id": ALIKE}}
    assert tools_module.resolve_cited(known.get, cited, seen) == known.get(resolved)


# --- what the agent is told the corpus holds, document types of the corpus ----------------------------------------------

def test_the_agent_is_told_which_kommuner_a_small_corpus_holds(tools):
    """On a snapshot (the Neon demo) the agent must not claim all 290 kommuner, which the gazetteer still knows."""
    from agentic import agent

    scope = agent.kommun_scope(tools)
    assert scope.startswith("- The websites of 1 kommuner only: Vallentuna (0115)") and "no document" in scope


def test_the_agent_is_told_of_the_whole_country_on_the_national_corpus():
    from agentic import agent

    national = SimpleNamespace(corpus_kommuner=lambda: [f"{n:04d}" for n in range(289)])
    assert agent.kommun_scope(national) == agent.NATIONAL_SCOPE


def test_the_agent_is_told_of_the_whole_country_without_tools():
    from agentic import agent

    assert agent.kommun_scope(None) == agent.NATIONAL_SCOPE


@pytest.mark.parametrize("texts, expected", [
    (("https://www.kalix.se/plan/25_P92_2_PB.pdf",), "detaljplan"),  # planbeskrivning in a plan archive's code
    (("1468 - Byggnadsplan för Stora Skedvi Kyrkby",), "detaljplan"),  # pre-1987 plan, a detaljplan today
    (("Stadsplanering och trafik",), "other"),
])
def test_doc_type(texts, expected):
    from corpus.extract import doc_type

    assert doc_type(*texts) == expected


# --- read_plan: a pinned plan's documents, in memory and through the hosted corpus's SQL --------------------------------

MAP, DESCRIPTION = "pdf:0380:map", "pdf:0380:description"


def chunk(doc_id, index, section, text):
    return {"chunk_id": f"{doc_id[-4:]}{index:012d}", "doc_id": doc_id, "chunk_index": index, "section": section,
            "text": text, "header": "", "title": doc_id, "kind": "pdf", "doc_type": "detaljplan", "kommun": "Uppsala",
            "kommun_code": "0380", "url": f"https://www.uppsala.se/{doc_id[9:]}.pdf"}


CHUNKS = [chunk(DESCRIPTION, 1, "Planens syfte", "Andra stycket"), chunk(DESCRIPTION, 0, "Bakgrund", "Första stycket"),
          chunk(DESCRIPTION, 2, "Planens syfte", "Tredje stycket"), chunk(MAP, 0, None, "Bestämmelser: e1 300 m²")]
COLUMNS = tuple(CHUNKS[0])


@pytest.fixture
def plan_tools(build):
    return build(CHUNKS)


@pytest.fixture
def hosted_tools(build):
    """The tools over the store the hosted corpus reads through: SQL on a chunks table, nothing else."""
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute(f"CREATE TABLE chunks ({', '.join(COLUMNS)})")
    connection.executemany(f"INSERT INTO chunks VALUES ({','.join('?' * len(COLUMNS))})",
                           [tuple(row[column] for column in COLUMNS) for row in CHUNKS])
    return build(store=SimpleNamespace(query=lambda sql, params=(): connection.execute(sql, tuple(params)).fetchall(),
                                       _chunk=DiskStore._chunk))


READING_ORDER = ("e1 300 m²", "Första stycket", "Andra stycket", "Tredje stycket")


def test_read_plan_gives_the_documents_in_reading_order(plan_tools):
    """The documents come in the order asked for, each one's chunks in chunk order, however they are stored."""
    text = plan_tools.read_plan([MAP, DESCRIPTION]).text
    order = [text.index(words) for words in READING_ORDER]
    assert order == sorted(order)


def test_read_plan_keeps_the_reading_order_through_the_hosted_corpus(hosted_tools):
    """The hosted corpus's SQL gives the same order, with chunk_index compared as a number."""
    text = hosted_tools.read_plan([MAP, DESCRIPTION]).text
    order = [text.index(words) for words in READING_ORDER]
    assert order == sorted(order)


def test_read_plan_shows_the_chunks_it_returns_with_their_citations(plan_tools):
    """Every chunk id returned is in the text as [c:<id>]."""
    result = plan_tools.read_plan([DESCRIPTION])
    assert [f"[c:{chunk_id}]" in result.text for chunk_id in result.chunk_ids] == [True, True, True]


def test_read_plan_lists_the_headings_before_the_text(plan_tools):
    """Read whole, a document's headings come first, so a later call can ask for one section."""
    text = plan_tools.read_plan([DESCRIPTION]).text
    assert text.index("Planens syfte") < text.index("Första stycket")


def test_read_plan_reads_one_section_ignoring_case(plan_tools):
    """With a section only the chunks under matching headings come."""
    result = plan_tools.read_plan([DESCRIPTION], section="planens SYFTE")
    assert result.chunk_ids == ["tion000000000001", "tion000000000002"]


def test_read_plan_says_which_headings_there_are_when_a_section_is_not_found(plan_tools):
    """The text of a section no heading contains lists the headings."""
    assert "Planens syfte" in plan_tools.read_plan([DESCRIPTION], section="Parkering").text


def test_a_section_no_heading_contains_is_not_found(plan_tools):
    assert plan_tools.read_plan([DESCRIPTION], section="Parkering").error == "not_found"


def test_read_plan_reads_a_long_document_in_pieces_every_chunk_once(plan_tools, monkeypatch):
    """Past the limit the text ends with the call that continues; following it reads every chunk exactly once."""
    monkeypatch.setattr(tools_module, "PLAN_READ_LIMIT", 40)
    seen, start = [], 0
    for _ in range(len(CHUNKS) + 1):
        result = plan_tools.read_plan([MAP, DESCRIPTION], start=start)
        seen += result.chunk_ids
        if "start=" not in result.text:
            break
        start = int(result.text.rsplit("start=", 1)[1].split(")")[0])
    assert sorted(seen) == sorted(row["chunk_id"] for row in CHUNKS)


def test_the_call_that_continues_keeps_to_the_section(plan_tools, monkeypatch):
    """Reading a section on stays within the section."""
    monkeypatch.setattr(tools_module, "PLAN_READ_LIMIT", 5)
    text = plan_tools.read_plan([DESCRIPTION], section="Planens syfte").text
    assert f"read_plan(doc_ids=['{DESCRIPTION}'], section='Planens syfte', start=1)" in text


def test_read_plan_shows_a_chunk_longer_than_the_limit(plan_tools, monkeypatch):
    """A chunk over the limit is still shown: a call always moves on."""
    monkeypatch.setattr(tools_module, "PLAN_READ_LIMIT", 5)
    assert len(plan_tools.read_plan([DESCRIPTION]).chunk_ids) == 1


@pytest.mark.parametrize(("doc_ids", "chunks"), [(DESCRIPTION, 3), (f"{MAP}, {DESCRIPTION}", 4), ([f"doc {MAP}"], 1)])
def test_read_plan_takes_ids_as_the_model_writes_them(plan_tools, doc_ids, chunks):
    """One id, a comma-separated string and ids copied with their "doc " all work."""
    assert len(plan_tools.read_plan(doc_ids).chunk_ids) == chunks


def test_read_plan_names_an_id_it_does_not_hold(plan_tools):
    assert "pdf:0380:gone" in plan_tools.read_plan(["pdf:0380:gone", MAP]).text


def test_read_plan_reads_the_rest_past_an_id_it_does_not_hold(plan_tools):
    assert len(plan_tools.read_plan(["pdf:0380:gone", MAP]).chunk_ids) == 1


@pytest.mark.parametrize(("arguments", "error"), [({"doc_ids": []}, "bad_args"), ({"doc_ids": None}, "bad_args"),
                                                  ({"doc_ids": ["pdf:0380:gone"]}, "unknown_id"),
                                                  ({"doc_ids": [MAP], "start": 9}, "bad_args")])
def test_read_plan_fails_in_words(plan_tools, arguments, error):
    """No ids, only unknown ids and a start past the end come back as errors the agent can read."""
    assert plan_tools.read_plan(**arguments).error == error


def test_read_plan_needs_nothing_but_the_corpus(hosted_tools, monkeypatch, tmp_path):
    """No registry, snapshot or crawled file is touched: the hosted corpus is enough (ADR-0010)."""
    def on_disk(*args, **kwargs):
        raise AssertionError("read_plan went to a local file")
    monkeypatch.setattr(tools_module, "PLANS_PATH", tmp_path / "missing.jsonl")
    monkeypatch.setattr(tools_module, "pdf_path", on_disk)
    monkeypatch.setattr(tools_module, "ocr_path", on_disk)
    assert len(hosted_tools.read_plan([MAP, DESCRIPTION]).chunk_ids) == 4


# --- AID-126: law_section points to the sections a rule refers to and those that refer to it -------------------------

PBL_TITLE = "Plan- och bygglag (2010:900)"
CHAPTER_9 = [
    _law("9900000000000004", PBL_TITLE, "9 kap. 4 §", "Det krävs inte bygglov för en komplementbyggnad enligt 2 §."),
    _law("9900000000000002", PBL_TITLE, "9 kap. 2 §", "Det krävs bygglov för nybyggnad."),
    _law("9900000000000034", PBL_TITLE, "9 kap. 34 §", "Trots 4–6 §§ krävs bygglov om åtgärden vidtas närmare gränsen."),
    _law("9900000000000040", PBL_TITLE, "9 kap. 40 §", "Bestämmelserna i 4 a § gäller även fritidshus."),
    _law("9900000000000041", PBL_TITLE, "9 kap. 41 §", "Se 4 § miljöbalken och 7 kap. 28 a § miljöbalken."),
    _law("1000000000000003", PBL_TITLE, "10 kap. 3 §", "Startbesked krävs inte för åtgärder enligt 9 kap. 4 §."),
    _law("9900000000000036", PBL_TITLE, "9 kap. 36 §",
         "Det krävs bygglov för åtgärder som inte omfattas av krav på lov enligt andra bestämmelser i detta kapitel."),
    _law("1100000000000001", PBL_TITLE, "11 kap. 1 §", "Byggnadsnämnden utövar tillsyn."),
    _law("9900000000000099", "Miljöbalk (1998:808)", "9 kap. 99 §", "Undantag från 9 kap. 4 §."),
]


@pytest.fixture
def law_tools(build):
    return build(CHAPTER_9)


@pytest.fixture
def hosted_law_tools(build):
    """law_tools over the hosted corpus's SQL."""
    columns = tuple(CHAPTER_9[0])
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute(f"CREATE TABLE chunks ({', '.join(columns)})")
    connection.executemany(f"INSERT INTO chunks VALUES ({','.join('?' * len(columns))})",
                           [tuple(row[column] for column in columns) for row in CHAPTER_9])
    return build(store=SimpleNamespace(query=lambda sql, params=(): connection.execute(sql, tuple(params)).fetchall(),
                                       _chunk=DiskStore._chunk))


def referred_by(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("Referred to by"))


def test_law_section_lists_the_sections_its_text_refers_to(law_tools):
    """A section's own references are named, to read before concluding."""
    text = law_tools.law_section("PBL", "9 kap. 4 §").text
    assert "Refers to: 9 kap. 2 §" in text


def test_law_section_lists_a_section_that_refers_to_it_through_a_range(law_tools):
    """A later section that overrides it through a range ("Trots 4–6 §§") is named as referring to it."""
    assert "9 kap. 34 §" in referred_by(law_tools.law_section("PBL", "9 kap. 4 §").text)


def test_law_section_lists_a_section_of_another_chapter_that_refers_to_it(law_tools):
    """A reference written with its chapter ("enligt 9 kap. 4 §") from another chapter counts."""
    assert "10 kap. 3 §" in referred_by(law_tools.law_section("PBL", "9 kap. 4 §").text)


def test_law_section_leaves_out_references_to_another_law_and_to_lettered_sections(law_tools):
    """"4 § miljöbalken", "4 a §" and a section of another law are not references to PBL 9 kap. 4 §."""
    line = referred_by(law_tools.law_section("PBL", "9 kap. 4 §").text)
    assert "41 §" not in line and "40 §" not in line and "99 §" not in line


def test_law_section_without_references_adds_no_lines(law_tools):
    """A section that refers to no section of its law, and that none refers to, comes back as its text alone."""
    text = law_tools.law_section("PBL", "11 kap. 1 §").text
    assert "Refers to" not in text and "Referred to by" not in text


def test_law_section_finds_the_sections_that_refer_to_it_through_the_hosted_corpus(hosted_law_tools):
    """The hosted corpus's SQL gives the same sections."""
    line = referred_by(hosted_law_tools.law_section("PBL", "9 kap. 4 §").text)
    assert "9 kap. 34 §" in line and "10 kap. 3 §" in line


def test_a_section_that_refers_to_its_whole_chapter_refers_to_each_section_of_it(law_tools):
    """"Enligt andra bestämmelser i detta kapitel" reaches every section of the chapter, so it is listed for them."""
    assert "9 kap. 36 §" in referred_by(law_tools.law_section("PBL", "9 kap. 4 §").text)


def test_a_reference_to_the_whole_chapter_is_not_listed_as_every_section(law_tools):
    """The section that refers to its whole chapter does not list each section of it as its own references."""
    assert "Refers to" not in law_tools.law_section("PBL", "9 kap. 36 §").text


# Statute wordings the reference parser met in the corpus (review of AID-126, 2026-12-13)
@pytest.mark.parametrize("text, chapter, expected", [
    # another law, after a stycke or punkt, a hyphenated name, "samma lag" or a list: none of its sections are ours
    ("enligt 8 kap. 4 § första stycket 7 och 8 plan- och bygglagen", "10", []),
    ("enligt 14 kap. 5-7 och 10-13 §§ plan- och bygglagen", "31", []),
    ("enligt 6 kap. 20 § första stycket 2 miljöbalken", "4", []),
    ("enligt 8 kap. 24 § samma lag", "10", []),
    ("enligt 18 § och 18 b § första stycket 1 skogsvårdslagen", "31", []),
    # a double-dash range
    ("tillämpas 4 kap. 1--24 §§, 28 § första stycket och 31--40 §§.", "13",
     [("4", (1, ""), (24, "")), ("4", (28, ""), (28, "")), ("4", (31, ""), (40, ""))]),
    # the chapter carries over a list
    ("enligt 2 kap. 8 § eller 9 §", "5", [("2", (8, ""), (8, "")), ("2", (9, ""), (9, ""))]),
    ("enligt 16 kap. 9-13 §§, 14 §", "5", [("16", (9, ""), (13, "")), ("16", (14, ""), (14, ""))]),
    # a point number after § or stycket is not a section
    ("enligt 17 kap. 3 § 3 och 16 §", "5", [("17", (3, ""), (3, "")), ("17", (16, ""), (16, ""))]),
    ("enligt 23 § första stycket 1 b eller 31 §", "5", [("5", (23, ""), (23, "")), ("5", (31, ""), (31, ""))]),
    # still found: an own reference before another law's
    ("Trots 4–6 §§ krävs bygglov enligt 3 § miljöbalken", "9", [("9", (4, ""), (6, ""))]),
])
def test_the_references_of_a_statute_text(text, chapter, expected):
    from agentic.tools import _references

    assert _references(text, chapter) == expected


def test_specific_referrers_are_listed_before_whole_chapter_ones(build):
    """A section naming this one is shown before the sections that only refer to their whole chapter, which a long
    list would otherwise cut off."""
    rows = [_law("9900000000000004", PBL_TITLE, "9 kap. 4 §", "Det krävs inte bygglov.")]
    rows += [_law(f"99000000000001{n:02d}", PBL_TITLE, f"9 kap. {n} §", "Enligt andra bestämmelser i detta kapitel.")
             for n in range(5, 20)]
    rows += [_law("9900000000000099", PBL_TITLE, "12 kap. 1 §", "Undantag gäller enligt 9 kap. 4 §.")]
    line = referred_by(build(rows).law_section("PBL", "9 kap. 4 §").text)
    assert line.startswith("Referred to by: 12 kap. 1 §")


def test_the_referrers_line_gives_no_order_to_read_them_all(law_tools):
    """The method says which ones to read; the tool's line only names them."""
    assert "before concluding" not in referred_by(law_tools.law_section("PBL", "9 kap. 4 §").text)


# --- AID-127: a document's version (plan stage, fetch date) in the tool results ----------------------------------------

DRAFT = _document("dd", "detaljplan", "Planbeskrivning Kårsta", ["Högsta nockhöjd 6 meter, samrådshandling"])
DRAFT[0].update(plan_stage="consultation", fetched_at="2026-10-23T08:12:00Z")
UNLABELLED = _document("ee", "taxa", "Taxa bygglov", ["Avgift nockhöjd 900 kronor"])


@pytest.fixture
def version_tools(build):
    return build(DRAFT + UNLABELLED)


def test_a_result_line_shows_the_plan_stage_of_its_document(version_tools):
    """A passage of a plan document says where the plan is in its process."""
    assert "stage consultation" in version_tools.grep("nockhöjd 6", kommun="Vallentuna").text


def test_a_result_line_shows_the_day_its_document_was_fetched(version_tools):
    """A passage says when its document was downloaded, to the day."""
    assert "fetched 2026-10-23" in version_tools.grep("nockhöjd 6", kommun="Vallentuna").text


def test_a_document_without_these_labels_shows_neither(version_tools):
    """A chunk without stage or fetch date gets no empty label."""
    text = version_tools.grep("900 kronor", kommun="Vallentuna").text
    assert "stage" not in text and "fetched" not in text and "None" not in text


def test_read_names_the_version_of_the_document_it_reads(version_tools):
    """read's header carries the document's stage and fetch date."""
    header = version_tools.read(doc_id="pdf:0115:dd").text.splitlines()[0]
    assert "stage consultation" in header and "fetched 2026-10-23" in header


# --- AID-128: view_map_area on old plans --------------------------------------------------------------------------------

@pytest.fixture
def stray_text_scan_tools(scan_tools, tmp_path):
    """The scan of scan_tools with a short stray text layer, as old stadsplaner have (a stamp, a title)."""
    import pymupdf

    path = tmp_path / "0115" / "pdf" / "dd.pdf"
    pdf = pymupdf.open(path)
    pdf[0].insert_text((60, 380), "STADSPLAN 1958 Skala 1:1000")
    pdf.saveIncr()
    return scan_tools


def test_view_map_area_reads_the_ocr_of_a_scan_with_a_short_text_layer(stray_text_scan_tools):
    """A few stray words in a text layer do not hide the OCR: the label is found among the words it read."""
    result = stray_text_scan_tools.view_map_area(SCAN, "5:125", size="near")
    assert result.error == "" and "read by OCR" in result.text


def test_a_label_not_on_a_one_page_map_comes_with_the_whole_page(scan_tools):
    """When the map does not print the label, the whole page is attached, so no second call is needed to see it."""
    result = scan_tools.view_map_area(SCAN, "7:1")
    assert result.error == "not_found" and result.image_png and "whole page" in result.text


def test_a_scan_the_ocr_has_not_read_comes_with_the_whole_page(scan_tools, tmp_path):
    """A scan without OCR words still shows its page, as view_pdf_page would."""
    (tmp_path / "0115" / "ocr" / "dd.json").unlink()
    result = scan_tools.view_map_area(SCAN, "5:125")
    assert result.error == "no_data" and result.image_png


def test_a_label_not_on_one_page_of_several_attaches_no_page(map_tools):
    """In a document of several pages the searched page may be the wrong one: nothing is attached, the text says so."""
    result = map_tools.view_map_area(PLAN, "5:125")
    assert result.error == "not_found" and result.image_png is None


# --- AID-129: look_up_place, a place the question names --------------------------------------------------------------

def _match(label, kommun, lat=59.85, lon=17.64):
    return {"label": label, "lat": lat, "lon": lon, "kind": "address", "kommun": kommun, "in_pilot": True}


@pytest.fixture
def place_tools(tools, profile_of):
    """The tools with a place search answering from `tools.matches` and the fake Kungsängen 7:8 as every profile."""
    tools.matches = [_match("Kungsgatan 47A, Uppsala", "Uppsala kommun"),
                     _match("Kungsgatan 47B, Uppsala", "Uppsala kommun")]
    tools.find_places = lambda query: tools.matches
    tools.place_profile = profile_of
    return tools


def test_look_up_place_gives_the_named_places_data(place_tools):
    """One place found: its property, plans and permits, as a pin would give them, introduced by the query."""
    result = place_tools.look_up_place("Kungsgatan 47")
    assert result.error == "" and "Kungsängen 7:8" in result.text and "Kungsgatan 47" in result.text


def test_look_up_place_returns_the_place_data_as_a_source(place_tools):
    """The place data counts as a source for the claim check, as a pin's does."""
    result = place_tools.look_up_place("Kungsgatan 47")
    assert result.place == result.text


def test_look_up_place_lists_places_in_several_kommuner_to_ask_about(place_tools):
    """Matches in more than one kommun: no profile, the places listed and the agent told to ask which one."""
    place_tools.matches = [_match("Storgatan 1, Uppsala", "Uppsala kommun"), _match("Storgatan 1, Knivsta", "Knivsta kommun")]
    result = place_tools.look_up_place("Storgatan 1")
    assert "Storgatan 1, Knivsta" in result.text and "which one" in result.text.lower() and result.place is None


def test_look_up_place_without_a_match_says_how_to_go_on(place_tools):
    place_tools.matches = []
    result = place_tools.look_up_place("Ingenstansvägen 9")
    assert result.error == "not_found" and "pin" in result.text


def test_look_up_place_when_the_search_is_down_says_so(place_tools):
    def down(query):
        raise RuntimeError("Nominatim is down")
    place_tools.find_places = down
    result = place_tools.look_up_place("Kungsgatan 47")
    assert result.error == "no_data" and "pin" in result.text


@pytest.mark.parametrize("kind", ["city", "municipality", "village", "suburb", "road", "residential"])
def test_look_up_place_gives_no_site_data_for_an_area(place_tools, kind):
    """A town, kommun, district or street is an area: one point's plans would not be its rules (review of AID-129)."""
    place_tools.matches = [{**_match("Uppsala", "Uppsala kommun"), "kind": kind}]
    result = place_tools.look_up_place("Uppsala")
    assert result.place is None and "area" in result.text and "Kungsängen 7:8" not in result.text


def test_look_up_place_finds_a_property_designation(place_tools):
    """A property found in a kommun's property register is one site: its data, as for an address."""
    place_tools.matches = [{**_match("Uppsala Kvarngärdet 10:2", "Uppsala kommun"), "kind": "property"}]
    result = place_tools.look_up_place("Kvarngärdet 10:2")
    assert result.error == "" and result.place == result.text


def test_look_up_place_never_takes_a_property_for_its_area(place_tools):
    """A designation no register knows matched only its district (live run, 2026-12-13): the property is not found,
    and its data is not the area's."""
    place_tools.matches = [{**_match("Kvarngärdet, Uppsala", "Uppsala kommun"), "kind": "suburb"}]
    result = place_tools.look_up_place("Uppsala Kvarngärdet 10:2")
    assert result.error == "not_found" and result.place is None
    assert "Kvarngärdet 10:2" in result.text and "plans" in result.text and "not known" in result.text


def test_look_up_place_names_the_kommun_of_each_option(place_tools):
    """Places of one name in several kommuner are told apart by their kommun, each kept once."""
    place_tools.matches = [{**_match("Svartbäcken", "Boden kommun"), "kind": "village"},
                           {**_match("Svartbäcken", "Haninge kommun"), "kind": "village"},
                           {**_match("Svartbäcken", "Haninge kommun"), "kind": "village"}]
    text = place_tools.look_up_place("Svartbäcken").text
    assert "Svartbäcken (Boden kommun)" in text and text.count("Haninge kommun") == 1


def test_look_up_place_leaves_asking_to_the_rules(place_tools):
    """A failed lookup states what happened; whether to ask is the prompt's rule, since a run may have no ask_user."""
    place_tools.matches = []
    assert "ask_user" not in place_tools.look_up_place("Ingenstansvägen 9").text
