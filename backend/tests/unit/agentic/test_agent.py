"""agentic.agent: the agent reads a pinned plan, what its instructions say about a pin, and the answer language it is
told to follow. A fake model: no real services (PCR-0011)."""

import json
from types import SimpleNamespace

import pytest

from agentic import agent
from agentic.tools import CorpusTools, _MemoryCorpus
from answer_language import LANGUAGE_RULE
from glossary import glossary_prompt
from tests.unit.agentic.test_agent_images import FakeCall

DESCRIPTION = "pdf:0380:description"


class ReadingClient:
    """A fake model: reads the plan, then says it is ready."""

    def __init__(self):
        self.turns = [[FakeCall(name="read_plan", arguments=json.dumps({"doc_ids": [DESCRIPTION]}), call_id="1")],
                      [FakeCall(name="answer_ready", arguments=json.dumps({"mode": "verdict"}), call_id="2")]]
        self.offered = None
        self.responses = SimpleNamespace(create=self.create)

    def create(self, input, stream=False, tools=None, **kwargs):
        usage = SimpleNamespace(input_tokens=1, output_tokens=1, output_tokens_details=None, cost=0)
        if stream:
            return iter([SimpleNamespace(type="response.output_text.delta", delta="Answer."),
                         SimpleNamespace(type="response.completed", response=SimpleNamespace(usage=usage))])
        self.offered = {tool["name"] for tool in tools}
        return SimpleNamespace(output=self.turns.pop(0), output_text="", usage=usage)


@pytest.fixture
def reading(monkeypatch):
    """A run where the fake model reads a plan of two chunks, and the client it talked to."""
    tools = CorpusTools.__new__(CorpusTools)
    tools.corpus = _MemoryCorpus([{"chunk_id": f"{index:016d}", "doc_id": DESCRIPTION, "chunk_index": index, "section": None,
                                   "text": "Text", "header": "", "title": "Planbeskrivning", "kind": "pdf",
                                   "doc_type": "detaljplan", "kommun": "Uppsala", "kommun_code": "0380", "url": None}
                                  for index in range(2)])
    client = ReadingClient()
    monkeypatch.setattr(agent, "get_openai_client", lambda: client)
    return agent.run_agent("Får vi bygga?", tools, model="test/model"), client


def test_the_model_is_offered_read_plan(reading):
    assert "read_plan" in reading[1].offered


def test_the_agents_read_plan_call_runs(reading):
    assert [step["tool"] for step in reading[0].steps] == ["read_plan"]


def test_what_the_agent_read_counts_as_seen_evidence(reading):
    """A passage read with read_plan can be cited."""
    assert len(reading[0].seen_chunks) == 2


def test_the_tool_calls_run_on_the_users_own_key(monkeypatch):
    """The tools run in a thread pool: each call keeps the request's OpenRouter key, so a search embeds its query on
    the user's key."""
    import llm

    keys, real_run_tool = [], agent.run_tool

    def run_tool(tools, name, arguments):
        keys.append(llm.openrouter_api_key())
        return real_run_tool(tools, name, arguments)

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-shared")
    monkeypatch.setattr(agent, "run_tool", run_tool)
    tools = CorpusTools.__new__(CorpusTools)
    tools.corpus = _MemoryCorpus([])
    monkeypatch.setattr(agent, "get_openai_client", lambda: ReadingClient())
    with llm.openrouter_key("sk-or-user"):
        agent.run_agent("Får vi bygga?", tools, model="test/model")
    assert keys == ["sk-or-user"]


def test_the_instructions_hold_the_guidance_on_a_pin():
    assert agent.PIN_GUIDE in agent.SYSTEM_PROMPT


@pytest.mark.parametrize("words", ["address", "property designation", "aktbeteckning", '"here"', '"my plot"'])
def test_the_instructions_say_what_counts_as_a_specific_question(words):
    """Each sign of a question about one specific place is named."""
    assert words in agent.PIN_GUIDE


