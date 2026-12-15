"""
The Uppsala case study: does the agent work on the kommun the hosted corpus knows best? Shown in the Benchmark view's
"Uppsala case study" tab (GET /api/benchmark/uppsala) from data/agentic/uppsala-study.json, which `summary` builds.

Four parts, each its own command so a paid one can be re-run alone:

  modes     agentic/cases_uppsala.jsonl: 12 Uppsala questions, three per mode (verdict / explain / propose /
            develop). A case with a `pin` is asked twice: with the place pinned (the profile before the question, as
            the chat sends it) and with the address typed and nothing pinned. Each answer is graded on its task's key
            points by the MiMo judge (agentic.bench.grade_answer, the pinned place's data counting as a source), on
            whether the agent picked the case's mode, and put to the chat's live claim check.
            --single-format is the ablation: the four mode formats and the mode guide replaced by one answer format,
            so the scores show what the modes add.
  pins      the map-pin benchmark, run apart (place.bench_answers, 15 Uppsala places under the conditions pin /
            address / vague / conflict / general / general_pin): `summary --pins <file>` reads its result
  compare   the claim check of stored answers run again with another decision model (COMPARE_MODEL, Liquid's d1.3
            ultra), to compare its verdicts with the live check's, claim by claim (same stretches, other model)
  coverage  free: how much of what Uppsala publishes the hosted corpus holds. Plans in force (Uppsala's own plan
            layer, complete) with documents, a plankarta and readable text, by decade of their legal force; guidance
            topics a resident asks about, by document title; the corpus's Uppsala documents by type

Every run checks claims with the live check, as the chat does (agentic.claim_check.CheckOptions defaults: Jev, the
places the agent looked up counting as sources); `compare` reruns it with COMPARE_MODEL. Paid commands stop starting answers past --max-cost.

    cd backend   (LOCAL_RAG_STORE=neon LOCAL_RAG_MODEL=or-bge-m3: the hosted corpus, as the deployed app)
    python -m agentic.uppsala_study modes --repeats 2
    python -m agentic.uppsala_study modes --single-format
    python -m place.bench_answers run --repeats 1 --claim-check --label uppsala-study
    python -m agentic.uppsala_study compare data/agentic/uppsala-modes-<time>.json data/agentic/place-answers-<time>-uppsala-study.json
    python -m agentic.uppsala_study coverage
    python -m agentic.uppsala_study summary --pins data/agentic/place-answers-<time>-uppsala-study.json
"""

import argparse
import gzip
import json
import os
import re
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from statistics import fmean

from agentic.claim_check import CheckOptions
from corpus.common import RESULTS_ROOT, read_jsonl

CASES_PATH = Path(__file__).resolve().parent / "cases_uppsala.jsonl"
FINDINGS_PATH = Path(__file__).resolve().parent / "uppsala_findings.json"  # hand-written reading of the numbers
RESULTS_DIR = RESULTS_ROOT / "agentic"
STUDY_PATH = RESULTS_DIR / "uppsala-study.json"
KOMMUN = "0380"
# The claim check is the chat's live one (CheckOptions defaults, Jev); COMPARE_MODEL is the second decision model its
# verdicts are compared with, claim by claim (`compare`). Until 2026-12-15 the study checked with d1.3 and compared Jev
COMPARE_MODEL = "liquid/d1.3-ultra"
JUDGE_MODEL = "xiaomi/mimo-v2.6-flash"
TASKS = ("verdict", "explain", "propose", "develop")
MAX_COST_USD = 3.0

# The ablation's one format: the four mode formats of agent.ANSWER_FORMAT give way to this, the citation, grounding
# and completeness rules after them stay
SINGLE_FORMAT = """Answer in markdown, in the answer language (see the answer-language rule below), in the same format for every question (the mode you give answer_ready is only recorded). The headings are given in English; a Swedish answer uses the Swedish headings in brackets:
  **Answer:** [**Svar:**] two or three sentences.
  **Details:** [**Detaljer:**] bullets, each with its rule or document.
  **Next steps:** [**Nästa steg:**] what the user should do next.
  **Uncertainties:** [**Osäkerheter:**] what the corpus did not show and what the user must check."""
SINGLE_MODES = ("Kinds of questions: call answer_ready with the mode that fits best (verdict, explain, propose, develop, "
                "or off_topic); it is recorded, and every answer uses the same format.\n\n")

# Guidance a resident asks about, found by document title in the kommun's documents (case-insensitive regex)
GUIDANCE_TOPICS = {
    "Bygglov: how to apply": r"ansökan bygglov|bygglovhjälpen|därför behövs bygglov",
    "Förhandsbesked": r"förhandsbesked",
    "Fees (bygglov taxa)": r"avgifter för bygglov|taxebestämmelser för plan",
    "Strandskydd and dispens": r"strandskydd",
    "Enskilt avlopp": r"enskilt avlopp|enskilda avlopp",
    "Attefall / komplementbyggnad": r"attefall|komplementbyggnad",
    "Detaljplan process / planbesked": r"planbesked|så tas en detaljplan fram|detaljplaneprocess",
    "Översiktsplan": r"översiktsplan",
    "Nybyggnadskarta / maps": r"nybyggnadskarta|karta",
    "Kontrollplan examples": r"kontrollplan",
}


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    return list(read_jsonl(path))


def conditions(case: dict) -> list[str]:
    """A case with a pin is asked with it ("pin") and with the address typed, nothing pinned ("address"); the others
    as written, nothing pinned ("plain")."""
    return ["pin", "address"] if case.get("pin") else ["plain"]


