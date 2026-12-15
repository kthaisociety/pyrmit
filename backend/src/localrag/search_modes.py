"""
Search mode test (issue #124): draws chunks from the connected corpus, writes questions from them and compares
semantic, keyword and hybrid search on those questions. Run from the Pipeline view (routers/pipeline.py).
"""

import logging
import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agentic.tools import LAW_ALIASES, LOCAL_KINDS
from llm import get_response_output_text, public_error
from localrag.analyzer import analyze, is_keyword_term
from localrag.index import chunk_source, chunk_text
from observability import create_chat_completion
from schemas import (
    SearchMode,
    SearchQuestionKind,
    SearchTestHit,
    SearchTestMiss,
    SearchTestResult,
    SearchTestRow,
    SearchTestScore,
    SearchTestToken,
)

if TYPE_CHECKING:
    from openai import OpenAI

    from localrag.retriever import LocalRetriever
    from localrag.store import DiskRetriever

logger = logging.getLogger(__name__)

_TOP_K = 10  # a question counts as found in a mode when its chunk is among these
_KEPT_RESULTS = 3  # results of each mode a miss shows
_SEARCH_MODES: dict[SearchMode, str] = {"semantic": "dense", "keyword": "bm25", "hybrid": "hybrid"}
_KEYWORD_FIRST: tuple[SearchMode, ...] = ("keyword", "semantic", "hybrid")  # the order one question is searched in
# How a reference is written, as the result table names it
_STATUTE_FULL, _STATUTE_WORDS, _STATUTE_COLON, _STATUTE_LAW_FIRST = "N kap. N § LAW", "N kap N", "N:N", "LAW N:N"
_PROPERTY_SPELLING = "Municipality N:N"
_PLAN_FULL, _PLAN_BARE = "full", "without prefix"
# The result table's order: the kinds, and the spellings of each reference kind
_SPELLINGS: dict[SearchQuestionKind, tuple[str, ...]] = {
    "natural": (),
    "statute": (_STATUTE_FULL, _STATUTE_WORDS, _STATUTE_COLON, _STATUTE_LAW_FIRST),
    "property": (_PROPERTY_SPELLING,),
    "plan": (_PLAN_FULL, _PLAN_BARE),
}

_MUNICIPAL = ("page", "pdf")
# A statute question reads the statute results only: a municipality no corpus has keeps the other pool empty, instead
# of a search through every municipal chunk
_NO_KOMMUN = "0000"
_LIST_ROWS = 50_000  # a corpus this small lists its municipal rowids; a larger one looks random ones up
_PROBE_ROWS = 500
_PROBE_ROUNDS = 20

_QUESTION_INSTRUCTIONS = (
    "You write test questions for a search engine over Swedish law and municipal planning documents. Write one "
    "question in Swedish that the passage below answers, the way a user who has not seen the passage would ask it. "
    "Use other words than the passage's own. Never mention its statute section, chapter or law reference, a property "
    'label (such as "Kragsta 5:125") or a plan identifier (such as "P2015/12"). Reply with the question only.'
)

_SECTION_LABEL = re.compile(r"(\d+(?: ?[a-z])?) kap\. (\d+(?: ?[a-z])?) §")
# A word, then N:N on the same line or the next one. The second number never starts with 0 ("13:00" is a time)
_PROPERTY = re.compile(r"(?<![\w-])([^\W\d_]+(?:-[^\W\d_]+)*)(?:[^\S\n]+|[^\S\n]*\n[^\S\n]*)"
                       r"([1-9]\d*:[1-9]\d*)(?![\w:])")