@pytest.mark.parametrize("words", [
    "read_plan", "without searching", "statute",        # with a pin: read the plans first, search only for the rest
    "general question", "without bringing in",          # a general question stays general
    "offer_pin", "before any search", "offer to pin",   # without a pin: ask, or offer
    "text not read", "link", "statutes",                # a plan with no text
])
def test_the_instructions_say_what_a_pin_changes(words):
    assert words in agent.PIN_GUIDE.lower()


# --- the answer language --------------------------------------------------------------------------------------------

class AnsweringClient:
    """A fake model that answers on its first turn; keeps the instructions it was given."""

    def __init__(self):
        self.instructions = []
        self.responses = SimpleNamespace(create=self.create)

    def create(self, instructions="", stream=False, **kwargs):
        self.instructions.append(instructions)
        usage = SimpleNamespace(input_tokens=1, output_tokens=1, output_tokens_details=None, cost=0)
        return SimpleNamespace(output=[], output_text="Svar.", usage=usage)


@pytest.fixture
def instructions(monkeypatch) -> str:
    """The instructions the agent's model gets for a Swedish question."""
    client = AnsweringClient()
    monkeypatch.setattr(agent, "get_openai_client", lambda: client)
    agent.run_agent("Behöver jag bygglov för en friggebod på min tomt?", tools=None, model="test/model")
    return client.instructions[0]


def test_the_agent_is_instructed_with_the_language_rule(instructions):
    assert LANGUAGE_RULE and LANGUAGE_RULE in instructions


def test_the_agent_is_not_told_to_answer_in_english(instructions):
    assert "Answer in English" not in instructions


def test_the_agent_is_not_told_users_ask_in_english(instructions):
    assert "ask in English" not in instructions


def test_the_answer_format_lists_no_swedish_headings():
    """#142: Swedish headings beside the English ones led English answers to open in Swedish ("Answer: Bedömning:")."""
    for swedish in ("Bedömning", "Svar:", "Osäkerheter", "Genomförbart", "Frågor till dig"):
        assert swedish not in agent.ANSWER_FORMAT


def test_the_headings_are_written_in_the_answer_language():
    rules = flat(agent.ANSWER_FORMAT)
    assert "write each of them in the answer language" in rules
    assert "every heading, verdict line and sentence in that one language" in rules


def test_a_heading_is_never_followed_by_a_second_one():
    rules = flat(agent.ANSWER_FORMAT)
    assert "Each heading stands alone at the start of its line, never followed by a second heading" in rules


def test_a_verdict_line_stands_on_its_own_line():
    assert "It is the first line of the answer, on its own, with **Answer:** on the next line" in flat(
        agent.ANSWER_FORMAT)


def test_the_answer_reminder_keeps_headings_in_the_answer_language():
    assert "Headings, any verdict line and every sentence are in that one language" in agent.ANSWER_LANGUAGE_REMINDER


def test_the_agent_carries_the_glossary(instructions):
    block = glossary_prompt()
    assert block and block in instructions


def test_ask_user_asks_in_the_users_language():
    question = agent.ASK_USER_TOOL["parameters"]["properties"]["questions"]["items"]["properties"]["question"]
    description = question["description"]
    assert "in English" not in description


class ReadyClient:
    """A fake model: says it is ready on its first turn, then streams the answer; keeps the final turn's input."""

    def __init__(self):
        self.final_input = None
        self.responses = SimpleNamespace(create=self.create)

    def create(self, input, stream=False, **kwargs):
        usage = SimpleNamespace(input_tokens=1, output_tokens=1, output_tokens_details=None, cost=0)
        if stream:
            self.final_input = list(input)
            return iter([SimpleNamespace(type="response.output_text.delta", delta="Answer."),
                         SimpleNamespace(type="response.completed", response=SimpleNamespace(usage=usage))])
        ready = FakeCall(name="answer_ready", arguments=json.dumps({"mode": "verdict"}), call_id="1")
        return SimpleNamespace(output=[ready], output_text="", usage=usage)