def jobs(cases: list[dict], repeats: int) -> list[tuple[str, str, int]]:
    return [(case["id"], condition, repeat) for repeat in range(repeats) for case in cases
            for condition in conditions(case)]


def prompt_for(case: dict, condition: str, profile_of: Callable[[float, float], dict],
               law_text: Callable[[str, str], str | None] | None = None) -> tuple[str, str, str | None]:
    """(what the user typed, what the agent gets, the place data shown to it or None), as the chat builds them: the
    pinned place's profile before the question, or the no-pin hint."""
    from place.context import place_context, question_with_place

    if condition == "pin":
        profile = profile_of(case["pin"]["lat"], case["pin"]["lon"])
        return case["question"], question_with_place(case["question"], profile, law_text), place_context(profile, law_text)
    typed = case["question_address"] if condition == "address" else case["question"]
    return typed, question_with_place(typed, None), None


def single_format_prompt(prompt: str | None = None) -> str:
    """The agent's system prompt with the mode guide and the four mode formats replaced by SINGLE_FORMAT."""
    from agentic import agent

    prompt = agent.SYSTEM_PROMPT if prompt is None else prompt
    tail = agent.ANSWER_FORMAT[agent.ANSWER_FORMAT.index("Citations:"):]
    return (prompt.replace(agent.MODES_GUIDE, SINGLE_MODES + agent.ASK_GUIDE)
            .replace(agent.ANSWER_FORMAT, SINGLE_FORMAT + "\n" + tail))


# The hybrid: the mode guide stays (it steers the exploration, e.g. propose works from the översiktsplan), one shared
# format replaces the four, with the verdict line and the obstacles / ways only where the question calls for them
HYBRID_FORMAT = """Answer in markdown, in the answer language (see the answer-language rule below), in one shared format whatever the mode. The headings are given in English; a Swedish answer uses the Swedish headings in brackets:
  **Verdict:** [**Bedömning:**] only when the user asks whether a project is allowed: one of Feasible / Feasible with conditions / Not feasible as described / Unclear [Genomförbart / Genomförbart med villkor / Inte genomförbart som beskrivet / Oklart], followed by one sentence.
  **Answer:** [**Svar:**] two or three sentences that answer the question.
  **Details:** [**Detaljer:**] bullets, each with its rule or document. For a project idea, say what could block it and the ways to make it work; when the user asks where to build, give 2-4 places the kommun's documents name, each with why it fits and its main constraint.
  **Next steps:** [**Nästa steg:**] what the user should do next (permits, who to contact, fees and processing times when found).
  **Questions for you:** [**Frågor till dig:**] only the missing facts that would change the answer; leave the heading out when there are none.
  **Uncertainties:** [**Osäkerheter:**] what the corpus did not show and what the user must check.
- off_topic: a short, plain answer of a few sentences, or for an unrelated question the polite decline: no headings, no citations."""
# hybrid-cite: the claim check flagged mostly advice glued to a cited rule (a next step, a reason): keep them apart
CITE_ONLY_SOURCE = ("Put a citation only on a sentence that states what its source says. Write your own advice, "
                    "inference or next step as a separate sentence without a citation, worded as advice (\"It is wise "
                    "to...\", \"Consider...\"), never as a rule.\n")


# hybrid-cite-v2: hybrid-cite lost ~6 points on verdict questions (the verdict format's "Key rules and constraints" and
# "Process and next steps" made the agent list every rule and step); the shared format takes those two sections
SHARED_FORMAT = """Answer in markdown, in the answer language (see the answer-language rule below), in one shared format whatever the mode. The headings are given in English; a Swedish answer uses the Swedish headings in brackets:
  **Verdict:** [**Bedömning:**] only when the user asks whether a project is allowed: one of Feasible / Feasible with conditions / Not feasible as described / Unclear [Genomförbart / Genomförbart med villkor / Inte genomförbart som beskrivet / Oklart], followed by one sentence.
  **Answer:** [**Svar:**] two or three sentences that answer the question.
  **Key rules and constraints:** [**Regler och begränsningar:**] bullets, each with its rule or document. For a project idea, also what could block it and the ways to make it work; when the user asks where to build, 2-4 places the kommun's documents name, each with why it fits and its main constraint.
  **Process and next steps:** [**Process och nästa steg:**] permits or notifications needed, who to contact at the kommun, fees and processing times when found.
  **Questions for you:** [**Frågor till dig:**] only the missing facts that would change the answer; leave the heading out when there are none.
  **Uncertainties:** [**Osäkerheter:**] what the corpus did not show and what the user must check.
- off_topic: a short, plain answer of a few sentences, or for an unrelated question the polite decline: no headings, no citations."""


def hybrid_format_prompt(prompt: str | None = None, cite_only_source: bool = False,
                         answer_format: str = HYBRID_FORMAT) -> str:
    """The agent's system prompt with the four mode formats replaced by `answer_format` (the mode guide kept);
    `cite_only_source` adds CITE_ONLY_SOURCE before the citation rule."""
    from agentic import agent

    prompt = agent.SYSTEM_PROMPT if prompt is None else prompt
    tail = agent.ANSWER_FORMAT[agent.ANSWER_FORMAT.index("Citations:"):]
    return prompt.replace(agent.ANSWER_FORMAT,
                          answer_format + "\n" + (CITE_ONLY_SOURCE if cite_only_source else "") + tail)