# The law names the agent knows that are abbreviations ("pbl", "mb"...), each with the words of its law's title
_LAW_ABBREVIATIONS = {alias: words for alias, words in LAW_ALIASES.items() if len(alias) <= 3}
# Words that can be capitalised before N:N and are no property name, with the law abbreviations
_NOT_PROPERTY_NAMES = {
    "skala", "skalan", "kl", "klockan", "kap", "kapitel", "paragraf", "sfs", "dnr", "diarienummer", "enligt", "se",
    "bilaga", "figur", "tabell", "karta", "sida", "sidan", "etapp", "version", "utsnitt", "ritning",
    "bl", "bs", "bbr", "rf", "tf", "ml", "nvl", "vl",
} | set(_LAW_ABBREVIATIONS)
# "Miljöbalken 7:15" is a statute reference, "Plankarta 1:1000" a scale, "Måndag 13:30" a time, "Taklutning 1:3" a
# slope ("lutning" also ends "släntlutning", "vägens lutning" is a lowercase word anyway)
_NOT_PROPERTY_ENDINGS = ("lag", "lagen", "balk", "balken", "förordning", "förordningen", "stadga", "stadgan",
                         "skala", "skalan", "karta", "kartan", "dag", "dagar", "lutning", "lutningen",
                         "förhållande", "förhållandet")
_SFS_NUMBER = re.compile(r"(?:1[6-9]|20)\d\d:")  # "2010:900" is a statute number
_PLAN_ID = re.compile(r"(?<!\w)(?:DP|P)[^\S\n]?((?:1[6-9]|20)\d\d[/-]\d+)(?![\w/-])", re.IGNORECASE)


class CorpusUnavailable(RuntimeError):
    """The connected corpus cannot be read, or holds no chunk to test. The message says which, for the page."""

    @classmethod
    def unreadable(cls, error: Exception) -> "CorpusUnavailable":
        """The failure of a corpus that cannot be read because of `error`. The page gets a fixed message, never the
        driver's text (host, user, SQL): `error` goes to the log only."""
        logger.error("Search test: the corpus cannot be read", exc_info=error)
        return cls("The corpus cannot be read. The backend log has the reason.")


class QuestionNotWritten(RuntimeError):
    """The model gave no question for a chunk: the run skips that chunk and counts it. `reason` says why, for the
    page: the request's error with the API keys removed (llm.public_error), or that the model answered nothing."""

    def __init__(self, message: str, reason: str = ""):
        super().__init__(message)
        self.reason = reason


_GIVE_UP_AFTER = 5  # skipped chunks, with no question written yet, after which a run stops: the model is not answering


class NoQuestionsWritten(RuntimeError):
    """Every sampled chunk was skipped, so the run has nothing to report. The message is for the page: it names the
    reason of the last failure, such as an OpenRouter key without credits."""


@dataclass(frozen=True)
class Question:
    """One question searched for a sampled chunk."""
    text: str
    kind: SearchQuestionKind
    # Which way a reference is written, as the result table names it; None for a natural question. Statute:
    # "N kap. N § LAW", "N kap N", "N:N", "LAW N:N". Property: "Municipality N:N". Plan: "full", "without prefix"
    spelling: str | None = None


@dataclass(frozen=True)
class ModeResult:
    """What one mode found for one question."""
    rank: int | None  # 1-10, where the chunk looked for came; None: not in the top 10
    top: tuple[dict, ...]  # the mode's first 3 results, best first, as the corpus holds them (fewer if it found fewer)
    # Statute reference questions only: whether the section's heading chunk is among the top 10. None otherwise
    heading: bool | None = None