PLACE_BLOCK = ("Pinned place: Uppsala Stora Slässbo 1:25, Stora Slässbo 22, Järlåsa. Kommun: Uppsala (0380). Utanför "
               "detaljplan. Riksintresse: Stoppområde för höga objekt (totalförsvaret), MB 3 kap. 9 §.")


def final_reminder(monkeypatch, question: str, words: str | None = None) -> str:
    client = ReadyClient()
    monkeypatch.setattr(agent, "get_openai_client", lambda: client)
    agent.run_agent(question, tools=None, model="test/model", words=words)
    return " ".join(str(item.get("output", "")) for item in client.final_input)


def test_the_final_answer_turn_names_the_language_of_the_users_own_words(monkeypatch):
    """Asked for the final answer, the model is told the language the user wrote in, not left to tell it from the
    place block before the question (3 of 10 short English questions answered in Swedish, 2026-12-10)."""
    output = final_reminder(monkeypatch, f"{PLACE_BLOCK}\n\nCan I build a guest cottage here?")
    assert "The user wrote in English: write it in English" in output


def test_an_english_question_with_swedish_terms_is_named_english(monkeypatch):
    """The Uppsala study's English question about a förhandsbesked was answered in Swedish (2026-12-15)."""
    words = "What is a förhandsbesked in Uppsala kommun, when do people usually apply for one?"
    assert "The user wrote in English" in final_reminder(monkeypatch, f"{PLACE_BLOCK}\n\n{words}", words)


def test_a_swedish_question_is_named_swedish(monkeypatch):
    assert "The user wrote in Swedish" in final_reminder(monkeypatch, "Kan jag bygga en gäststuga här på tomten?")


def test_a_reply_too_short_to_tell_keeps_the_general_language_rule(monkeypatch):
    assert agent.ANSWER_LANGUAGE_REMINDER in final_reminder(monkeypatch, "ja")


# --- off-topic questions (#102) ---------------------------------------------------------------------------------------

def flat(text: str) -> str:
    """`text` with its line breaks and runs of spaces as single spaces: the rules' wording, not their wrapping."""
    return " ".join(text.split())


OFF_TOPIC = flat(agent.OFF_TOPIC_GUIDE)

class OffTopicClient:
    """A fake model: calls answer_ready with the off_topic mode on its first turn, then writes a short answer."""

    def __init__(self):
        self.offered = None
        self.responses = SimpleNamespace(create=self.create)

    def create(self, input, stream=False, tools=None, **kwargs):
        usage = SimpleNamespace(input_tokens=1, output_tokens=1, output_tokens_details=None, cost=0)
        if stream:
            return iter([SimpleNamespace(type="response.output_text.delta", delta="Hej! Vad kan jag hjälpa dig med?"),
                         SimpleNamespace(type="response.completed", response=SimpleNamespace(usage=usage))])
        call = FakeCall(name="answer_ready", arguments=json.dumps({"mode": "off_topic"}), call_id="1")
        return SimpleNamespace(output=[call], output_text="", usage=usage)


def test_an_off_topic_answer_is_marked_off_topic(monkeypatch):
    """The agent's answer to an off-topic question carries the off_topic mode, which the chat reads."""
    monkeypatch.setattr(agent, "get_openai_client", lambda: OffTopicClient())
    run = agent.run_agent("hej", tools=None, model="test/model")
    assert (run.mode, run.answer) == ("off_topic", "Hej! Vad kan jag hjälpa dig med?")


def test_off_topic_is_a_mode_the_model_can_choose():
    assert "off_topic" in agent.ANSWER_READY_TOOL["parameters"]["properties"]["mode"]["enum"]


def test_the_instructions_hold_the_off_topic_rule():
    assert agent.OFF_TOPIC_GUIDE in agent.SYSTEM_PROMPT