# The four mode formats the agent answered in until the shared format went live (agent.ANSWER_FORMAT up to its
# citation rules, before 2026-12-10): the "modes" variant, the base the other formats are compared with
MODE_FORMATS = """Answer in markdown, in the answer language (see the answer-language rule below), in the format of the mode you chose. The headings are given in English; a Swedish answer uses the Swedish headings in brackets:
- verdict:
  **Verdict:** [**Bedömning:**] one of Feasible / Feasible with conditions / Not feasible as described / Unclear [Genomförbart / Genomförbart med villkor / Inte genomförbart som beskrivet / Oklart], followed by one sentence.
  **Key rules and constraints:** [**Regler och begränsningar:**] bullets.
  **Process and next steps:** [**Process och nästa steg:**] permits/notifications needed, who to contact at the kommun, fees and processing times when found.
  **Uncertainties:** [**Osäkerheter:**] what the corpus did not show and what the user must check (e.g. the exact detaljplan for their property).
- explain:
  **Answer:** [**Svar:**] two or three sentences.
  **How it works:** [**Så fungerar det:**] numbered steps or bullets, each with its rule or document.
  **In <kommun>:** [**I <kommun>:**] local specifics (pages, fees, processing times, contacts), when the question names a kommun.
  **Uncertainties:** [**Osäkerheter:**] as above.
- propose:
  **Options:** [**Alternativ:**] 2-4 options, each a short paragraph: the place as the documents name it, what could be built there, why
  it fits (what the plan says), its main constraints, and the first step (planbesked, förhandsbesked, bygglov).
  **What decides between them:** [**Vad som avgör mellan dem:**] the constraints and choices that matter most.
  **Questions for you:** [**Frågor till dig:**] what would narrow the options.
  **Uncertainties:** [**Osäkerheter:**] as above.
- develop:
  **Your project as understood:** [**Ditt projekt som vi förstår det:**] one or two sentences.
  **What could block it:** [**Vad som kan stoppa det:**] bullets, each with its rule.
  **Ways to make it work:** [**Sätt att få det att fungera:**] concrete options (location, scale, plan route, shared facilities, phasing), each with the
  rule or plan statement that allows it.
  **Suggested path:** [**Föreslagen väg:**] ordered next steps.
  **Questions for you:** [**Frågor till dig:**] the missing facts that change the answer.
  **Uncertainties:** [**Osäkerheter:**] as above.
- off_topic: a short, plain answer of a few sentences, or for an unrelated question the polite decline: no headings, no citations, no **Verdict:** line.
In explain / propose / develop, add a **Verdict:** [**Bedömning:**] line only if the user asks whether something is allowed."""


VARIANTS = {  # name -> the system prompt it runs with (None: the agent's own)
    "live": lambda: None,
    "modes": lambda: hybrid_format_prompt(answer_format=MODE_FORMATS),
    "single": single_format_prompt,
    "hybrid": hybrid_format_prompt,
    "hybrid-cite": lambda: hybrid_format_prompt(cite_only_source=True),
    "hybrid-cite-v2": lambda: hybrid_format_prompt(cite_only_source=True, answer_format=SHARED_FORMAT),
}


def hosted_dev_cases() -> list[dict]:
    """The larger dev set for format changes, every case answerable on the hosted corpus (laws, Uppsala, Vallentuna,
    Stockholm): the Uppsala cases, the hand-written verdict and task cases of those kommuner, and the should-answer
    explain cases of the missing-info set (4 Swedish, 4 English, first in file order). Ids are unique."""
    hosted = {"0115", "0180", "0380"}
    out = {case["id"]: case for case in load_cases()}
    folder = Path(__file__).resolve().parent
    for name in ("cases.jsonl", "cases_tasks.jsonl"):
        for case in read_jsonl(folder / name):
            if case.get("kommun") and set(case["kommun"]) <= hosted and not any(
                    case["id"] == known or case["question"] == other["question"] for known, other in out.items()):
                out[case["id"]] = case
    per_lang: Counter = Counter()
    for case in read_jsonl(folder / "cases_missing_info.jsonl"):
        if (case.get("expect") == "answer" and case.get("task") == "explain" and set(case.get("kommun") or []) <= hosted
                and per_lang[case.get("lang")] < 4):
            per_lang[case.get("lang")] += 1
            out[case["id"]] = {key: value for key, value in case.items() if key != "expect"}
    return list(out.values())