def sample_chunks(retriever: "DiskRetriever | LocalRetriever", count: int,
                  rng: random.Random | None = None) -> list[dict]:
    """Draw `count` different chunks at random from the corpus `retriever` searches.

    `retriever` is what localrag.service.get_retriever() returns: one with a `store` (the disk store or the corpus
    database), read through it, or one holding its chunks in memory (`chunks`). `rng` fixes the draw, for tests.

    Half the chunks are statute chunks (kind "law") and half municipal ones (kind "page" or "pdf", with a
    kommun_code), the odd one municipal. A kind that runs short is made up from the other, so fewer than `count` come
    back only when the corpus holds fewer in all. They come in random order, each a dict as the corpus holds it, with
    the columns of localrag.store.COLUMNS among its keys (chunk_id, kind, title, section, header, text...).

    Reads the corpus only, with no model call. Raises ValueError when `count` is below 1 (the API accepts 1-200 only).
    Raises CorpusUnavailable when the corpus cannot be read or holds no
    chunk of either kind.
    """
    if count < 1:
        raise ValueError(f"count must be at least 1, got {count}")
    rng = rng or random.Random()
    try:
        store = getattr(retriever, "store", None)
        if store is not None:
            drawn = _draw_from_store(store, count, rng)
        else:
            drawn = _draw_from_memory(retriever.chunks, count, rng)
    except Exception as error:
        raise CorpusUnavailable.unreadable(error) from error
    if not drawn:
        raise CorpusUnavailable("The corpus is empty: it holds no statute or municipal chunk to test")
    rng.shuffle(drawn)
    return drawn


def _draw_from_store(store, count: int, rng: random.Random) -> list[dict]:
    """sample_chunks' draw from a corpus kept in a store, which is asked for the drawn chunks only."""
    laws = [row[0] for row in store.query("SELECT rowid FROM chunks WHERE kind = 'law' ORDER BY rowid")]
    municipal = _municipal_rowids(store, count, rng)
    rowids = _half_each(_sample_up_to(rng, laws, count), municipal, count)
    held = store.chunks_by_rowid(rowids)
    return [held[rowid] for rowid in rowids]


def _draw_from_memory(chunks: list[dict], count: int, rng: random.Random) -> list[dict]:
    """sample_chunks' draw from chunks held in memory."""
    laws = [chunk for chunk in chunks if chunk["kind"] == "law"]
    municipal = [chunk for chunk in chunks if chunk["kind"] in _MUNICIPAL and chunk.get("kommun_code")]
    municipal = _sample_up_to(rng, municipal, count)
    return _half_each(_sample_up_to(rng, laws, count), municipal, count)


def _sample_up_to(rng: random.Random, items: list, count: int) -> list:
    """`count` of `items` drawn at random, all of them when there are fewer."""
    return rng.sample(items, min(count, len(items)))