@pytest.mark.parametrize("kind", ["small talk", "adjacent", "unrelated"])
def test_the_rule_names_the_three_kinds_of_off_topic_question(kind):
    assert kind in OFF_TOPIC


def test_an_off_topic_question_is_answered_without_tools():
    """Behaviour 2: answered from the model's own knowledge, its first call answer_ready with the off_topic mode."""
    assert "without any search or other tool" in OFF_TOPIC
    assert 'answer_ready with mode "off_topic"' in OFF_TOPIC


def test_an_off_topic_answer_has_no_headings_and_no_sources():
    """Its format is a short plain answer, exempt from the citation rule."""
    off_topic = agent.ANSWER_FORMAT.split("- off_topic:")[1].split("\n- ")[0]
    assert "no headings" in off_topic and "no citations" in off_topic


def test_small_talk_and_adjacent_questions_get_a_short_answer():
    """Small talk and an adjacent question are answered, and may end with one sentence on what Pyrmit helps with."""
    assert "Small talk and an adjacent question get a short, direct answer" in OFF_TOPIC
    assert "at most one sentence on what Pyrmit helps with" in OFF_TOPIC


def test_an_unrelated_question_is_declined_politely():
    """A question with no tie to planning or building (cats, a recipe) gets no answer, only a polite decline."""
    assert "An unrelated question gets no answer: decline politely" in OFF_TOPIC
    assert "Jag svarar på frågor om bygglov, detaljplaner och markfrågor i Sverige." in OFF_TOPIC


def test_a_rule_question_outside_the_corpus_gets_no_answer_in_substance():
    """ROT-avdrag, electrical work and the like: search first, then say it is outside the sources and who can answer."""
    assert "search the corpus first" in OFF_TOPIC
    assert "outside Pyrmit's sources" in OFF_TOPIC and "who can answer it" in OFF_TOPIC
    assert "no answer in substance" in OFF_TOPIC


def test_a_mixed_question_is_a_planning_answer_with_a_short_general_part():
    assert "A mixed question" in OFF_TOPIC and "short general answer at the end" in OFF_TOPIC


def test_an_off_topic_question_never_brings_a_question_card():
    assert "Never call ask_user for an off-topic question" in OFF_TOPIC


def test_an_off_topic_message_without_a_pin_is_not_told_to_search():
    """The no-pin hint and the pin rule send an off-topic message to the off-topic rule: no search, no pin offer."""
    from place.context import NO_PIN_HINT

    rule = "An off-topic message follows the off-topic rule"
    assert rule in flat(NO_PIN_HINT) and rule in flat(agent.PIN_GUIDE)


def test_the_source_rules_leave_an_off_topic_reply_out():
    """Neither the grounding nor the completeness rule asks an off-topic reply for sources."""
    rules = flat(agent.ANSWER_FORMAT)
    assert "Grounding rules (all modes but off_topic)" in rules and "Completeness (all modes but off_topic)" in rules


def test_the_way_of_working_is_for_planning_questions():
    """The tool steps (find_kommun first, read before answer_ready) are not for an off-topic message."""
    assert "on a planning question; an off-topic message follows the off-topic rule instead" in flat(agent.SYSTEM_PROMPT)


def test_buying_a_house_is_not_called_off_topic():
    """Property purchase is jordabalken, which the corpus holds: it is not an example of an off-topic topic."""
    assert "buying a house" not in OFF_TOPIC


def test_the_off_topic_part_of_a_mixed_question_states_no_rules():
    """That part is unsourced, so it is worded as general advice with no rules, numbers or prices."""
    assert "general advice with no rules, numbers or prices" in OFF_TOPIC


# --- AID-125: earlier answers' work, carried into a follow-up -------------------------------------------------------