class ModesBench:
    """Runs the agent on (case, condition, repeat) jobs and grades each answer. `run_agent`, `tools`, `profile_of`,
    `grade` (agentic.bench.grade_answer) and `claim_support` (agentic.bench.claim_support) default to the chat's."""

    def __init__(self, cases: list[dict], *, variant: str = "live", judge_model: str = JUDGE_MODEL,
                 max_cost: float = MAX_COST_USD, run_agent=None, tools=None, profile_of=None, grade=None,
                 claim_support=None, disabled_tools: set[str] | None = None):
        self.cases = {case["id"]: case for case in cases}
        self.disabled_tools = set(disabled_tools or ())  # left out of the agent's tools (agent.run_agent)
        self.variant, self.judge_model, self.max_cost = variant, judge_model, max_cost
        self._run_agent, self._tools, self._profile_of = run_agent, tools, profile_of
        self._grade, self._claim_support = grade, claim_support
        self._profiles: dict[tuple[float, float], dict] = {}
        self._lock = threading.Lock()
        self.spent = 0.0

    def _setup(self) -> None:
        if self._run_agent is None:
            from agentic.agent import run_agent
            from agentic.service import get_tools

            self._run_agent, self._tools = run_agent, self._tools or get_tools()
        if self._grade is None:
            from agentic.bench import claim_support, grade_answer

            self._grade, self._claim_support = grade_answer, self._claim_support or claim_support
        if self._profile_of is None:
            from place.profile import build_profile

            self._profile_of = build_profile

    def profile_of(self, lat: float, lon: float) -> dict:
        with self._lock:
            cached = self._profiles.get((lat, lon))
        if cached is None:
            cached = self._profile_of(lat, lon)
            with self._lock:
                self._profiles[(lat, lon)] = cached
        return cached

    def _law_text(self) -> Callable[[str, str], str | None] | None:
        from place.bench_answers import AnswerBench

        return AnswerBench._law_text(self._tools)

    def run_one(self, job: tuple[str, str, int]) -> dict | None:
        """One answer and its grade as a result row, or None once the budget is spent."""
        case_id, condition, repeat = job
        if self.spent >= self.max_cost:
            return None
        self._setup()
        case = self.cases[case_id]
        typed, question, place_text = prompt_for(case, condition, self.profile_of, self._law_text())
        row = {"case": case_id, "task": case.get("task", "verdict"), "condition": condition, "repeat": repeat,
               "variant": self.variant, "question": typed}
        try:
            run = self._run_agent(question, self._tools, effort=os.getenv("AGENT_EFFORT", "medium").strip(),
                                  explore_effort=os.getenv("AGENT_EXPLORE_EFFORT", "medium").strip() or None,
                                  max_steps=int(os.getenv("AGENT_MAX_STEPS", "10")),
                                  **({"disabled_tools": self.disabled_tools} if self.disabled_tools else {}))
        except Exception as exc:  # noqa: BLE001 - a failed run is a result, not a crash of the study
            row["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            return row
        from agentic.bench import evidence_recall, mode_ok

        # A question card (ask_user) also fills run.answer, with the questions as text: it is recorded, not graded
        asked = bool(run.questions)
        # The places the agent looked up for a typed address (look_up_place) are shown data too
        place_text = "\n\n".join(filter(None, [place_text, *run.places])) or None
        row.update(answer="" if asked else run.answer, mode=run.mode,
                   mode_ok=mode_ok(case, run.mode) if run.answer and not asked else None,
                   asked=asked, offer_pin=bool(run.offer_pin),
                   questions=[q.question for q in run.questions], seconds=run.seconds,
                   first_token_s=run.first_token_s, cost=round(run.usage.get("cost", 0.0), 5), error=run.error,
                   tool_calls=len(run.steps), tools=[step.get("tool") for step in run.steps],
                   evidence=evidence_recall(case, run.seen_chunks, self._tools), seen=list(run.seen_chunks),
                   place_text=place_text)
        if row["answer"]:
            grade = self._grade(case, run.answer, self._tools, self.judge_model, run.seen_chunks, place_text)
            row.update({key: value for key, value in grade.items() if key != "comment"}, comment=grade.get("comment"))
            row.update(self._claim_support(run, self._tools, place_text))
        with self._lock:
            self.spent += row["cost"] + float(row.get("judge_cost") or 0)
        return row


def run_modes(cases: list[dict], *, repeats: int = 2, workers: int = 3, bench: ModesBench | None = None,
              out_dir: Path = RESULTS_DIR, resume: Path | None = None, set_name: str = "uppsala") -> dict:
    """Run every job and save the rows to `out_dir`/uppsala-modes-<time>[-<variant>][-<set>].json after each answer
    (the variant and set left out for the default ones; `resume` continues such a file). Returns the result {"date",
    "variant", "set", "agent", "judge", "claim_model", "corpus", "rows", "spent", "path"}."""
    bench = bench or ModesBench(cases)
    if resume:
        path = Path(resume)
        result = json.loads(path.read_text(encoding="utf-8"))
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")  # noqa: DTZ005 - the local time names the run
        tags = "".join(f"-{tag}" for tag in (bench.variant, set_name) if tag not in ("modes", "uppsala"))
        path = Path(out_dir) / f"uppsala-modes-{stamp}{tags}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        result = {"date": datetime.now().isoformat(timespec="seconds"), "variant": bench.variant,  # noqa: DTZ005
                  "set": set_name,
                  "agent": {"model": os.getenv("AGENT_MODEL") or os.getenv("LLM_MODEL") or "openai/gpt-6-luna",
                            "effort": os.getenv("AGENT_EFFORT", "medium"),
                            "explore_effort": os.getenv("AGENT_EXPLORE_EFFORT", "medium")},
                  "judge": bench.judge_model, "claim_model": claim_model(),
                  "corpus": os.getenv("LOCAL_RAG_STORE", "disk"), "rows": []}
    done = {(row["case"], row["condition"], row["repeat"]) for row in result["rows"] if not row.get("error")}
    result["rows"] = [row for row in result["rows"] if not row.get("error")]
    todo = [job for job in jobs(list(bench.cases.values()), repeats) if job not in done]
    lock = threading.Lock()

    def one(job):
        row = bench.run_one(job)
        if row is None:
            return
        with lock:
            result["rows"].append(row)
            result["spent"] = round(sum(r.get("cost", 0) + float(r.get("judge_cost") or 0) for r in result["rows"]), 4)
            path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        points = "-" if row.get("points") is None else f"{row['points']:.2f}"
        print(f"  {row['case']:<36} {row['condition']:<8} mode {row.get('mode') or '-':<8} points {points}  "
              f"claims {row.get('claim_support')}  {row.get('seconds') or 0:>5.0f}s  ${row.get('cost', 0):.4f}",
              flush=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(one, todo))
    result["path"] = str(path)
    return result


# --- claim check with another decision model -------------------------------------------------------------------------

def claim_model() -> str:
    """The decision model this process's runs check claims with (agentic.bench.CLAIM_OPTIONS, else the live one)."""
    import agentic.bench as agentic_bench

    return (agentic_bench.CLAIM_OPTIONS or CheckOptions()).model