def _half_each(laws: list, municipal: list, count: int) -> list:
    """Up to `count` of the two draws: half each, the odd one municipal, what one kind lacks made up by the other."""
    municipal_count = min(count - min(count // 2, len(laws)), len(municipal))
    return municipal[:municipal_count] + laws[:count - municipal_count]


def _municipal_rowids(store, count: int, rng: random.Random) -> list[int]:
    """Up to `count` different rowids of municipal chunks, drawn at random. The national corpus has about two million:
    random rowids are looked up until there are enough, and every municipal rowid is listed only when the corpus is
    small or the lookups find too few."""
    low = store.query("SELECT MIN(rowid) FROM chunks")[0][0]
    if low is None:
        return []
    high = store.query("SELECT MAX(rowid) FROM chunks")[0][0]
    if high - low >= _LIST_ROWS:
        drawn_once: dict[int, None] = {}
        for _ in range(_PROBE_ROUNDS):
            probe = rng.sample(range(low, high + 1), _PROBE_ROWS)
            rows = store.query(f"SELECT rowid, kind, kommun_code FROM chunks WHERE rowid IN "
                               f"({','.join('?' * len(probe))})", tuple(probe))
            municipal = {row[0] for row in rows if row[1] in _MUNICIPAL and row[2]}
            drawn_once.update(dict.fromkeys(rowid for rowid in probe if rowid in municipal))
            if len(drawn_once) >= count:
                return list(drawn_once)[:count]
    rows = store.query(f"SELECT rowid FROM chunks WHERE kind IN {LOCAL_KINDS} AND kommun_code != '' ORDER BY rowid")
    return _sample_up_to(rng, [row[0] for row in rows], count)


def write_natural_question(chunk: dict, client: "OpenAI", model: str) -> str:
    """Have the model write one question that `chunk` answers, the way a user who has not seen the text would ask it.

    The model is asked to write it in Swedish, the language the chat searches the corpus in, in other words than the
    chunk's, and without the chunk's statute section, property label or plan identifier (those make the reference
    questions). This rests on the instructions sent: the returned wording is not checked.

    `chunk` is one sample_chunks returned: its header and text are what the model reads. `client` comes from
    llm.get_openai_client(), so the request runs on the key in force when it was made (llm.openrouter_key); `model`
    is the resolved model name. One model request per call.

    Returns the question on one line, without surrounding whitespace, never empty. Raises QuestionNotWritten (with
    its `reason`) when the request fails or the model answers with nothing.
    """
    try:
        response = create_chat_completion(client, model=model, instructions=_QUESTION_INSTRUCTIONS,
                                          input=chunk_text(chunk), name="search-test.question")
        question = " ".join(get_response_output_text(response).split())
    except Exception as error:
        reason = public_error(error) or type(error).__name__
        logger.warning("Search test: no question for chunk %s: %s", chunk.get("chunk_id"), reason)
        raise QuestionNotWritten(f"The request for chunk {chunk.get('chunk_id')} failed", reason) from error
    if not question:
        raise QuestionNotWritten(f"The model answered with nothing for chunk {chunk.get('chunk_id')}",
                                 "The model answered with nothing.")
    return question


def reference_questions(chunk: dict, rng: random.Random | None = None) -> list[Question]:
    """The questions that are a bare reference to `chunk`, one per spelling, built without a model. Empty when the
    chunk carries no reference.

    A statute chunk (kind "law") gives its own `section`, here "9 kap. 6 §" of the Plan- och bygglag, as
    "9 kap. 6 § PBL", "9 kap 6", "9:6" and "PBL 9:6", in that order; a letter stays with its number ("9 kap 6 a",
    "9:6 a"). The short name is the abbreviation agentic.tools.LAW_ALIASES lists for the law, in capitals; a law
    without one gets only "9 kap 6" and "9:6". A section without a chapter ("13 §") gives nothing.

    A municipal chunk gives its property label and its plan identifier, read from its header and text, either or both:

    - A property label is N:N written after a capitalised property name ("Kragsta 5:125", "KRAGSTA 5:125"), so a map
      scale ("Skala 1:1000"), a time or a statute reference ("PBL 4:2") is none. The question is the chunk's `kommun`
      and the label, without the property name: "Vallentuna 5:125".
    - A plan identifier is "P" or "DP" (in either case), then a four-digit year, "/" or "-" and a number, with or
      without a space after the letters: "P2015/12", "DP 2015-3". A date such as "2015-03-12" is none. The two
      questions are the identifier as written ("P2015/12") and without its letters ("2015/12").

    A chunk holding several different property labels gives one of them, picked at random, and likewise for several
    plan identifiers; `rng` fixes the pick, for tests. Property questions come before plan questions.
    """
    rng = rng or random.Random()
    if chunk["kind"] == "law":
        return _statute_questions(chunk)
    texts = (chunk.get("header") or "", chunk.get("text") or "")
    return _property_questions(chunk.get("kommun"), texts, rng) + _plan_questions(texts, rng)


def _property_questions(kommun: str | None, texts: tuple[str, ...], rng: random.Random) -> list[Question]:
    """The question of one property label found in `texts`, picked at random: the municipality and the label. Empty
    without a label or a municipality."""
    labels = list(dict.fromkeys(match[2] for text in texts for match in _PROPERTY.finditer(text)
                                if _is_property(match[1], match[2])))
    if not labels or not kommun:
        return []
    return [Question(f"{kommun} {rng.choice(labels)}", "property", _PROPERTY_SPELLING)]


def _plan_questions(texts: tuple[str, ...], rng: random.Random) -> list[Question]:
    """The two questions of one plan identifier found in `texts`, picked at random: as written and without its letters.
    One identifier written with other spacing or case counts once, as first written. Empty without an identifier."""
    first_written: dict[str, re.Match] = {}
    for text in texts:
        for match in _PLAN_ID.finditer(text):
            first_written.setdefault("".join(match[0].split()).upper(), match)
    if not first_written:
        return []
    chosen = rng.choice(list(first_written.values()))
    return [Question(chosen[0], "plan", _PLAN_FULL), Question(chosen[1], "plan", _PLAN_BARE)]


def _statute_questions(chunk: dict) -> list[Question]:
    """The spellings of a statute chunk's own section; none for a section without a chapter."""
    match = _SECTION_LABEL.fullmatch(chunk.get("section") or "")
    if not match:
        return []
    chapter, section = match.groups()
    title = chunk["title"].lower()
    short = next((alias.upper() for alias, words in _LAW_ABBREVIATIONS.items() if words in title), None)
    written = {_STATUTE_WORDS: f"{chapter} kap {section}", _STATUTE_COLON: f"{chapter}:{section}"}
    if short:
        written[_STATUTE_FULL] = f"{chapter} kap. {section} § {short}"
        written[_STATUTE_LAW_FIRST] = f"{short} {chapter}:{section}"
    return [Question(written[spelling], "statute", spelling) for spelling in _SPELLINGS["statute"]
            if spelling in written]


def _is_property(name: str, label: str) -> bool:
    """Whether "<name> <label>" reads as a property: a capitalised name that is not a word found before a scale, a time
    or a statute reference, and a label that is not a statute number."""
    word = name.lower()
    return (len(name) > 1 and name[0].isupper() and word not in _NOT_PROPERTY_NAMES
            and not word.endswith(_NOT_PROPERTY_ENDINGS) and not _SFS_NUMBER.match(label))


def search_question(retriever: "DiskRetriever | LocalRetriever", question: Question,
                    chunk: dict) -> dict[SearchMode, ModeResult | None]:
    """Search one question in semantic, keyword and hybrid mode and say where `chunk`, the sampled chunk it was
    written from, came in each. Always returns all three modes.

    Each mode is one retriever.search for 10 results, set as the chat's search is: the question as the Swedish query,
    keyword search over Swedish stems, no reranker. A statute chunk is looked for among the statute results; a
    municipal one among the municipal results of its own kommun_code, as if the user had named the municipality.

    A mode's `rank` is the place of `chunk` among its results. For a statute reference question (question.kind
    "statute") any chunk of the same section of the same law counts, `rank` is the best placed of them, and `heading`
    says whether the one opening the section (its text starts with the section number, "6 §") is among the 10.

    When the question cannot be embedded, semantic and hybrid are None (they could not run) and keyword is still
    searched. A retriever with no keyword index (an in-memory one built for dense search) cannot run keyword or
    hybrid: both are None and semantic is still searched. Raises CorpusUnavailable when the corpus cannot be read.
    """
    law = chunk["kind"] == "law"
    pool, kommuner = ("law", [_NO_KOMMUN]) if law else ("local", [chunk["kommun_code"]])

    def search(mode: SearchMode) -> list[dict]:
        """The chunks `mode` finds in the pool, best first, keyword matching over Swedish stems (an in-memory retriever
        built without that index uses the one it has)."""
        found = retriever.search(question.text, query_sv=question.text, k=_TOP_K, mode=_SEARCH_MODES[mode],
                                 kommuner=kommuner, dense_lang="sv", rerank=False,
                                 bm25_mode="stem" if "stem" in retriever.bm25 else None)
        return [hit.chunk for hit in found[pool]]

    results: dict[SearchMode, ModeResult | None] = dict.fromkeys(_SEARCH_MODES)
    for mode in _KEYWORD_FIRST:
        if mode != "semantic" and not retriever.bm25:
            continue  # no keyword index loaded: keyword and hybrid could not run
        try:
            found = _search_unless_unembeddable(search, mode, retriever, question.text)
        except Exception as error:
            logger.error("Search test: the corpus cannot be searched", exc_info=error)
            raise CorpusUnavailable("The corpus cannot be searched. The backend log has the reason.") from error
        if found is None:
            break
        results[mode] = _mode_result(found, question, chunk)
    return results


def _search_unless_unembeddable(search: Callable[[SearchMode], list[dict]], mode: SearchMode,
                                retriever: "DiskRetriever | LocalRetriever", text: str) -> list[dict] | None:
    """What `search` finds in `mode`; None when the mode could not run because `text` cannot be embedded. Whatever
    else stops the search is raised."""
    try:
        return search(mode)
    except Exception:
        if mode == "keyword":
            raise
    if not _can_embed(retriever, text):
        return None
    return search(mode)


def _can_embed(retriever: "DiskRetriever | LocalRetriever", text: str) -> bool:
    try:
        retriever.embedder.embed_query(text)
    except Exception:
        logger.warning("Search test: the question cannot be embedded", exc_info=True)
        return False
    return True


def _mode_result(found: list[dict], question: Question, chunk: dict) -> ModeResult:
    """One mode's results, best first, scored against the sampled chunk (a statute reference: against its section)."""
    if question.kind == "statute":
        section = (chunk["title"], chunk["section"])
        wanted = [(other["title"], other["section"]) == section for other in found]
        heading = any(_opens_its_section(other) for other, is_wanted in zip(found, wanted, strict=True) if is_wanted)
    else:
        wanted = [other["chunk_id"] == chunk["chunk_id"] for other in found]
        heading = None
    rank = next((place for place, is_wanted in enumerate(wanted, start=1) if is_wanted), None)
    return ModeResult(rank, tuple(found[:_KEPT_RESULTS]), heading)


def _opens_its_section(chunk: dict) -> bool:
    """Whether a statute chunk is the one holding its section's heading: its text starts with the section number, such
    as "6 §"."""
    number = chunk["section"].split("kap. ")[-1]
    return " ".join(chunk["text"].split()).startswith(number)


def build_report(searched: list[tuple[Question, dict, dict[SearchMode, ModeResult | None]]],
                 skipped: int) -> SearchTestResult:
    """The result of a run, from one (question, sampled chunk, search_question's answer) per searched question and the
    number of chunks skipped.

    Rows come per kind, in the order natural, statute, property, plan, each reference kind followed by one row per
    spelling in the order reference_questions writes them; a kind or spelling without questions has no row. A mode's
    shares count only the questions it searched, and a row's score for a mode that searched none is None. `heading` is
    set on statute rows only.

    A miss is a question that some mode searched and did not find in its top 10; a mode that could not run is no miss
    and has no entry in the miss's ranks or results. Misses keep the order given. Its question tokens are
    localrag.analyzer.analyze's stems, each once, `searched` False for those keyword search discards (the stores keep
    only tokens of letters and digits, so "9:6" goes); its chunk tokens are those of the sampled chunk's header and
    text, each once. `without_embedding` counts the questions semantic search could not run.

    No corpus read and no model call.
    """
    rows = []
    for kind, spellings in _SPELLINGS.items():
        of_kind = [item for item in searched if item[0].kind == kind]
        for spelling in (None, *spellings):
            asked = [item for item in of_kind if spelling is None or item[0].spelling == spelling]
            if asked:
                modes = {mode: _score([results[mode] for *_, results in asked], kind) for mode in _SEARCH_MODES}
                rows.append(SearchTestRow(kind=kind, spelling=spelling, questions=len(asked), modes=modes))
    misses = [_miss(question, chunk, results) for question, chunk, results in searched
              if any(result is not None and result.rank is None for result in results.values())]
    without_embedding = sum(1 for *_, results in searched if results["semantic"] is None)
    return SearchTestResult(rows=rows, misses=misses, skipped=skipped, without_embedding=without_embedding)


def _score(results: list[ModeResult | None], kind: SearchQuestionKind) -> SearchTestScore | None:
    """One mode on one row's questions; None when it searched none of them."""
    ran = [result for result in results if result is not None]
    if not ran:
        return None

    def share(limit: int) -> float:
        return sum(1 for result in ran if result.rank is not None and result.rank <= limit) / len(ran)

    heading = sum(1 for result in ran if result.heading) if kind == "statute" else None
    return SearchTestScore(questions=len(ran), top1=share(1), top5=share(5), top10=share(_TOP_K), heading=heading)


def _hit(chunk: dict) -> SearchTestHit:
    return SearchTestHit(chunk_id=chunk["chunk_id"], source=chunk_source(chunk), text=chunk["text"])


def _miss(question: Question, chunk: dict, results: dict[SearchMode, ModeResult | None]) -> SearchTestMiss:
    ran = {mode: result for mode, result in results.items() if result is not None}
    return SearchTestMiss(
        question=question.text, kind=question.kind, spelling=question.spelling, chunk=_hit(chunk),
        ranks={mode: result.rank for mode, result in ran.items()},
        top={mode: [_hit(found) for found in result.top] for mode, result in ran.items()},
        question_tokens=[SearchTestToken(token=token, searched=is_keyword_term(token))
                         for token in dict.fromkeys(analyze(question.text, "stem"))],
        chunk_tokens=list(dict.fromkeys(analyze(chunk_text(chunk), "stem"))),
    )


def run_search_test(retriever: "DiskRetriever | LocalRetriever", client: "OpenAI", model: str, count: int,
                    on_progress: Callable[[int, int, int], None] | None = None,
                    rng: random.Random | None = None) -> SearchTestResult:
    """One whole search test, in the calling thread: draw `count` chunks (sample_chunks), then chunk by chunk write
    its natural question (write_natural_question) and its reference questions (reference_questions), search each one
    (search_question), and return the report (build_report).

    A chunk whose natural question cannot be written (QuestionNotWritten) is skipped, its reference questions too, and
    counted; the run goes on. When every sampled chunk is skipped there is nothing to report: NoQuestionsWritten is
    raised, naming the last failure's reason, so a key without credits is not shown as an empty result. The run does
    not wait for the rest: after _GIVE_UP_AFTER skipped chunks and no question written yet, it stops the same way.

    `on_progress(sampled, chunks_done, questions_done)` is called after the draw, after each question searched and
    after each chunk finished or skipped, so its last call has chunks_done equal to sampled.

    `client` and `model` are write_natural_question's; `rng` fixes the draw and the random picks, for tests. Raises
    CorpusUnavailable when the corpus cannot be read or is empty, at any point of the run: there is then no result.
    """
    rng = rng or random.Random()
    chunks = sample_chunks(retriever, count, rng)
    searched: list[tuple[Question, dict, dict[SearchMode, ModeResult | None]]] = []
    skipped = 0
    last_reason = ""

    def progress(chunks_done: int) -> None:
        if on_progress is not None:
            on_progress(len(chunks), chunks_done, len(searched))

    progress(0)
    for done, chunk in enumerate(chunks):
        try:
            natural = write_natural_question(chunk, client, model)
        except QuestionNotWritten as error:
            skipped += 1
            last_reason = error.reason
            if not searched and skipped == _GIVE_UP_AFTER < len(chunks):
                raise NoQuestionsWritten(f"No question could be written for the first {skipped} of the {len(chunks)} "
                                         f"sampled chunks, so the run stopped. {last_reason}".strip()) from error
        else:
            for question in (Question(natural, "natural"), *reference_questions(chunk, rng)):
                searched.append((question, chunk, search_question(retriever, question, chunk)))
                progress(done)
        progress(done + 1)
    if chunks and skipped == len(chunks):
        raise NoQuestionsWritten(f"No question could be written for any of the {len(chunks)} sampled chunks. "
                                 f"{last_reason}".strip())
    return build_report(searched, skipped)