def test_the_ids_of_earlier_answers_count_as_seen_evidence(monkeypatch):
    """Chunk ids an earlier answer cited (its work note) start the run's seen chunks, beside what it reads now."""
    monkeypatch.setattr(agent, "get_openai_client", lambda: OffTopicClient())
    run = agent.run_agent("Och på engelska?", tools=None, model="test/model", known=["e" * 16])
    assert run.seen_chunks == ["e" * 16]


def test_the_grounding_rule_accepts_the_ids_of_a_work_note():
    """The agent may cite again, from an earlier answer's work note, what that answer stated from a source."""
    assert "work note" in flat(agent.ANSWER_FORMAT)


# --- AID-126: follow a rule's exceptions and references --------------------------------------------------------------

def test_the_method_says_to_read_what_a_rule_refers_to_and_what_overrides_it():
    """Before concluding on a statute rule, the agent reads the sections law_section lists around it."""
    method = flat(agent.TOOLS_GUIDE)
    assert "Referred to by" in method and "exception" in method


# --- AID-127: sources that conflict or are outdated ------------------------------------------------------------------

def test_the_answer_format_says_how_to_weigh_versions_of_a_source():
    """Between versions the newest in force wins, the answer names the one used and says when sources conflict."""
    rules = flat(agent.ANSWER_FORMAT)
    assert "newest" in rules and "in force" in rules and "conflict" in rules


# --- AID-128: the pinned-place preamble ------------------------------------------------------------------------------

def test_the_pin_guide_reads_the_plan_in_the_first_turn_with_the_other_calls():
    """read_plan goes with the other first calls, not alone in a turn of its own."""
    assert "same turn" in flat(agent.PIN_GUIDE)


def test_the_pin_guide_skips_a_plan_an_earlier_answer_read():
    """A plan an earlier answer's work note shows as read is not read again."""
    assert "work note" in flat(agent.PIN_GUIDE)


# --- AID-129: a place the question names ------------------------------------------------------------------------------

class LookUpClient:
    """A fake model: looks up a named place, then says it is ready."""

    def __init__(self):
        self.turns = [[FakeCall(name="look_up_place", arguments=json.dumps({"query": "Kungsgatan 47"}), call_id="1")],
                      [FakeCall(name="answer_ready", arguments=json.dumps({"mode": "explain"}), call_id="2")]]
        self.responses = SimpleNamespace(create=self.create)

    def create(self, input, stream=False, tools=None, **kwargs):
        usage = SimpleNamespace(input_tokens=1, output_tokens=1, output_tokens_details=None, cost=0)
        if stream:
            return iter([SimpleNamespace(type="response.output_text.delta", delta="Answer."),
                         SimpleNamespace(type="response.completed", response=SimpleNamespace(usage=usage))])
        return SimpleNamespace(output=self.turns.pop(0), output_text="", usage=usage)


def test_the_data_of_a_place_looked_up_is_kept_with_the_run(monkeypatch):
    """What look_up_place found goes with the run, for the claim check to count as a source."""
    from agentic.tools import ToolResult

    tools = CorpusTools.__new__(CorpusTools)
    tools.corpus = _MemoryCorpus([])
    monkeypatch.setattr(CorpusTools, "look_up_place", lambda self, query: ToolResult("PLACE DATA", place="PLACE DATA"),
                        raising=False)
    monkeypatch.setattr(agent, "get_openai_client", lambda: LookUpClient())
    run = agent.run_agent("Vad gäller på Kungsgatan 47?", tools, model="test/model")
    assert run.places == ["PLACE DATA"]


def test_the_pin_guide_looks_up_a_named_place_before_asking():
    """Without a pin, a question naming an address or property gets look_up_place, not a request for a pin."""
    assert "look_up_place" in flat(agent.PIN_GUIDE)


# --- AID-130: plan before searching, drop dead ends -------------------------------------------------------------------

def test_the_method_starts_with_a_plan():
    """Before the first tool call the agent settles the mode, the facts the answer needs and where each one is."""
    guide = flat(agent.TOOLS_GUIDE)
    assert "Plan before the first tool call" in guide
    assert guide.index("Plan before the first tool call") < guide.index("Identify the kommun")