def recheck_claims(rows: list[dict], tools, model: str, check=None, workers: int = 8) -> None:
    """Run the claim check again with decision model `model` on every row that has a checked answer, and store its
    verdicts per stretch under row["claim_compare"][model] = [verdict, ...] (the stretches are the same: only the model
    changes). `check` defaults to agentic.claim_check.check_claims."""
    from agentic.tools import resolve_cited

    if check is None:
        from agentic.claim_check import check_claims as check
    options = CheckOptions(model=model)

    def one(row: dict) -> None:
        if not row.get("answer") or row.get("claim_check") != "checked":
            return
        if (row.get("claim_compare") or {}).get(model) is not None:
            return
        seen = row.get("seen") or []
        result = check(row["answer"], lambda chunk_id: resolve_cited(tools.get_chunk, chunk_id, seen),
                       row.get("place_text"), options=options)
        row.setdefault("claim_compare", {})[model] = ([claim.verdict for claim in result.claims]
                                                      if result.status == "checked" else None)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(one, rows))


def claim_agreement(rows: list[dict], model: str) -> dict | None:
    """Stretch-by-stretch agreement between the study's claim check (row["claim_list"]) and `model`'s: {"claims",
    "agree" (share), "both_supported", "only_study_supported", "only_other_supported", "both_flagged",
    "other_support" (share of `model`'s supported)}; None without compared rows."""
    pairs = []
    for row in rows:
        other = (row.get("claim_compare") or {}).get(model)
        mine = [claim["verdict"] for claim in row.get("claim_list") or []]
        if other is not None and len(other) == len(mine):
            pairs += list(zip(mine, other, strict=True))
    if not pairs:
        return None
    count = Counter((a == "supported", b == "supported") for a, b in pairs)
    return {"claims": len(pairs), "agree": round(sum(a == b for a, b in pairs) / len(pairs), 3),
            "both_supported": count[(True, True)], "only_study_supported": count[(True, False)],
            "only_other_supported": count[(False, True)], "both_flagged": count[(False, False)],
            "other_support": round(sum(b == "supported" for _, b in pairs) / len(pairs), 3)}


# --- coverage ----------------------------------------------------------------------------------------------------------

def corpus_file(store, path: str) -> str | None:
    """A small file of the corpus database (corpus_files, gzip), or None."""
    rows = store.execute("SELECT data FROM corpus_files WHERE path = %s", (path,))
    return gzip.decompress(bytes(rows[0][0])).decode("utf-8") if rows else None


def _decade(date: str | None) -> str:
    year = (date or "")[:4]
    if not year.isdigit():
        return "unknown"
    return "before 1970" if int(year) < 1970 else f"{year[:3]}0s"


def plan_coverage(plans: list[dict], links: list[dict], chunks_per_doc: dict[str, int], ocr_docs: set[str]) -> dict:
    """Plans in force (plan layer features' properties) against the documents linked to them: per plan whether it
    has any document, a plankarta, a planbeskrivning, and a document with readable text (chunks in the corpus);
    overall and per decade of legal force. Documents that are scans read by the OCR are counted apart."""
    by_plan: dict[str, list[dict]] = {}
    for link in links:
        by_plan.setdefault(link["key"], []).append(link)
    out = {"plans": 0, "with_documents": 0, "with_plankarta": 0, "with_planbeskrivning": 0, "readable": 0,
           "documents": 0, "documents_readable": 0, "documents_ocr": 0, "by_decade": {}, "levels": Counter()}
    for plan in plans:
        key = plan.get("Aktbeteckning")
        mine = by_plan.get(key, [])
        decade = out["by_decade"].setdefault(_decade(plan.get("LagaKraftDatum")),
                                             {"plans": 0, "with_documents": 0, "readable": 0})
        roles = {link.get("role") for link in mine}
        readable = any(chunks_per_doc.get(link["doc_id"], 0) > 0 for link in mine)
        out["plans"] += 1
        decade["plans"] += 1
        if mine:
            out["with_documents"] += 1
            decade["with_documents"] += 1
            out["levels"][mine[0].get("level") or "?"] += 1
        out["with_plankarta"] += "plankarta" in roles
        out["with_planbeskrivning"] += "planbeskrivning" in roles
        out["readable"] += readable
        decade["readable"] += readable
    docs = {link["doc_id"] for link in links}
    out["documents"] = len(docs)
    out["documents_readable"] = sum(chunks_per_doc.get(doc, 0) > 0 for doc in docs)
    out["documents_ocr"] = len(docs & ocr_docs)
    out["levels"] = dict(out["levels"])
    out["by_decade"] = dict(sorted(out["by_decade"].items(),
                                   key=lambda item: (item[0] == "unknown", item[0] != "before 1970", item[0])))
    return out


def guidance_coverage(titles: list[tuple[str, str]], topics: dict[str, str] = GUIDANCE_TOPICS) -> list[dict]:
    """Per topic, the documents (doc type, title) whose title matches it: {"topic", "documents", "examples"}."""
    out = []
    for topic, pattern in topics.items():
        hits = [title for _, title in titles if re.search(pattern, title or "", re.IGNORECASE)]
        out.append({"topic": topic, "documents": len(hits), "examples": sorted(set(hits))[:3]})
    return out


