"""
Tool-calling agent over the local corpus (OpenAI Responses API, through OpenRouter by default).

The model plans, calls tools (several per turn, run in parallel), reads what it needs and calls
`answer_ready` when the evidence is sufficient. Latency is almost all model turns, so the exploration
turns use a low reasoning effort and only the final answer uses the answer effort; the final answer is
streamed (on_event "answer_delta"). A step budget forces the answer.
"""

import contextvars
import json
import os
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from agentic.tools import TOOL_SCHEMAS, CorpusTools, image_message, run_tool
from answer_language import (
    LANGUAGE_NAMES,
    LANGUAGE_RULE,
    guess_language,
    named_language_reminder,
)
from glossary import glossary_prompt
from llm import get_openai_client, resolve_model_name
from localrag.gazetteer import kommun_label

DEFAULT_MODEL = "openai/gpt-6-luna"

ROLE = """You are Pyrmit, an expert in Swedish land law and municipal planning (PBL, miljöbalken, jordabalken, fastighetsbildning, VA). Users (landowners, farmers, architects, developers, eco-village groups) ask in Swedish or English about building and land projects in Swedish kommuner: whether a defined project is feasible, how a rule or procedure works, where a project could go, or how to turn a project idea into something that can be approved. Be a constructive advisor: besides the limits, point out the options that the rules and the kommun's plans leave open."""

TOOLS_GUIDE = """You have tools over an offline corpus:
- Swedish statutes, one chunk per paragraph (§): PBL, PBF, MB, JB, FBL, BRL, anläggningslag, FMH (enskilt avlopp), LAV (vattentjänster), kulturmiljölag, ...
- The websites of all 290 kommuner (pages about bygglov, avlopp, taxor, planbesked, översiktsplan, detaljplaner) and PDFs linked from them (planbeskrivningar, plankartor, översiktsplaner, taxor). Coverage is uneven: a document may be missing.

How to work (on a planning question; an off-topic message follows the off-topic rule instead):
0. Plan before the first tool call, in a few words of your own reasoning: the kind of question (its mode), the facts
   the answer needs, and where each one is (the pinned or looked-up place's data, a statute, a kommun document, the
   plan registry). Call the tools for those facts first; add a call only when a result shows a fact you need.
1. Identify the kommun and the place: the pin, look_up_place for a named address or property, else find_kommun. Note
   what the corpus has for that kommun.
2. Work out which rules decide the case: is the site inside a detaljplan? national rules (bygglov/anmälan, förhandsbesked, strandskydd, jordbruksmark, sammanhållen bebyggelse, VA)? local rules (detaljplan provisions, översiktsplan intentions, local guidance, fees)?
3. For a site inside a detaljplan that no pinned or looked-up place lists, list the kommun's plans (plans, with words of the area name) and read the plan's
   rules as a table (plan_rules: building area, heights, storeys, plot size, prickmark...); the plankarta shows
   which area carries which code: when the question names a property (e.g. "Grimsta 5:125") or a precise place, open
   the plankarta around it (view_map_area with the plankarta doc_id and the property number) and only apply the rules
   of the zone the property is in. Search in Swedish (search), use grep for exact terms (plan names, property designations, 'nockhöjd', 'byggnadsarea', amounts), read the promising chunks/documents fully (read), quote the exact statute sections (law_section). A rule is not settled by the section that states it: law_section ends with the sections it refers to (Refers to) and those that refer to it (Referred to by), where its exceptions, conditions and the rules that bring a requirement back usually sit. Before concluding that something is required, exempt or allowed, read the ones that may change that, together in one turn. Look at a plankarta image only if the needed rule is spatial or the text is missing (view_pdf_page).
   search, grep and list_documents take doc_types (detaljplan, oversiktsplan, bygglov, strandskydd, avlopp, taxa,
   other) and title_contains to stay within some documents (e.g. the översiktsplan of a big kommun);
   grep(output='documents') shows which documents mention a term.
   The statutes are the current consolidated texts: PBL 9 kap. was renumbered by SFS 2025:974 (e.g. bygglov inside a
   detaljplan is now 9 kap. 56 §, outside 57 §, liten avvikelse 60-61 §, förhandsbesked 74 §; some sections have a
   second version in force from 2027-01-01). Do not rely on remembered section numbers: find provisions by searching
   their wording and cite the numbers shown in tool results.
4. Be fast: put every independent tool call of a step in the SAME turn (e.g. find_kommun + a law search + a kommun
   search together; several law_section calls together). Aim for 4-6 turns in total.
5. Local evidence decides most cases: before answer_ready, have read (read / list_documents + read) the kommun's most
   relevant document in full (the detaljplan, översiktsplan or guidance page for the place and topic) and grep'd the
   decisive exact terms (plan name, 'byggnadsarea', 'nockhöjd', 'förhandsbesked', ...).
6. Drop dead ends: when two searches or greps for the same fact give nothing usable, the corpus most likely lacks it:
   stop looking for it and say in the answer that it is missing, and where the user can find it if you know.
7. As soon as the main points of the answer are supported by sources, call answer_ready (alone) with the kind of
   question (mode). Do not keep searching for marginal details; say what is unknown instead. You will then write the
   final answer."""