def test_the_method_drops_a_search_line_after_two_empty_results():
    """Two searches for the same fact that give nothing usable end that line: the answer says the fact is missing."""
    guide = flat(agent.TOOLS_GUIDE)
    assert "two searches" in guide and "nothing usable" in guide and "missing" in guide


def test_a_follow_up_keeps_the_mode_of_the_answer_it_refers_to():
    """The mode chosen in the plan holds; a follow-up keeps the mode its work note gives, unless it asks something new."""
    assert "keeps the mode" in flat(agent.MODES_GUIDE) and "work note" in flat(agent.MODES_GUIDE)


# --- review of the prompt (2026-12-13) ---------------------------------------------------------------------------------

def test_the_named_place_rule_is_for_an_address_or_property_not_a_town():
    """A town or district named in a general question is not looked up as one site."""
    rule = next(line for line in agent.PIN_GUIDE.splitlines() if "look_up_place" in line)
    assert "address or property designation" in rule and "place name" not in rule and "area" in rule


def test_the_plan_does_not_forbid_a_call_a_result_shows_is_needed():
    guide = flat(agent.TOOLS_GUIDE)
    assert "and no others" not in guide and "add a call only when a result shows a fact you need" in guide


def test_the_method_finds_the_place_of_a_named_address_with_look_up_place():
    assert "look_up_place for a named address or property" in flat(agent.TOOLS_GUIDE)


def test_a_requested_form_wins_over_the_answer_formats_headings():
    """"Write that in English, five sentences" keeps the mode but gets the form asked for."""
    assert "that form wins over the answer format's headings" in flat(agent.ANSWER_FORMAT)


def test_the_fetch_day_is_not_the_issue_date():
    assert "not when it was issued" in flat(agent.ANSWER_FORMAT)


def test_a_kommun_question_waits_for_the_lookup():
    """Which kommun a place name means is asked when a lookup lists several, not before any search."""
    assert "lists several kommuner" in flat(agent.ASK_GUIDE)


def test_the_plan_read_is_skipped_only_when_the_cited_passages_settle_the_question():
    assert "otherwise call read_plan again" in flat(agent.PIN_GUIDE)


def test_a_swedish_answer_translates_the_format_headings():
    assert "in a Swedish answer the format's headings are translated too" in agent.ANSWER_LANGUAGE_REMINDER


def test_the_final_answer_turn_quotes_the_users_own_words(monkeypatch):
    """Behind a pinned place (Swedish names and statute text) the reminder quotes the question as the user wrote it,
    not the context in front of it: an English question there was answered in Swedish (live run, 2026-12-13)."""
    client = ReadyClient()
    monkeypatch.setattr(agent, "get_openai_client", lambda: client)
    agent.run_agent("[Pinned place: Uppsala Norby 114:1, detaljplan ...]\n\nCan I convert the garage?", tools=None,
                    model="test/model", words="Can I convert the garage?")
    outputs = " ".join(str(item.get("output", "")) for item in client.final_input)
    assert 'in their own words: "Can I convert the garage?"' in outputs
    assert "Pinned place" not in outputs


def test_without_words_the_question_itself_is_quoted(monkeypatch):
    client = ReadyClient()
    monkeypatch.setattr(agent, "get_openai_client", lambda: client)
    agent.run_agent("Do I need a permit for a shed?", tools=None, model="test/model")
    assert any('own words: "Do I need a permit for a shed?"' in str(item.get("output", ""))
               for item in client.final_input)


def test_long_words_are_cut_at_a_word():
    words = "ord " * 200
    reminder = agent.language_reminder("Rule.", words)
    quoted = reminder.split('own words: "', 1)[1]
    assert quoted.endswith(' ..."') and len(quoted) <= agent.WORDS_SHOWN + 6
    assert agent.language_reminder("Rule.", "  ") == "Rule."
