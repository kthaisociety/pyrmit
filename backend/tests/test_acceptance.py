"""Acceptance tests of #153: the agent's tools do what their descriptions say. What each tool tells the agent when a
call fails or matches nothing, where a result stops and how to get the rest, the source ids it gives, and that a
description names the arguments and limits its tool has. Fake corpora and a fake retriever only; no real services
(PCR-0011). This file lives only on the ticket's branch."""

import inspect
import json
import re
from types import SimpleNamespace

import pytest

from agentic import tools as tools_module
from agentic.tools import (
    TOOL_SCHEMAS,
    CorpusTools,
    _DiskCorpus,
    _MemoryCorpus,
    run_tool,
)

KOMMUNER = [{"code": "0115", "name": "Vallentuna kommun", "short_name": "Vallentuna", "localities": ["Kårsta"]}]
PLAN, FIRST = "pdf:0115:aa", "aa00000000000000"  # the plan document of the fake kommun and its first chunk


@pytest.fixture(autouse=True)
def fake_municipalities(tmp_path, monkeypatch):
    """One kommun for the gazetteer, so no test reads data/corpus/municipalities.json (as tests/unit/conftest.py)."""
    from localrag import gazetteer

    path = tmp_path / "municipalities.json"
    path.write_text(json.dumps(KOMMUNER, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(gazetteer, "MUNICIPALITIES_PATH", path)
    gazetteer._patterns.cache_clear()
    gazetteer._names_by_code.cache_clear()
    yield
    gazetteer._patterns.cache_clear()
    gazetteer._names_by_code.cache_clear()


def _document(doc, doc_type, title, texts):
    return [{"chunk_id": f"{doc}{i:02d}".ljust(16, "0"), "doc_id": f"pdf:0115:{doc}", "kind": "pdf",
             "doc_type": doc_type, "title": title, "kommun": "Vallentuna", "kommun_code": "0115", "url": None,
             "header": "", "text": text, "chunk_index": i} for i, text in enumerate(texts)]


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


def _tools(chunks, plans=()):
    """The tools over chunks held in memory, a plan registry of one kommun and a retriever that finds nothing."""
    instance = CorpusTools.__new__(CorpusTools)
    instance.corpus = _MemoryCorpus(chunks)
    instance._plan_registry = {"0115": list(plans)}
    instance.municipalities = KOMMUNER
    instance.retriever = SimpleNamespace(bm25={}, places=SimpleNamespace(detect=lambda place: []),
                                         search=lambda *args, **kwargs: {"law": [], "local": [], "kommuner": []})
    return instance


@pytest.fixture
def tools():
    """Three documents of Vallentuna and two statutes; three plans: one with two provisions (one tied to no chunk),
    one with six documents, one that is only a web page."""
    chunks = (_document("aa", "detaljplan", "Planbeskrivning Kårsta", ["Högsta nockhöjd 7 meter", "nockhöjd 5 meter", "x"])
              + _document("bb", "oversiktsplan", "Översiktsplan 2040", ["Ny bebyggelse, nockhöjd anpassas"])
              + _document("cc", "taxa", "Taxa bygglov", ["avgift 5000 kronor"])
              + [_law("ffff000000000001", "Plan- och bygglag (2010:900)", "1 kap. 4 §", "nockhöjd i lagen"),
                 _law("ffff000000000002", "Miljöbalk (1998:808)", "7 kap. 15 §", "Strandskydd")])
    return _tools(chunks, [
        _plan("Kårsta", [PLAN], [_rule("e1", "Största byggnadsarea 120 m2", ["building_area"]),
                                 _rule("h1", "Högsta nockhöjd 7 meter", ["height"], chunk_id=None)]),
        _plan("Lindholmen", [f"pdf:0115:l{n}" for n in range(6)]),
        _plan("Ormsta", page={"doc_id": "page:0115:ormsta", "url": "https://www.vallentuna.se/ormsta"})])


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


def _schema(name):
    return next(schema for schema in TOOL_SCHEMAS if schema["name"] == name)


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


def test_read_shows_as_many_chunks_as_its_description_says_at_most():
    """The most chunks one read returns is the number the agent was told."""
    long = _tools(_document("aa", "detaljplan", "Planbeskrivning", [f"stycke {n}" for n in range(20)]))
    shown = len(long.read(doc_id=PLAN, count=99).chunk_ids)
    assert re.search(rf"\b{shown}\b", json.dumps(_schema("read")))


def test_plans_lists_as_many_plans_as_its_description_says_at_most():
    """The most plans one call lists is the number the agent was told."""
    many = _tools([], [_plan(f"Plan {n:02d}") for n in range(60)])
    shown = sum(line.startswith("plan ") for line in many.plans("0115", limit=999).text.splitlines())
    assert re.search(rf"\b{shown}\b", json.dumps(_schema("plans")))


# --- search -----------------------------------------------------------------------------------------------------------

def test_search_refuses_a_kommun_it_does_not_know(tools):
    """An unknown kommun is an error naming find_kommun, not a search over every kommun."""
    result = tools.search("bygglov", kommun="Atlantis")
    assert result.error == "not_found" and "find_kommun" in result.text


def test_search_refuses_a_scope_it_does_not_have(tools):
    """A scope outside law, kommun and all is refused, never read as 'all'."""
    assert tools.search("bygglov", scope="laws").error == "bad_args"


def test_a_search_that_finds_nothing_says_what_to_try(tools):
    """No hit is an answer, not a failed call, and it names another way to look."""
    result = tools.search("bygglov", kommun="0115", doc_types=["taxa"])
    assert not result.error and "No results." in result.text and "grep" in result.text


# --- grep -------------------------------------------------------------------------------------------------------------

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
    assert not result.error and result.chunk_ids == ["ffff000000000001"]


def test_grep_says_how_many_matches_it_does_not_show_and_how_to_reach_them(tools):
    text = tools.grep("nockhöjd", kommun="0115", max_results=1).text
    assert "3 more not shown" in text and "max_results" in text


def test_grep_says_when_its_count_stopped_at_the_scan_limit(tools, monkeypatch):
    """The disk and hosted corpora stop counting at the scan limit: the count is then a lower bound."""
    monkeypatch.setattr(tools.corpus, "grep", lambda *args: (_DiskCorpus.GREP_SCAN_LIMIT, []))
    assert tools.grep("e", kommun="0115").text.startswith(f"{_DiskCorpus.GREP_SCAN_LIMIT} matching chunks or more")


def test_a_grep_that_finds_nothing_says_what_to_try(tools):
    """No match is an answer, not a failed call, and it names another way to look."""
    result = tools.grep("prickmark", kommun="0115")
    assert not result.error and result.text.startswith("0 matching chunks") and "search" in result.text


# --- list_documents ---------------------------------------------------------------------------------------------------

def test_list_documents_says_what_the_kommun_holds_when_the_filter_matches_nothing(tools):
    """A filter no document passes gets the counts per type of the documents there are, not an empty list."""
    result = tools.list_documents("0115", doc_types=["avlopp"])
    assert not result.error and result.text.startswith("0 documents") and re.search(r"taxa\W{1,4}1\b", result.text)


def test_list_documents_refuses_a_page_past_the_end(tools):
    result = tools.list_documents("0115", offset=3)
    assert result.error == "bad_args" and "3 documents" in result.text


# --- read -------------------------------------------------------------------------------------------------------------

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
    assert seen == tools.corpus.doc_chunk_ids(PLAN)


# --- law_section ------------------------------------------------------------------------------------------------------

def test_law_section_takes_a_law_named_without_diacritics(tools):
    assert tools.law_section("Miljobalken", "7:15").chunk_ids == ["ffff000000000002"]


# --- plans ------------------------------------------------------------------------------------------------------------

def test_plans_says_which_page_it_shows_and_where_the_next_starts(tools):
    assert tools.plans("0115", limit=2).text.startswith("3 of 3 plans (showing 1-2; next page: offset=2")


def test_following_the_offsets_lists_every_plan_once(tools):
    pages = tools.plans("0115", limit=2).text + tools.plans("0115", limit=2, offset=2).text
    assert [pages.count(f"| {name} |") for name in ("Kårsta", "Lindholmen", "Ormsta")] == [1, 1, 1]


def test_plans_refuses_a_page_past_the_end(tools):
    assert tools.plans("0115", offset=3).error == "bad_args"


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


# --- plan_rules -------------------------------------------------------------------------------------------------------

def test_a_topic_none_of_the_plans_provisions_has_is_not_a_plan_without_provisions(tools):
    """The reproduction of #153: the plan has provisions, so the answer must not say none were extracted."""
    result = tools.plan_rules("kårsta", topic="noise")
    assert result.error == "not_found" and "No provisions extracted" not in result.text


def test_a_topic_without_provisions_gets_the_topics_the_plan_has(tools):
    text = tools.plan_rules("kårsta", topic="noise").text
    assert "building_area" in text and "height" in text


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


# --- a failed call ----------------------------------------------------------------------------------------------------

def test_a_tool_that_does_not_exist_gets_the_list_of_tools(tools):
    text = run_tool(tools, "lookup", {}).text
    assert all(schema["name"] in text for schema in TOOL_SCHEMAS)


def test_an_argument_the_tool_does_not_take_gets_the_parameters_it_takes(tools):
    text = run_tool(tools, "read", {"id": FIRST}).text
    assert all(name in text for name in ("chunk_id", "doc_id", "start", "count"))


def _breaks(tools):
    """The tools with a corpus that raises on every lookup: a bug inside a tool."""
    def broken(*args, **kwargs):
        raise RuntimeError("corpus down")
    tools.corpus = SimpleNamespace(doc=broken, chunk=broken)
    return tools


@pytest.mark.parametrize(("name", "arguments", "kind"), [("lookup", {}, "bad_args"), ("read", {"id": FIRST}, "bad_args"),
                                                         ("read", {"doc_id": PLAN}, "exception")])
def test_a_call_that_cannot_run_comes_back_marked_as_failed(tools, name, arguments, kind):
    """A tool that does not exist, arguments the tool does not take and a bug inside the tool all come back as a
    failed result: none raises, so none ends the run."""
    assert run_tool(_breaks(tools) if kind == "exception" else tools, name, arguments).error == kind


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