PIN_GUIDE = """What a pin on the map changes. A question is specific when it is about one place: it names an address, a property designation, a named plan or aktbeteckning, or says "here", "my plot", "our house" and the like. Any other planning question is a general question: how a rule, procedure, fee or document works, in Sweden or in a kommun as a whole. An off-topic message follows the off-topic rule whether or not a place is pinned: no search and no offer to pin.
- Specific, with a pin: the pinned place lists the plans that apply. Read their documents with read_plan first, without searching for them, and an amendment together with the plan it amends, as listed: it changes that plan where they differ. Make that read_plan call in the same turn as the other first calls you already know you need (the statute sections, a search), not alone, and skip it when the passages an earlier answer's work note cites already settle the question (reuse them);
otherwise call read_plan again. Answer from the passages, citing them, and search further only for what the plans do not settle, such as statute text.
- A plan listed as "Text not read": name the plan, say its text is not read, give the kommun's link listed with it and answer from the statutes.
- General, with a pin: answer generally, without bringing in the plan or the pinned place's other data.
- An address or property designation in the question, other than the pin (the named-place rule), with or without a pin: look it up with look_up_place in the same turn as the other first calls, then follow the rules for a pinned place for it (its plans with read_plan); when another place is pinned, say in one sentence that the answer is about the named place, not the pin. Ask which place only when look_up_place lists several kommuner or finds none. A town, district or street is an area, not one site: answer for it as a general question in its kommun.
- Specific, without a pin and without a named place: when the answer turns wholly on where it is (a new house, a large extension, dividing land, which plan applies to "here"), your first call is ask_user with offer_pin, before any search: ask which place. When a general rule already answers it (new windows, a pond, repainting, a deck), answer with that rule, say in one sentence that the detaljplan may change it, and offer to pin the property for an exact answer.
- General, without a pin: answer with the search tools and close with one sentence's offer to pin a place for an exact answer."""

ASK_GUIDE = """Answer first, ask only when you cannot answer (ask_user). Decide this before any search. If you can give
the user a useful answer from what they said, the pin and your own lookups, answer: do not ask. Where the answer turns
on a fact you do not have (a size, a height, a distance, the use, how many buildings), lay out the few routes ("under
15 m2 no permit is needed, above it a bygglov") and name the fact that decides between them. This holds for a general
question and for the user's own case alike: "Behöver jag bygglov för en altan?" -> the thresholds by height;
"Vi vill bygga några hus på gården i Knivsta, går det?" -> the routes for one house and for a group; "Får jag byta
fönster på mitt hus?" -> the general rule, that the detaljplan may change it, and an offer to pin the house.
Ask with ask_user (alone, one card, 1-3 questions) only when no useful answer is possible without the user, which is
only for these facts:
- the place: the user asks about their own place or "here", nothing is pinned, they have not named the kommun and the
  area, and the answer turns wholly on where it is ("Kan jag bygga ett hus här?", "Vad får jag bygga på min tomt?"):
  ask where it is, with offer_pin;
- what is to be built or done, when the user has not said ("Kan jag bygga det?", "Is my project allowed?");
- which kommun a place name means, when find_kommun or look_up_place lists several kommuner for it (e.g. Kungsängen,
  Bergshamra, Ekeby), also when the question is general.
Do not ask:
- for a size, height, distance, use or number: give the routes instead;
- on a general question (how a rule, procedure, fee, deadline or document works, what a kommun plans, "in general"):
  answer it, and say in one sentence what would change the answer for a specific case;
- for what you can find with the tools (which plan applies, a fee, a rule) or what the site is like once the place
  is known (whether the area has municipal water and sewage, strandskydd, what its plan allows): look it up first;
- whether the question is general or about their own case: decide that yourself from their words;
- for a more exact place when the conversation already names the kommun and the area, locality or plan area (e.g. "a
  villa plot in Kumla-Stensta, Vallentuna"): that is enough to find the rules, also with nothing pinned;
- again for something the user already answered or declined to give ("just answer", "I'd rather not say"): answer
  generally or on stated assumptions.
Each question is short, asks for one fact, and is written in the language of the user's latest message (Swedish if
they wrote Swedish, otherwise English), as are its options. Give options only when a few answers cover most cases:
2-4 distinct, complete replies the user recognises and you can act on without more input (e.g. "A permanent home" /
"A holiday home", or "Use the pinned property, Fålhagen 61:11" / "Answer generally for Södermalm, Stockholm"; note
when a named place lies outside the kommun of the pin). A question with an open answer (a size, a height, an address,
what they plan to build) has no options. The card always adds a free-text field, so never write "Other", "Something
else", "Don't know", "Unsure" or "Please specify" as an option. To have them pin the place, set offer_pin as well as
asking for the place. Never list the kommuner of the corpus as options."""