def coverage(store, kommun: str = KOMMUN) -> dict:
    """The coverage section of the study, from the corpus database (PgStore): plan layer, plan-document links, chunks,
    OCR outputs and document titles."""
    manifest = json.loads(corpus_file(store, f"geo/{kommun}/manifest.json") or "{}")
    plans = [feature["properties"] for feature in json.loads(corpus_file(store, f"geo/{kommun}/plans.geojson")
                                                                 or '{"features": []}')["features"]]
    links = [json.loads(line) for line in (corpus_file(store, f"geo/{kommun}/plan_links.jsonl") or "").splitlines()
             if line.strip()]
    docs = store.execute("SELECT doc_id, doc_type, MIN(title), COUNT(*) FROM corpus_chunks WHERE kommun_code = %s "
                         "GROUP BY doc_id, doc_type", (kommun,))
    chunks_per_doc = {doc_id: count for doc_id, _, _, count in docs}
    by_type = Counter(doc_type for _, doc_type, _, _ in docs)
    chunks_by_type = Counter()
    for _, doc_type, _, count in docs:
        chunks_by_type[doc_type] += count
    ocr_docs = store.ocr_doc_ids(kommun) if hasattr(store, "ocr_doc_ids") else set()
    layer = (manifest.get("layers") or {}).get("plans") or {}
    return {
        "kommun": kommun, "plan_layer": {"source": layer.get("provider"), "fetched": layer.get("fetched"),
                                         "complete": layer.get("complete"), "count": layer.get("count")},
        "plans": plan_coverage(plans, links, chunks_per_doc, ocr_docs),
        "documents": {"total": len(docs), "chunks": sum(chunks_per_doc.values()),
                      "by_type": dict(by_type.most_common()), "chunks_by_type": dict(chunks_by_type.most_common()),
                      "scanned_read_by_ocr": len(ocr_docs)},
        "guidance": guidance_coverage([(doc_type, title) for _, doc_type, title, _ in docs if doc_type != "detaljplan"]),
    }


# --- summary -----------------------------------------------------------------------------------------------------------

def _mean(values) -> float | None:
    values = [float(value) for value in values if value is not None]
    return round(fmean(values), 3) if values else None


def _share(rows: list[dict], key: str) -> float | None:
    return _mean(None if row.get(key) is None else float(bool(row[key])) for row in rows)


def _claims(rows: list[dict]) -> dict:
    checked = [row for row in rows if row.get("claim_check") == "checked"]
    claims = sum(row.get("claims_checked") or 0 for row in checked)

    def share(verdict: str) -> float | None:
        return round(sum(row.get(f"claims_{verdict}") or 0 for row in checked) / claims, 3) if claims else None
    return {"answers": len(checked), "claims": claims, "supported": share("supported"),
            "unsupported": share("unsupported"), "uncited": share("uncited"),
            "failed": sum(row.get("claim_check") == "failed" for row in rows)}


def group_stats(rows: list[dict]) -> dict:
    """Means over a group of modes rows: answers, asked (question cards), points, mode_ok, verdict_ok, anchors,
    proposals_sourced, evidence, unsupported (judge), claim shares, seconds, first token, cost, tool calls."""
    answered = [row for row in rows if row.get("answer")]
    return {"answers": len(rows), "asked": sum(bool(row.get("asked")) for row in rows),
            "errors": sum(bool(row.get("error")) for row in rows),
            "points": _mean(row.get("points") for row in answered), "mode_ok": _share(answered, "mode_ok"),
            "verdict_ok": _share(answered, "verdict_ok"), "anchors": _mean(row.get("anchors") for row in answered),
            "proposals_sourced": _mean(row.get("proposals_sourced") for row in answered),
            "evidence": _mean(row.get("evidence") for row in answered),
            "unsupported": _mean(row.get("unsupported") for row in answered),
            "claim_support": _claims(answered)["supported"],
            "seconds": _mean(row.get("seconds") for row in rows),
            "first_token_s": _mean(row.get("first_token_s") for row in rows),
            "cost": _mean(row.get("cost") for row in rows),
            "tool_calls": _mean(row.get("tool_calls") for row in rows)}


def modes_section(rows: list[dict], single: list[dict]) -> dict:
    """Per task and overall for the study's runs, the confusion of expected task vs mode chosen, per condition for the
    pinned cases, and the ablation side by side (only the cases and conditions both variants ran)."""
    confusion: dict[str, Counter] = {task: Counter() for task in TASKS}
    accepted: dict[str, dict[str, bool]] = {task: {} for task in TASKS}  # the case accepts that mode (mode_ok)
    for row in rows:
        if row.get("answer"):
            mode = row.get("mode") or "none"
            confusion[row["task"]][mode] += 1
            accepted[row["task"]][mode] = accepted[row["task"]].get(mode, True) and bool(row.get("mode_ok"))
    ran_single = {(row["case"], row["condition"]) for row in single}
    paired = [row for row in rows if (row["case"], row["condition"]) in ran_single]
    return {
        "overall": group_stats(rows),
        "by_task": {task: group_stats([row for row in rows if row["task"] == task]) for task in TASKS},
        "by_condition": {condition: group_stats([row for row in rows if row["condition"] == condition])
                         for condition in ("plain", "pin", "address") if any(r["condition"] == condition for r in rows)},
        "confusion": {task: dict(counts) for task, counts in confusion.items()},
        "accepted": accepted,
        "ablation": None if not single else {
            "overall": {"modes": group_stats(paired), "single": group_stats(single)},
            "by_task": {task: {"modes": group_stats([r for r in paired if r["task"] == task]),
                               "single": group_stats([r for r in single if r["task"] == task])} for task in TASKS},
        },
    }


