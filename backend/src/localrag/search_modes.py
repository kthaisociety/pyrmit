"""
Search mode test (issue #124): draws chunks from the connected corpus, writes questions from them and compares
semantic, keyword and hybrid search on those questions. Run from the Pipeline view (routers/pipeline.py).
"""

import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from schemas import SearchMode, SearchQuestionKind, SearchTestResult

if TYPE_CHECKING:
    from openai import OpenAI

    from localrag.retriever import LocalRetriever
    from localrag.store import DiskRetriever


class CorpusUnavailable(RuntimeError):
    """The connected corpus cannot be read, or holds no chunk to test. The message says which, for the page."""


class QuestionNotWritten(RuntimeError):
    """The model gave no question for a chunk: the run skips that chunk and counts it."""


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

    Reads the corpus only, with no model call. Raises CorpusUnavailable when the corpus cannot be read or holds no
    chunk of either kind.
    """
    raise NotImplementedError


def write_natural_question(chunk: dict, client: "OpenAI", model: str) -> str:
    """Have the model write one question that `chunk` answers, the way a user who has not seen the text would ask it.

    The model is asked to write it in Swedish, the language the chat searches the corpus in, in other words than the
    chunk's, and without the chunk's statute section, property label or plan identifier (those make the reference
    questions). This rests on the instructions sent: the returned wording is not checked.

    `chunk` is one sample_chunks returned: its header and text are what the model reads. `client` comes from
    llm.get_openai_client(), so the request runs on the key in force when it was made (llm.openrouter_key); `model`
    is the resolved model name. One model request per call.

    Returns the question on one line, without surrounding whitespace, never empty. Raises QuestionNotWritten when the
    request fails or the model answers with nothing.
    """
    raise NotImplementedError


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
    raise NotImplementedError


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
    searched. Raises CorpusUnavailable when the corpus cannot be read.
    """
    raise NotImplementedError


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
    raise NotImplementedError


def run_search_test(retriever: "DiskRetriever | LocalRetriever", client: "OpenAI", model: str, count: int,
                    on_progress: Callable[[int, int, int], None] | None = None,
                    rng: random.Random | None = None) -> SearchTestResult:
    """One whole search test, in the calling thread: draw `count` chunks (sample_chunks), then chunk by chunk write
    its natural question (write_natural_question) and its reference questions (reference_questions), search each one
    (search_question), and return the report (build_report).

    A chunk whose natural question cannot be written (QuestionNotWritten) is skipped, its reference questions too, and
    counted; the run goes on.

    `on_progress(sampled, chunks_done, questions_done)` is called after the draw, after each question searched and
    after each chunk finished or skipped, so its last call has chunks_done equal to sampled.

    `client` and `model` are write_natural_question's; `rng` fixes the draw and the random picks, for tests. Raises
    CorpusUnavailable when the corpus cannot be read or is empty, at any point of the run: there is then no result.
    """
    raise NotImplementedError