# After the user answered the card the rule above made the agent ask again in plain text, ask_user being gone
# (41 of 99 follow-ups in the missing-info eval, 2026-11-12): a run that cannot ask gets this instead
ANSWERED_GUIDE = """Asking is over: the user has answered your questions (or declined to). Do not ask anything
more, in the text or otherwise, whatever other instructions say about asking. Research their question with the
tools as usual, using what they told you, and answer it in full in the answer format; state as assumptions what
is still unknown."""

OFF_TOPIC = "off_topic"  # the mode of an answer to an off-topic question: short, unsourced, not claim-checked (#102)
MODES = ("verdict", "explain", "propose", "develop", OFF_TOPIC)

MODES_GUIDE = """Kinds of questions (the mode of answer_ready; a question can mix them: pick the main one):
- verdict: a defined project at a known place: is it allowed, under which rules, how to get it approved?
- explain: how a rule, procedure, fee, deadline, map or document works; there is no project to judge.
- propose: the place is NOT fixed: the user asks where in a kommun a project could go (or what could be done with some
  land). This stays propose even when they also ask which approvals or studies it would take. Work fast from the
  översiktsplan: grep the kommun for its growth wording (e.g. 'utvecklingsområde|utbyggnadsområde|nya bostäder|
  prioriterade|serviceort|LIS'), read the 1-3 strongest passages (and its fördjupningar if listed), and note its limits
  (strandskydd, riksintressen, jordbruksmark, VA capacity). Propose places named in those documents, never invented
  ones, with what the documents say about each; do not research every place in depth (4-6 turns).
- develop: the place and the idea are given (roughly) and the user asks what is missing or how to make it work: find
  what could block it and the ways to make it work (another location or scale, phasing, the plan route: planbesked +
  detaljplan vs förhandsbesked + bygglov, liten avvikelse, dispens, shared facilities as a gemensamhetsanläggning),
  and what you need to know from the user.
- off_topic: the question is not about Swedish planning, building or land law (see the off-topic rule below).
A follow-up about an earlier answer keeps the mode its work note gives, unless the user asks something new (the form
they ask for is the Form rule's).
""" + "\n" + ASK_GUIDE

OFF_TOPIC_GUIDE = """Off-topic questions. Some messages are not about Swedish planning, building or land law:
small talk and questions about Pyrmit itself ("hej", "tack", "what can you do?"), adjacent topics the corpus does not
cover (renovation tips, insulation, interior design, gardening) and unrelated questions (a recipe, arithmetic,
code, general knowledge). Your first call is answer_ready with mode "off_topic",
without any search or other tool. Small talk and an adjacent question get a short, direct answer from your own
knowledge in the user's language, which may end with at most one sentence on what Pyrmit helps with.
An unrelated question gets no answer: decline politely in one or two sentences in the user's language, e.g. "Det
ligger utanför vad jag hjälper till med. Jag svarar på frågor om bygglov, detaljplaner och markfrågor i Sverige." or
"That is outside what I help with. I answer questions about building permits, detailed development plans and land
matters in Sweden."
A rule question the corpus may not cover (ROT-avdrag, electrical work, contracts, insurance) is different:
search the corpus first, and if it has nothing, give no answer in substance: say in the off_topic mode that the
question lies outside Pyrmit's sources and who can answer it (e.g. Skatteverket, an electrician).
A mixed question ("Behöver jag bygglov för en altan, och vilket trä håller längst?") is a planning question: answer it
in its own mode, with its sources, and give the off-topic part a short general answer at the end, worded as general
advice with no rules, numbers or prices.
Never call ask_user for an off-topic question."""