def paired_difference(rows: list[dict], base: list[dict], key: str = "points", draws: int = 2000,
                      seed: int = 0) -> dict | None:
    """Mean of `key` over (case, condition) pairs that both row sets answered (each pair's mean over its repeats),
    the difference rows - base and its 95 % bootstrap interval over the pairs; None without common pairs."""
    import random

    def per_pair(source: list[dict]) -> dict[tuple, float]:
        cells: dict[tuple, list[float]] = {}
        for row in source:
            if row.get(key) is not None and row.get("answer"):
                cells.setdefault((row["case"], row["condition"]), []).append(float(row[key]))
        return {pair: fmean(values) for pair, values in cells.items()}

    mine, theirs = per_pair(rows), per_pair(base)
    pairs = sorted(set(mine) & set(theirs))
    if not pairs:
        return None
    diffs = [mine[pair] - theirs[pair] for pair in pairs]
    rng = random.Random(seed)
    means = sorted(fmean(rng.choices(diffs, k=len(diffs))) for _ in range(draws))
    return {"pairs": len(pairs), "mean": round(fmean(mine[p] for p in pairs), 3),
            "base": round(fmean(theirs[p] for p in pairs), 3), "diff": round(fmean(diffs), 3),
            "low": round(means[int(0.025 * draws)], 3), "high": round(means[int(0.975 * draws) - 1], 3)}


def format_comparison(by_variant: dict[str, list[dict]], base: str = "modes") -> dict:
    """Each answer-format variant against `base` on the same questions: its stats (group_stats) overall and per task,
    and the paired difference of key points and of claims backed with a 95 % interval."""
    base_rows = by_variant[base]
    out = {}
    for variant, rows in by_variant.items():
        out[variant] = {"overall": group_stats(rows),
                        "by_task": {task: group_stats([r for r in rows if r["task"] == task]) for task in TASKS},
                        "points_vs_base": None if variant == base else paired_difference(rows, base_rows),
                        "claims_vs_base": None if variant == base else paired_difference(rows, base_rows, "claim_support")}
    return out


def cases_section(cases: list[dict], rows: list[dict], single: list[dict]) -> list[dict]:
    """One entry per case and condition: the question, its reference, and each answer with its scores (the answer
    text cut to 6,000 characters), for the tab's case-by-case list."""
    keep = ("repeat", "mode", "mode_ok", "points", "point_scores", "verdict", "verdict_ok", "anchors", "anchors_hit",
            "proposals_sourced", "evidence", "unsupported", "claim_support", "claims_checked", "claims_unsupported",
            "claims_uncited", "seconds", "cost", "tool_calls", "asked", "questions", "comment")
    out = []
    for case in cases:
        for condition in conditions(case):
            def answers(source: list[dict]) -> list[dict]:
                return [{**{key: row.get(key) for key in keep}, "answer": (row.get("answer") or "")[:6000],
                         "flagged": [claim for claim in row.get("claim_list") or [] if claim["verdict"] != "supported"][:8]}
                        for row in source if row["case"] == case["id"] and row["condition"] == condition]  # noqa: B023
            out.append({"id": case["id"], "task": case.get("task", "verdict"), "condition": condition,
                        "question": case["question_address"] if condition == "address" else case["question"],
                        "pin": case.get("pin") if condition == "pin" else None, "key_points": case["key_points"],
                        "anchors": [anchor["name"] for anchor in case.get("anchors") or []],
                        "source": case.get("source"), "answers": answers(rows), "single": answers(single)})
    return out


def pins_section(result: dict) -> dict:
    """The pin benchmark's result file in the tab's terms: per condition (place.bench_answers.summarise under its
    judge), the questions and the claim check per condition."""
    from place.bench_answers import summarise

    summary = summarise(result["rows"], result["judge"])
    summary.pop("by_case", None)
    # Summed from the rows: a resumed run's "spent" counts only its own answers
    spent = sum(row.get("cost") or 0 for row in result["rows"]) + sum(
        grade.get("cost") or 0 for row in result["rows"] for grade in (row.get("grades") or {}).values())
    return {"date": result.get("date"), "judge": result["judge"], "answers": len(result["rows"]),
            "cases": len(result.get("cases") or []), "spent": round(spent, 4), "conditions": summary,
            "claims": {condition: _claims([row for row in result["rows"] if row["condition"] == condition])
                       for condition in summary}}


def flagged_examples(rows: list[dict], limit: int = 8) -> list[dict]:
    """Claims the check flagged, one per answer at most, for the tab: {"case", "condition", "verdict", "text"}."""
    out = []
    for row in rows:
        for claim in row.get("claim_list") or []:
            if claim["verdict"] != "supported":
                out.append({"case": row["case"], "condition": row["condition"], "verdict": claim["verdict"],
                            "text": claim["text"][:400]})
                break
        if len(out) >= limit:
            break
    return out


def rows_by_variant(paths: list[Path]) -> dict[str, list[dict]]:
    """Every modes result file's rows grouped by its variant (both sets together), for format_comparison."""
    out: dict[str, list[dict]] = {}
    for path in paths:
        result = json.loads(Path(path).read_text(encoding="utf-8"))
        out.setdefault(result.get("variant", "modes"), []).extend(result["rows"])
    return out


