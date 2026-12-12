"""
The language of an answer (PCR-0006): the question's language, Swedish or English, English for any other language.

The model decides it. Every answer prompt carries LANGUAGE_RULE; the chat's rewrite call, which runs before any answer,
also writes the decision as a `LANG:` line (REWRITE_LANGUAGE_INSTRUCTION), so the answers the code writes itself (the
feasibility template, the clarifying prompt) follow it too. No path hardcodes an answer language.
"""

import re
from typing import Literal

Language = Literal["sv", "en"]

# The rule every answer prompt carries: which language to answer in, and how Swedish sources are quoted in it
LANGUAGE_RULE = """Answer language: Swedish or English, nothing else. Write the whole answer, its headings and any question to the user in Swedish when the user's own message is in Swedish, and in English otherwise: a message in German, French, Spanish or any other language is answered in English, never in that language. Decide it from the user's own words only, never from the place context, the sources or the tool results, which are in English or Swedish whatever the user writes. When the message alone does not settle it (a one-word reply such as "ja", a lone place name or domain term, a sentence mixing both): Swedish if the user's earlier messages were in Swedish, else Swedish if most of its words are Swedish, else English.
Quotes: quote Swedish sources verbatim, in their original Swedish wording; never paraphrase, shorten or translate a quote and leave its original out. In an English answer, follow each Swedish quote with its English translation in parentheses, e.g. "Bygglov krävs för nybyggnad" ("A building permit is required for new construction"). In a Swedish answer, quote in Swedish only."""

# Put before the chat's rewrite prompt: the reply starts with "LANG: sv" or "LANG: en", decided by LANGUAGE_RULE's
# order. First, and about the user's words: asked for last, models named the language of their own English rewrite
REWRITE_LANGUAGE_INSTRUCTION = (
    "Before anything else, on the first line, write 'LANG: sv' if the user wrote the latest message in Swedish and "
    "'LANG: en' otherwise (English or any other language). Judge the language the user wrote in, never the language "
    "of your translation. When that message alone does not settle it (a one-word reply, a lone place name or term, a "
    "mixed sentence): sv if the earlier user messages were in Swedish, else sv if most of its words are Swedish, else "
    "en. Then write the rest as asked."
)

_LANG_LINE = re.compile(r"\s*\bLANG\s*:\s*([A-Za-z-]*)\s*$", re.IGNORECASE)


def split_language(output: str) -> tuple[str, Language]:
    """Split a rewrite call's output into (the output without its `LANG:` line, the language that line names).

    The line may stand anywhere in the output and its value is read case-insensitively. A missing line, or one naming
    anything but sv or en, gives "en", and the output comes back unchanged apart from that line. Never raises.
    """
    language: Language = "en"
    kept = []
    for line in (output or "").split("\n"):
        match = _LANG_LINE.search(line)
        if not match:
            kept.append(line)
            continue
        value = match.group(1).lower()
        language = "sv" if value == "sv" else "en"
        text_before_lang = line[:match.start()]
        if text_before_lang.strip():
            kept.append(text_before_lang)
    return "\n".join(kept), language


def parse_language(output: str) -> Language:
    """The language a rewrite call's `LANG:` line names: split_language(output)[1]."""
    return split_language(output)[1]


# Function words of each language, none shared ("i", "man", "under" are both): a short question has a few of them
_SWEDISH_WORDS = frozenset([
    "och", "att", "det", "som", "för", "är", "inte", "med", "på", "har", "kan", "jag", "vi", "min", "mitt",
    "mina", "ett", "en", "till", "av", "om", "eller", "måste", "får", "behöver", "finns", "ska", "vad", "hur",
    "här", "där", "vill", "bygga", "varför", "när", "vår", "vårt", "våra",
])
_ENGLISH_WORDS = frozenset([
    "the", "and", "to", "of", "is", "for", "that", "with", "can", "not", "be", "are", "must", "may", "you",
    "your", "this", "there", "need", "my", "we", "what", "how", "here", "where", "do", "does", "want", "build",
    "would", "could", "should", "it", "on", "at", "an", "a", "our", "which", "when", "why",
])


def guess_language(text: str) -> Language | None:
    """The language of the user's own words when they settle it: "sv" or "en" when one language's function words
    outnumber the other's by two (a letter å / ä / ö counts once for Swedish, Swedish place names included), None
    for a reply too short or mixed to tell ("ja", a lone place name), which LANGUAGE_RULE then settles."""
    words = re.findall(r"[a-zåäöé]+", (text or "").lower())
    swedish = sum(word in _SWEDISH_WORDS for word in words) + bool(re.search(r"[åäö]", (text or "").lower()))
    english = sum(word in _ENGLISH_WORDS for word in words)
    if swedish >= english + 2:
        return "sv"
    if english >= swedish + 2:
        return "en"
    return None


LANGUAGE_NAMES = {"sv": "Swedish", "en": "English"}


def language_reminder(language: Language | None, general: str) -> str:
    """What the model is told about the answer language before it writes: with a known `language`, which one by
    name (the 2026-12-10 check: 3 of 10 short English questions about a pinned place were answered in Swedish when
    the model had to tell the user's language from the long place block before the question); else `general`."""
    if language is None:
        return general
    name = LANGUAGE_NAMES[language]
    return (f"The user wrote in {name}: write it in {name}, every heading, any verdict line and every sentence, "
            f"whatever the language of the place data, the sources or the tool results. Swedish quotes stay verbatim "
            f"as the answer-language rule says.")
