"""Unit tests for answer_language: reading the rewrite call's LANG line, and the rule the answer prompts carry."""

import pytest

from answer_language import (
    LANGUAGE_RULE,
    REWRITE_LANGUAGE_INSTRUCTION,
    guess_language,
    named_language_reminder,
    parse_language,
    split_language,
)

REWRITE = "Do I need a building permit for a small shed on my plot?"


def test_a_swedish_lang_line_gives_swedish():
    assert parse_language(f"{REWRITE}\nLANG: sv") == "sv"


def test_an_english_lang_line_gives_english():
    assert parse_language(f"{REWRITE}\nLANG: en") == "en"


def test_the_lang_line_is_read_case_insensitively():
    assert parse_language(f"{REWRITE}\nlang: SV") == "sv"


def test_a_missing_lang_line_gives_english():
    assert parse_language(REWRITE) == "en"


def test_a_lang_line_naming_another_language_gives_english():
    assert parse_language(f"{REWRITE}\nLANG: de") == "en"


def test_an_empty_rewrite_output_gives_english():
    assert parse_language("") == "en"


def test_split_language_removes_only_the_lang_line():
    """The SV search line of the local backend's rewrite stays."""
    output = f"{REWRITE}\nSV: bygglov friggebod tomt\nLANG: sv"
    assert split_language(output) == (f"{REWRITE}\nSV: bygglov friggebod tomt", "sv")


def test_the_rewrite_instruction_asks_for_a_lang_line():
    assert "LANG:" in REWRITE_LANGUAGE_INSTRUCTION


def test_the_language_rule_asks_for_swedish_quotes_verbatim():
    assert "verbatim" in LANGUAGE_RULE


def test_a_lang_line_first_is_removed_from_the_rewrite():
    """The rewrite starts with its LANG line; the query after it is what remains."""
    assert split_language(f"LANG: sv\n{REWRITE}") == (REWRITE, "sv")


def test_the_rewrite_instruction_judges_the_users_words_not_the_translation():
    assert "never the language of your translation" in REWRITE_LANGUAGE_INSTRUCTION


def test_the_language_rule_answers_other_languages_in_english():
    assert "any other language is answered in English, never in that language" in LANGUAGE_RULE


# --- the language of the user's own words (guess_language) ------------------------------------------------------------

@pytest.mark.parametrize("text", ["Can I build a guest cottage here?",
                                  "Is it possible to build two semi-detached houses here?",
                                  "Can I build a house in Kårsta, Vallentuna?",
                                  "What does the detaljplan allow on Stora Slässbo 1:25?",
                                  "What is a förhandsbesked in Uppsala kommun, when do people usually apply for one?"])
def test_an_english_question_is_english_even_with_swedish_names(text):
    assert guess_language(text) == "en"


@pytest.mark.parametrize("text", ["Kan jag bygga en gäststuga här?", "Går det att bygga två parhus här?",
                                  "Vad säger detaljplanen om byggnadshöjd?"])
def test_a_swedish_question_is_swedish(text):
    assert guess_language(text) == "sv"


@pytest.mark.parametrize("text", ["ja", "Kårsta", "bygglov", "", "OK"])
def test_a_reply_too_short_to_tell_is_left_to_the_model(text):
    assert guess_language(text) is None


def test_a_known_language_is_named_in_the_reminder_else_the_general_one_is_kept():
    assert "The user wrote in English: write it in English" in named_language_reminder("en", "general")
    assert "The user wrote in Swedish" in named_language_reminder("sv", "general")
    assert named_language_reminder(None, "general") == "general"