def build_summary(cases: list[dict], modes: dict, single: dict | None, pins: dict | None, coverage_data: dict | None,
                  findings: list[dict] | None = None, spent_total: float | None = None,
                  formats: dict | None = None, locate: dict | None = None) -> dict:
    """The study as the Benchmark view's tab reads it (data/agentic/uppsala-study.json)."""
    rows, single_rows = modes["rows"], (single or {}).get("rows") or []
    every = rows + single_rows + ((pins or {}).get("rows") or [])
    agreement = claim_agreement(every, COMPARE_MODEL)
    pin_section = pins_section(pins) if pins else None
    return {
        "built": datetime.now().isoformat(timespec="seconds"),  # noqa: DTZ005
        "kommun": {"code": KOMMUN, "name": "Uppsala"},
        "setup": {"agent": modes.get("agent"), "judge": modes.get("judge"), "claim_model": modes.get("claim_model"),
                  "compare_model": COMPARE_MODEL, "corpus": modes.get("corpus"),
                  "files": [Path(f["path"]).name for f in (modes, single, pins, locate) if f and f.get("path")]},
        "cost": {"modes": modes.get("spent"), "single": (single or {}).get("spent"),
                 "pins": pin_section["spent"] if pin_section else None, "total": spent_total},
        "cases": len(cases), "answers": len(every),
        "modes": modes_section(rows, single_rows),
        "formats": formats,
        "pins": pin_section,
        "locate": pins_section(locate) if locate else None,
        "claim_check": {"model": modes.get("claim_model"), **_claims(every), "compare": agreement,
                        "examples": flagged_examples(rows + ((pins or {}).get("rows") or []))},
        "coverage": coverage_data,
        "case_list": cases_section(cases, rows, single_rows),
        "findings": findings or [],
    }


def _latest(pattern: str) -> Path | None:
    files = sorted(RESULTS_DIR.glob(pattern))
    return files[-1] if files else None


def _read(path: Path | None) -> dict | None:
    if not path:
        return None
    result = json.loads(Path(path).read_text(encoding="utf-8"))
    result["path"] = str(path)
    return result


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    os.environ.setdefault("CHAT_MODE", "agent")
    parser = argparse.ArgumentParser(description="The Uppsala case study")
    sub = parser.add_subparsers(dest="command", required=True)
    modes = sub.add_parser("modes")
    modes.add_argument("--repeats", type=int, default=2)
    modes.add_argument("--workers", type=int, default=3)
    modes.add_argument("--cases", nargs="*")
    modes.add_argument("--variant", default="live", choices=list(VARIANTS),
                       help="the answer format: the agent's modes, or one of the variants tested against them")
    modes.add_argument("--single-format", action="store_true", help="same as --variant single")
    modes.add_argument("--set", default="uppsala", choices=["uppsala", "hosted"],
                       help="uppsala: cases_uppsala.jsonl; hosted: the larger dev set (hosted_dev_cases)")
    modes.add_argument("--max-cost", type=float, default=MAX_COST_USD)
    modes.add_argument("--disable-tools", nargs="*", default=[], help="agent tools left out (e.g. look_up_place)")
    modes.add_argument("--resume", type=Path)
    compare = sub.add_parser("compare")
    compare.add_argument("paths", nargs="+", type=Path)
    compare.add_argument("--model", default=COMPARE_MODEL)
    sub.add_parser("coverage")
    show = sub.add_parser("summary")
    show.add_argument("--modes", type=Path)
    show.add_argument("--single", type=Path)
    show.add_argument("--pins", type=Path)
    show.add_argument("--coverage", type=Path)
    show.add_argument("--locate", type=Path, help="the pin benchmark's run with look_up_place (address typed)")
    show.add_argument("--spent", type=float, help="total spend of the study (USD), from the key's usage")
    args = parser.parse_args()
    cases = load_cases()
    if args.command == "modes":
        pool = hosted_dev_cases() if args.set == "hosted" else cases
        chosen = [case for case in pool if not args.cases or case["id"] in set(args.cases)]
        variant = "single" if args.single_format else args.variant
        prompt = VARIANTS[variant]()
        if prompt is not None:
            from agentic import agent

            agent.SYSTEM_PROMPT = prompt
        bench = ModesBench(chosen, variant=variant, max_cost=args.max_cost, disabled_tools=set(args.disable_tools))
        result = run_modes(chosen, repeats=args.repeats, workers=args.workers, bench=bench, resume=args.resume,
                           set_name=args.set)
        print(f"{len(result['rows'])} answers, ${result.get('spent')} -> {result['path']}")
    elif args.command == "compare":
        from agentic.service import get_tools

        tools = get_tools()
        for path in args.paths:
            result = json.loads(path.read_text(encoding="utf-8"))
            recheck_claims(result["rows"], tools, args.model)
            path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
            print(path.name, claim_agreement(result["rows"], args.model))
    elif args.command == "coverage":
        from agentic.service import get_tools

        data = coverage(get_tools().retriever.store)
        out = RESULTS_DIR / f"uppsala-coverage-{datetime.now():%Y%m%d}.json"  # noqa: DTZ005
        out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(data["plans"], ensure_ascii=False, indent=1)[:1500], "\n->", out)
    else:
        modes_result = _read(args.modes or _latest("uppsala-modes-*[0-9].json"))
        if modes_result is None:
            raise SystemExit("no uppsala-modes-*.json: run `modes` first")
        findings = json.loads(FINDINGS_PATH.read_text(encoding="utf-8")) if FINDINGS_PATH.exists() else []
        by_variant = rows_by_variant(sorted(RESULTS_DIR.glob("uppsala-modes-*.json")))
        study = build_summary(cases, modes_result, _read(args.single or _latest("uppsala-modes-*-single.json")),
                              _read(args.pins), _read(args.coverage or _latest("uppsala-coverage-*.json")),
                              findings, args.spent,
                              formats=format_comparison(by_variant) if len(by_variant) > 1 else None,
                              locate=_read(args.locate))
        STUDY_PATH.write_text(json.dumps(study, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"-> {STUDY_PATH} ({STUDY_PATH.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