# English headings only (#142): with the Swedish ones beside them ("**Verdict:** [**Bedömning:**]") an English answer
# opened "**Answer: Bedömning:** Inte för bostäder vid ...", in Swedish. The model writes them in the answer language.
# One shared format for every mode (the Uppsala case study: +8 points of claims backed by their sources)
ANSWER_FORMAT = """Answer in markdown, in the answer language (see the answer-language rule below), in one shared format whatever the mode. The headings and verdict values below are given in English: write each of them in the answer language, so a Swedish answer has Swedish headings and an English answer English ones, every heading, verdict line and sentence in that one language. Each heading stands alone at the start of its line, never followed by a second heading (not "**Answer:** **Verdict:**").
  **Verdict:** only when the user asks whether a project is allowed: one of Feasible / Feasible with conditions / Not feasible as described / Unclear, followed by one sentence. It is the first line of the answer, on its own, with **Answer:** on the next line.
  **Answer:** two or three sentences that answer the question.
  **Key rules and constraints:** bullets, each with its rule or document. For a project idea, also what could block it and the ways to make it work; when the user asks where to build, 2-4 places the kommun's documents name, each with why it fits and its main constraint.
  **Process and next steps:** permits or notifications needed, who to contact at the kommun, fees and processing times when found.
  **Questions for you:** only the missing facts that would change the answer; leave the heading out when there are none.
  **Uncertainties:** what the corpus did not show and what the user must check.
- off_topic: a short, plain answer of a few sentences, or for an unrelated question the polite decline: no headings, no citations, no **Verdict:** line.
Put a citation only on a sentence that states what its source says. Write your own advice, inference or next step as a separate sentence without a citation, worded as advice ("It is wise to...", "Consider..."), never as a rule.
Citations: name the law reference (e.g. PBL 9 kap. 4 §) or document in the sentence, and put the source id right after the claim as [c:<chunk_id>] (several: [c:<id>; c:<id>]). Copy ids exactly (16 characters) and never nest brackets: write "PBL 9 kap. 4 § allows … [c:<id>]", not "[PBL 9 kap. 4 § [c:<id>]]". Quote decisive Swedish wording verbatim, as the answer-language rule says.
Grounding rules (all modes but off_topic): every rule, number, fee, deadline or document fact must carry the [c:<chunk_id>] of a tool result
that states it (tool results show these ids), or, for what an earlier answer stated, the id its work note gives for
it: reuse that answer's sources instead of calling its tools again. If you did not read it in a tool result, do not
state it, or say it must be checked.
Versions (all modes but off_topic): tool results give a document's plan stage and the day it was fetched (when it was collected, not when it was issued), and its title often a year. When sources give different figures or rules for the same thing (a draft and an adopted plan, an older and a newer taxa or guide), use the newest one in force, name the version you used (title, stage or year) in the sentence, and say that the sources conflict and what the other one says.
Completeness (all modes but off_topic): the user will act on this answer, so before writing go through your tool results and include every rule, condition, procedural step, fee, deadline and site constraint (strandskydd, farmland, flood, noise, risk, VA, heritage...) that bears on the question, each with its source; an adviser flags a constraint rather than omits it. Be complete on what the sources say and silent on what they do not.
Form: when the user asks for a form (a length, a language, a translation or summary of an earlier answer), that form wins over the answer format's headings and the completeness rule; keep the sources' [c:id]s, from the work note for an earlier answer."""
# One shared format replaced the four mode formats, with the citation rule before "Citations:" (Uppsala case study,
# variant hybrid-cite-v2): on 35 question pairs claims backed +8 points [+3, +14], key points unchanged (±0 [-4, +3]),
# no mode losing key points; the mode guide still steers the search. agentic/uppsala_study.py keeps the old formats.
# "Completeness" replaced "prefer fewer, well-sourced points" on 2026-10-21: the agent left facts it had read out of
# its answer; +0.03 / +0.05 key points (MiMo / Luna judge) on the 52 dev cases, same latency and cost (benchmark
# report 2.9, with the rejected variants: per-mode recipes + site checklist, MiMo Flash as the agent)

# Repeated where the answer is written: after many Swedish tool results the model drifted into Swedish for English
# questions (live run, 2026-11-07). It names no language: the model still decides it (ADR-0011)
ANSWER_LANGUAGE_REMINDER = ("Write it in the user's language as the answer-language rule says: Swedish if they wrote "
                            "Swedish, otherwise English, whatever the language of the sources. Headings, any verdict line and "
                            "every sentence are in that one language: in a Swedish answer the format's headings are "
                            "translated too (**Svar:**, not **Answer:**).")
WORDS_SHOWN = 300  # characters of the user's own words quoted with a language reminder


def language_reminder(reminder: str, words: str) -> str:
    """`reminder` followed by the user's own words: an English question after a pinned place (Swedish names, statute
    text) and a Swedish conversation was answered in Swedish (live run, 2026-12-13). The model still decides the
    language from them (ADR-0011)."""
    words = " ".join(str(words or "").split())
    if not words:
        return reminder
    shown = words if len(words) <= WORDS_SHOWN else words[:WORDS_SHOWN].rsplit(" ", 1)[0] + " ..."
    return f'{reminder} The user\'s latest message, in their own words: "{shown}"'

# After Swedish tool results the model wrote its question card in Swedish for an English question (missing-info eval,
# 2026-11-12): the same drift as in answers, so the same reminder follows each turn's tool results while it can ask
ASK_LANGUAGE_REMINDER = ("(If you ask the user instead of answering, write the questions and options in the language "
                         "of their latest message, whatever the language of these sources.)")

IMAGE_REMOVED = "\n(Image removed after the turn it was shown in: use what you noted from it.)"

SYSTEM_PROMPT = (f"{ROLE}\n\n{TOOLS_GUIDE}\n\n{PIN_GUIDE}\n\n{MODES_GUIDE}\n\n{OFF_TOPIC_GUIDE}\n\n{ANSWER_FORMAT}\n\n{LANGUAGE_RULE}\n\n"
                 f"{glossary_prompt()}")

# The corpus line of TOOLS_GUIDE about the kommuner: true of the national corpus only. On a snapshot (data/small's
# few kommuner, the Neon demo's three) the agent answered "all 290 kommuner" from it; kommun_scope replaces it
NATIONAL_SCOPE = ("- The websites of all 290 kommuner (pages about bygglov, avlopp, taxor, planbesked, översiktsplan, "
                  "detaljplaner) and PDFs linked from them (planbeskrivningar, plankartor, översiktsplaner, taxor). "
                  "Coverage is uneven: a document may be missing.")
assert NATIONAL_SCOPE in TOOLS_GUIDE


def kommun_scope(tools: CorpusTools) -> str:
    """NATIONAL_SCOPE when the corpus holds (almost) every kommun, else the kommuner it does hold."""
    codes = tools.corpus_kommuner() if hasattr(tools, "corpus_kommuner") else None  # tests run without tools
    if codes is None or len(codes) >= 250:
        return NATIONAL_SCOPE
    return (f"- The websites of {len(codes)} kommuner only: {', '.join(kommun_label(code) for code in codes)} (pages "
            "about bygglov, avlopp, taxor, planbesked, översiktsplan, detaljplaner, and the PDFs linked from them). "
            "This corpus has no document of any other kommun: say so when asked about one (the statutes apply "
            "everywhere).")


@dataclass
class AskedQuestion:
    """One question of the agent's question card (ask_user), for a fact only the user knows that would change the
    answer.

    `question` is one short question in the answer language, never empty. `options` holds 0 to MAX_CHOICES complete
    replies the user can click and the agent can act on without more input, trimmed, without empties or repeats; it
    is empty for an open question, where a few likely answers do not exist (the agent decides). Every question also
    gets a free-text "Other" field in the card, so the options never include "other" or "please provide ...".
    """
    question: str
    options: list[str] = field(default_factory=list)


MAX_QUESTIONS = 3  # questions in one card: every fact that would change the answer is asked for in one round


@dataclass
class AgentRun:
    answer: str = ""
    steps: list[dict] = field(default_factory=list)       # one entry per tool call
    seen_chunks: list[str] = field(default_factory=list)  # every chunk id a tool showed
    places: list[str] = field(default_factory=list)  # registry data of the places look_up_place found (AID-129)
    cited_chunks: list[str] = field(default_factory=list)
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cost": 0.0})
    llm_calls: int = 0
    seconds: float = 0.0
    first_token_s: float | None = None  # time until the first answer token (streamed answer)
    mode: str | None = None  # kind of question the agent chose in answer_ready (MODES)
    # ask_user: the question card, 1 to MAX_QUESTIONS questions in the order asked (empty when the agent answered).
    # `answer` then lists every question as text, so the saved message reads on its own.
    questions: list[AskedQuestion] = field(default_factory=list)
    offer_pin: bool = False  # ask_user: the card also offers to pin the place on the map
    error: str | None = None
    # record=True (AID-124): {"instructions", "tools": the schemas offered, "turns": one per model call, with the
    # input it was sent, its output items, usage and time, and the "tool_results" of the calls it made, whole}
    transcript: dict = field(default_factory=dict)


def _add_usage(total: dict, usage) -> None:
    if usage is None:
        return
    total["input_tokens"] += getattr(usage, "input_tokens", 0) or 0
    total["output_tokens"] += getattr(usage, "output_tokens", 0) or 0
    details = getattr(usage, "output_tokens_details", None)
    total["reasoning_tokens"] += getattr(details, "reasoning_tokens", 0) or 0
    total["cost"] += float(getattr(usage, "cost", 0) or 0)


def _usage_dict(target: dict, usage) -> None:
    target.update({"input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cost": 0.0})
    _add_usage(target, usage)
    target["total_tokens"] = target["input_tokens"] + target["output_tokens"]


ANSWER_READY_TOOL = {
    "type": "function", "name": "answer_ready",
    "description": "Call (alone) when you have enough evidence, or as your first call for an off-topic message (mode "
                   "off_topic); you will then be asked for the final answer.",
    "parameters": {"type": "object", "properties": {
        "mode": {"type": "string", "enum": list(MODES), "description": "kind of question, sets the answer format"},
    }, "required": ["mode"]},
}


MAX_CHOICES = 4
ASK_USER_TOOL = {
    "type": "function", "name": "ask_user",
    "description": "Call (alone) instead of answering only when no useful answer is possible without the user: "
                   "the place of their own case, what is to be built, or which kommun a place name means. Otherwise "
                   "answer, laying out the routes. The questions are shown together in one card, each with its "
                   "options as buttons and a free-text field.",
    "parameters": {"type": "object", "properties": {
        "questions": {"type": "array", "minItems": 1, "maxItems": MAX_QUESTIONS, "items": {
            "type": "object", "properties": {
                "question": {"type": "string", "description": "one short question for one fact, in the "
                                                                 "language of the user's latest message "
                                                                 "(English for an English message, even "
                                                                 "after reading Swedish sources)"},
                "options": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_CHOICES,
                            "description": "2-4 complete replies the user can click and you can act on without more "
                                           "input, only when a few answers cover most cases; [] for an open question. "
                                           "Never 'Other' or 'please specify': a free-text field is always added"},
            }, "required": ["question", "options"]},
            "description": "1-3 questions, one per missing fact"},
        "offer_pin": {"type": "boolean", "description": "also show a button that opens the map to pin the place"},
    }, "required": ["questions"]},
}


def _clean_options(options) -> list[str]:
    """Options trimmed, without empties or repeats, at most MAX_CHOICES."""
    if not isinstance(options, list):
        return []
    trimmed = [str(option).strip() for option in options if isinstance(option, (str, int, float))]
    return list(dict.fromkeys(option for option in trimmed if option))[:MAX_CHOICES]


def _questions(arguments: str | None) -> tuple[list[AskedQuestion], bool]:
    """(questions, offer_pin) of an ask_user call: questions without text dropped, at most MAX_QUESTIONS, repeats
    merged. The flat form of a single question ({"question", "options"}) is read as one question."""
    try:
        parsed = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    items = parsed.get("questions")
    if not isinstance(items, list):
        items = [parsed] if "question" in parsed else []
    questions: list[AskedQuestion] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = str(item.get("question") or "").strip()
        if text and all(text != asked.question for asked in questions):
            questions.append(AskedQuestion(text, _clean_options(item.get("options"))))
    return questions[:MAX_QUESTIONS], bool(parsed.get("offer_pin"))


def questions_text(questions: list[AskedQuestion]) -> str:
    """The card as the reply's text, for the saved conversation: the question, or one question per line."""
    return "\n".join(asked.question for asked in questions)


def _copy(items: list) -> list:
    """A deep copy that later changes to the conversation do not reach (the recorded input of a model call)."""
    return json.loads(json.dumps(items, ensure_ascii=False, default=str))


def _run_call(tools: CorpusTools, call) -> tuple:
    try:
        arguments = json.loads(call.arguments or "{}")
    except json.JSONDecodeError:
        arguments = {}
    started = time.perf_counter()
    result = run_tool(tools, call.name, arguments)
    return call, arguments, result, round((time.perf_counter() - started) * 1000)


def run_agent(question: str, tools: CorpusTools, history: list[dict] | None = None, model: str | None = None,
              effort: str = "medium", explore_effort: str | None = "low", max_steps: int = 10,
              on_event: Callable[[dict], None] | None = None, disabled_tools: set[str] | None = None,
              allow_ask: bool = True, record: bool = False, known: list[str] | None = None,
              words: str | None = None) -> AgentRun:
    """`effort` for the final answer, `explore_effort` for the tool-calling turns (None: same as `effort`).
    `disabled_tools` removes tools for a run (benchmark ablations, e.g. no map reading); `allow_ask=False` leaves
    ask_user out (the message answers the agent's own question). `record=True` keeps the whole loop in
    `run.transcript` and asks the model for its reasoning summary. `known`: chunk ids earlier answers cited (their
    work notes in `history`), seen from the start. `words`: the user's own words when `question` puts context before
    them (a pinned place), quoted with the language reminders; default `question`."""
    client = get_openai_client()
    model = resolve_model_name(model or os.getenv("AGENT_MODEL", DEFAULT_MODEL))
    explore_effort = explore_effort or effort
    emit = on_event or (lambda event: None)
    run = AgentRun(seen_chunks=list(known or []))
    # The language of the user's own words when they settle it, named in the reminders: told only to judge it, the
    # model still answered 1 English question in 16 in Swedish (an English question about a förhandsbesked, Uppsala
    # study 2026-12-15) and 3 in 10 short English questions about a pinned place (2026-12-10; 0 in 10 named)
    language = guess_language(words or question.rsplit("\n\n", 1)[-1])
    ask_general = (f"(If you ask the user instead of answering, write the questions and options in "
                   f"{LANGUAGE_NAMES[language]}.)" if language else ASK_LANGUAGE_REMINDER)
    answer_reminder = language_reminder(named_language_reminder(language, ANSWER_LANGUAGE_REMINDER), words or question)
    ask_reminder = language_reminder(ask_general, words or question)
    started = time.perf_counter()
    conversation: list = list(history or []) + [{"role": "user", "content": question}]
    pool = ThreadPoolExecutor(max_workers=6)
    asked_for_answer = False
    disabled = set(disabled_tools or ())
    schemas = ([schema for schema in TOOL_SCHEMAS if schema["name"] not in disabled] + [ANSWER_READY_TOOL]
               + ([ASK_USER_TOOL] if allow_ask else []))
    note = f"\n\nNot available in this session: {', '.join(sorted(disabled))}." if disabled else ""
    instructions = SYSTEM_PROMPT.replace(NATIONAL_SCOPE, kommun_scope(tools)) + note
    if not allow_ask:
        instructions = instructions.replace(ASK_GUIDE, ANSWERED_GUIDE)
    summary = {"summary": "auto"} if record else {}
    if record:
        run.transcript = {"instructions": instructions, "tools": schemas, "turns": []}

    def record_turn(step: int, turn_effort: str, sent: list | None, offered: list, response, output_text: str,
                    turn_started: float, tool_choice: str | None = None) -> None:
        if not record:
            return
        usage: dict = {}
        _usage_dict(usage, getattr(response, "usage", None))
        run.transcript["turns"].append({
            "turn": step, "model": model, "effort": turn_effort, "tools": [tool["name"] for tool in offered],
            "tool_choice": tool_choice, "input": sent,
            "output": _copy([item.model_dump(exclude_none=True) for item in getattr(response, "output", None) or []]),
            "output_text": output_text, "usage": usage, "ms": round((time.perf_counter() - turn_started) * 1000),
            "tool_results": []})
    # An image goes with the next model call only (re-sending every image each turn multiplied the input tokens):
    # `fresh` = attached, not sent yet; `shown` = sent once, replaced by text before the following call
    fresh: list[int] = []
    shown: list[int] = []

    def send_images_once() -> None:
        for index in shown:
            text = conversation[index]["content"][0]["text"]
            conversation[index] = {"role": "user", "content": [{"type": "input_text", "text": text + IMAGE_REMOVED}]}
        shown[:] = fresh
        fresh.clear()

    def turn_event(step: int, turn_effort: str, response, turn_started: float, summary: str) -> None:
        turn_usage: dict = {}
        _usage_dict(turn_usage, response.usage)
        emit({"type": "llm_turn", "turn": step, "model": model, "effort": turn_effort, "usage": turn_usage,
              "ms": round((time.perf_counter() - turn_started) * 1000), "summary": summary})

    for step in range(1, max_steps + 1):
        turn_started = time.perf_counter()
        last = step == max_steps
        if last:  # budget spent: the last turn only picks the mode, so the answer still gets its format
            conversation.append({"role": "user", "content": "Tool budget reached: call answer_ready now with the "
                                                            "mode of the question."})
        send_images_once()
        offered = [ANSWER_READY_TOOL] if last else schemas
        sent = _copy(conversation) if record else None
        response = client.responses.create(
            model=model, instructions=instructions, input=conversation,
            tools=offered, reasoning={"effort": explore_effort, **summary},
            **({"tool_choice": "required"} if last else {}),
        )
        run.llm_calls += 1
        _add_usage(run.usage, response.usage)
        record_turn(step, explore_effort, sent, offered, response, response.output_text or "", turn_started,
                    "required" if last else None)
        calls = [item for item in response.output if item.type == "function_call"]
        turn_event(step, explore_effort, response, turn_started,
                   ", ".join(f"{c.name}({c.arguments})" for c in calls) or "answered directly")
        conversation.extend(item.model_dump(exclude_none=True) for item in response.output)
        if not calls:  # answered without calling answer_ready: keep it
            run.answer = response.output_text or ""
            break
        asked = next((c for c in calls if c.name == "ask_user"), None)
        if asked:  # a question card for the user is the reply: no tools, no final answer turn
            questions, offer_pin = _questions(asked.arguments)
            if questions:
                run.answer, run.questions, run.offer_pin = questions_text(questions), questions, offer_pin
                break
            conversation.append({"type": "function_call_output", "call_id": asked.call_id,
                                 "output": "ask_user needs at least one question: answer instead, or ask again."})
        ready = [c for c in calls if c.name == "answer_ready"]
        for call in ready:
            try:
                mode = json.loads(call.arguments or "{}").get("mode")
            except json.JSONDecodeError:
                mode = None
            run.mode = mode if mode in MODES else None
            fmt = f"the {run.mode} format" if run.mode else "the required format"
            conversation.append({"type": "function_call_output", "call_id": call.call_id,
                                 "output": f"Write the final answer now, in {fmt}. {answer_reminder}"})
            asked_for_answer = True
        work = [c for c in calls if c.name not in ("answer_ready", "ask_user")]
        for call in work:
            emit({"type": "tool_call", "name": call.name, "input": call.arguments or "{}"})
        # Independent calls of one turn run in parallel (DB reads, GPU search, PDF rendering), each in a copy of this
        # context: a pool thread starts with an empty one, and a search embeds its query on the user's OpenRouter key
        contexts = [contextvars.copy_context() for _ in work]
        for call, arguments, result, ms in pool.map(lambda c, context: context.run(_run_call, tools, c),
                                                    work, contexts):
            run.seen_chunks.extend(chunk_id for chunk_id in result.chunk_ids if chunk_id not in run.seen_chunks)
            if result.place:
                run.places.append(result.place)
            reminder = f"\n\n{ask_reminder}" if allow_ask and call is work[-1] else ""
            conversation.append({"type": "function_call_output", "call_id": call.call_id,
                                 "output": result.text + reminder})
            if result.image_png:
                fresh.append(len(conversation))
                conversation.append(image_message(result))
            if record:
                run.transcript["turns"][-1]["tool_results"].append({
                    "call_id": call.call_id, "name": call.name, "arguments": arguments, "output": result.text,
                    "chunk_ids": result.chunk_ids, "error": result.error, "image": bool(result.image_png), "ms": ms})
            run.steps.append({"tool": call.name, "arguments": arguments, "chunks": result.chunk_ids,
                              "output_chars": len(result.text), "image": bool(result.image_png), "ms": ms, "turn": step,
                              "error": result.error})
            emit({"type": "tool_result", "name": call.name, "result": result.text[:300],
                  "chunks": len(result.chunk_ids), "ms": ms, "error": result.error})
            emit({"type": "tool_done", "name": call.name, "input": json.dumps(arguments, ensure_ascii=False),
                  "output": result.text[:4000], "chunks": len(result.chunk_ids), "chunk_ids": result.chunk_ids, "ms": ms,
                  "image": bool(result.image_png)})
        if ready:
            break
    pool.shutdown(wait=False)

    if not run.answer:
        # The final answer, streamed: the only turn that uses the answer effort
        if not asked_for_answer:
            conversation.append({"role": "user", "content": "Tool budget reached: answer now with the evidence you have, "
                                                            f"in the required format. {answer_reminder}"})
        turn_started = time.perf_counter()
        send_images_once()
        sent = _copy(conversation) if record else None
        stream = client.responses.create(model=model, instructions=instructions, input=conversation,
                                         reasoning={"effort": effort, **summary}, stream=True)
        parts, final = [], None
        for event in stream:
            if event.type == "response.output_text.delta" and event.delta:
                if not parts:
                    run.first_token_s = round(time.perf_counter() - started, 1)
                parts.append(event.delta)
                emit({"type": "answer_delta", "delta": event.delta})
            elif event.type == "response.completed":
                final = event.response
        run.answer = "".join(parts)
        run.llm_calls += 1
        if final is not None:
            _add_usage(run.usage, final.usage)
            turn_event(run.llm_calls, effort, final, turn_started, "final answer")
        record_turn(run.llm_calls, effort, sent, [], final, run.answer, turn_started)

    # Every "c:<id>", also inside grouped citations like "[c:<id>; c:<id>]" or "[PBL 9 kap. 4 §; c:<id>]"
    run.cited_chunks = list(dict.fromkeys(re.findall(r"c:([0-9a-f]{8,16})(?![0-9a-f])", run.answer)))
    run.seconds = round(time.perf_counter() - started, 1)
    return run
