"""
Chat integration of the agent (CHAT_MODE=agent): runs the agent in a thread and turns its
progress into the chat's SSE events and pipeline-inspector records.

    CHAT_MODE=agent            # default "rag"
    AGENT_MODEL=openai/gpt-6-luna
    AGENT_EFFORT=medium        # reasoning effort of the final (streamed) answer
    AGENT_EXPLORE_EFFORT=medium  # tool-calling turns (benchmark: low sees much less evidence; low = fast mode)
    AGENT_MAX_STEPS=10
"""

import contextvars
import json
import os
import queue
import re
import threading
from collections.abc import Callable, Generator

_tools = None
_lock = threading.Lock()


def agent_enabled() -> bool:
    return os.getenv("CHAT_MODE", "rag").strip().lower() == "agent"


def get_tools():
    from agentic.tools import CorpusTools
    from localrag.service import get_retriever

    global _tools
    with _lock:
        if _tools is None:
            _tools = CorpusTools(get_retriever())
            _tools.warm_up()
        return _tools


def reset_tools() -> None:
    """After the corpus changed (localrag.service.refresh_corpus): the next question builds the tools again over the
    same retriever (its kommun list, municipalities and documents are the new corpus's). No warm-up: the embedder is
    already loaded."""
    global _tools
    with _lock:
        if _tools is not None:
            from agentic.tools import CorpusTools

            _tools = CorpusTools(_tools.retriever)


def source_label(chunk: dict) -> str:
    if chunk["kind"] == "law":
        return f"{chunk['title']}, {chunk['section']}"
    return f"{chunk.get('kommun')} – {chunk['title']}"


def chunk_row(chunk: dict) -> dict:
    from localrag.index import chunk_text

    return {"source": source_label(chunk), "chunk_index": chunk.get("chunk_index"), "distance": None,
            "url": chunk.get("url"), "content": chunk_text(chunk), "chunk_id": chunk["chunk_id"],
            "doc_id": chunk.get("doc_id"), "kind": chunk.get("kind")}


def _arguments(text: str | None) -> str:
    """A tool call's JSON arguments as readable text ("§", not "\\u00a7"); kept as they are when not JSON."""
    try:
        return json.dumps(json.loads(text or "{}"), ensure_ascii=False)
    except (TypeError, ValueError):
        return text or ""


def work_note(trace: list[dict] | None) -> tuple[str, list[str]]:
    """What an earlier answer did, from its saved trace, for the follow-ups' history (AID-125): its mode, pinned place,
    tool calls and its sources ("c:<id> = label (shown as [1])": the number the user sees, for "what is source 1?"),
    and the chunk ids it names. ("", []) without a trace. Without it a follow-up saw only the answer's text, could not
    cite it again and repeated its tool calls."""
    from place.context import named_place

    data = {}
    tools, ids, sources = [], [], []
    for event in trace or []:
        stage, item = event.get("stage"), event.get("data") or {}
        if stage == "call" and item.get("kind") == "tool":
            tools.append(f"{item.get('tool')}({_arguments(item.get('input'))})")
        elif stage == "citations":
            for cited in item.get("items") or []:
                chunk_ids = [row["chunk_id"] for row in cited.get("chunks") or [] if row.get("chunk_id")]
                ids += [chunk_id for chunk_id in chunk_ids if chunk_id not in ids]
                sources.append(f"{', '.join(f'c:{i}' for i in chunk_ids)} = {cited.get('label')} (shown as [{cited.get('n')}])")
        elif stage in ("mode", "place", "places"):
            data[stage] = item
    pin = (data.get("place") or {}).get("pin") or {}
    where = pin.get("label") or (f"{pin['lat']:.5f}, {pin['lon']:.5f}" if pin.get("lat") is not None else "")
    looked_up = [named_place(text) or "a place" for text in (data.get("places") or {}).get("places") or []]
    lines = [f"Mode: {data['mode'].get('mode')}." if data.get("mode", {}).get("mode") else "",
             f"Place: {where}." if where else "",
             f"Looked up: {'; '.join(looked_up)} (look_up_place; its data backs the facts stated about it)."
             if looked_up else "",
             f"Sources: {'; '.join(sources)}." if sources else "",
             f"Tools called: {'; '.join(tools)}." if tools else ""]
    lines = [line for line in lines if line]
    if not lines:
        return "", []
    return "(Work note on this answer, not shown to the user. " + " ".join(lines) + ")", ids


# The source list the chat appends to an answer (routers.chat._format_sources), at the end of the saved text
SOURCE_LIST = re.compile(r"\n*---\n\*\*Sources\*\*\n(?:- [^\n]*(?:\n|$))*\s*$")
NUMBER_GROUP = re.compile(r"\[([^\[\]]*)\]")


def cited_text(content: str, trace: list[dict] | None) -> str:
    """An earlier answer's saved text as the agent wrote it, for the follow-ups' history: each [n] back to the
    [c:<id>]s it stands for (the answer's citations event) and the source list the chat appended dropped. Shown as
    saved, a follow-up that copies the answer (a translation, a summary) copied "[1]" and the list: the server numbers
    only [c:<id>], so the copy had no chip, no sources and no claim check (live chat, 2026-12-14). Unchanged without a
    citations event (an older or a RAG answer: nothing says what [n] stands for)."""
    ids = {str(cited.get("n")): [row["chunk_id"] for row in cited.get("chunks") or [] if row.get("chunk_id")]
           for event in trace or [] if event.get("stage") == "citations"
           for cited in (event.get("data") or {}).get("items") or []}
    ids = {n: chunk_ids for n, chunk_ids in ids.items() if chunk_ids}
    if not ids:
        return content

    def group(match: re.Match) -> str:
        pieces = [piece.strip() for piece in match.group(1).split(";")]
        if not any(piece in ids for piece in pieces):
            return match.group(0)  # a bracket that is no citation ("[sic]", a link text)
        return "[" + "; ".join(", ".join(f"c:{i}" for i in ids[p]) if p in ids else p for p in pieces) + "]"

    return NUMBER_GROUP.sub(group, SOURCE_LIST.sub("", content))


# Chunk ids are 16 hex characters; the model sometimes drops a few, so 8-15 are resolved by unique prefix
CITATION = re.compile(r"c:([0-9a-f]{8,16})(?![0-9a-f])")
GROUP = re.compile(r"\[([^\[\]]*)\]")
# Tails held back until the next delta: a citation still being streamed ("c", "c:", "c:3f0a...") or an
# unclosed bracket group (bounded, so a stray "[" cannot hold the stream for long)
PARTIAL_CITATION = re.compile(r"c(:[0-9a-f]{0,16})?$")
OPEN_GROUP = re.compile(r"\[[^\[\]]{0,300}$")


class CitationNumberer:
    """Turns "[c:<chunk_id>]" into "[n]" while the answer streams: sources are numbered in order of first
    citation, one number per source label (several chunks of one document share it). Repeats that this
    creates are merged: "[c:a; c:b]" -> "[1]", "[c:a] [c:b]" -> "[1]"."""

    def __init__(self, get_chunk: Callable[[str], dict | None]):
        self.get_chunk = get_chunk
        self.chunks: list[dict] = []
        self.labels: list[str] = []
        self.numbers: dict[str, int] = {}
        self.pending = ""
        self.previous: set[str] | None = None  # parts of the last citation group, while only spaces follow it
        self.eat_space = False  # a dropped group: remove one space from the text that follows it

    def _eat(self, text: str) -> str:
        if self.eat_space and text:
            self.eat_space = False
            return text.removeprefix(" ")
        return text

    def number(self, chunk_id: str) -> str:
        if chunk_id not in self.numbers:
            chunk = self.get_chunk(chunk_id)  # also resolves a truncated id by unique prefix
            if chunk is None:
                return "?"
            full_id = chunk["chunk_id"]
            if full_id not in self.numbers:
                label = source_label(chunk)
                if label not in self.labels:
                    self.labels.append(label)
                self.chunks.append(chunk)
                self.numbers[full_id] = self.labels.index(label) + 1
            self.numbers[chunk_id] = self.numbers[full_id]
        return str(self.numbers[chunk_id])

    def citations(self) -> list[dict]:
        """What each [n] stands for: its source label and the cited chunks (for the clickable citations)."""
        return [{"n": n, "label": label,
                 "chunks": [chunk_row(c) for c in self.chunks if self.numbers[c["chunk_id"]] == n]}
                for n, label in enumerate(self.labels, start=1)]

    def _convert(self, text: str) -> str:
        return CITATION.sub(lambda m: self.number(m.group(1)), text)

    def _render(self, text: str, final: bool) -> str:
        out, pos = [], 0
        for group in GROUP.finditer(text):
            between = text[pos:group.start()]
            pos = group.end()
            if not CITATION.search(group.group(1)):
                out.append(self._eat(self._convert(between)) + group.group(0))
                self.previous = None
                continue
            # "[c:a; PBL 9 kap. 3 §, 4 §]": split on ";" (and "," only between ids, not inside law references);
            # an id that matches no chunk (miscopied by the model) is dropped rather than shown as "?"
            pieces = []
            for piece in group.group(1).split(";"):
                pieces += piece.split(",") if CITATION.search(piece) else [piece]
            parts = [p for p in dict.fromkeys(self._convert(piece).strip() for piece in pieces) if p and p != "?"]
            if not parts:
                # The space before the group may already be streamed: eat the one after it instead
                out.append(self._eat(self._convert(between)))
                self.eat_space = True
                continue
            between = self._eat(between)
            if between.strip():
                self.previous = None
            if self.previous is not None and set(parts) <= self.previous:
                continue  # the same sources as the group just before: drop it and the spaces between
            out.append(self._convert(between) + "[" + "; ".join(parts) + "]")
            self.previous = set(parts)
        rest = text[pos:]
        if rest.strip():
            self.previous = None
        elif self.previous is not None and not final:
            self.pending = rest + self.pending  # spaces after a citation: wait to see if another one follows
            rest = ""
        out.append(self._eat(self._convert(rest)))
        return "".join(out)

    def feed(self, delta: str) -> str:
        text = self.pending + delta
        cut = len(text)
        for tail in (PARTIAL_CITATION.search(text), OPEN_GROUP.search(text)):
            if tail:
                cut = min(cut, tail.start())
        self.pending = text[cut:]
        return self._render(text[:cut], final=False)

    def close(self) -> str:
        text, self.pending = self.pending, ""
        return self._render(text, final=True)


class AgentStopped(Exception):
    """Raised in the agent's thread at its next event once the stream reading it was closed (a stopped answer)."""


def stream_agent(question: str, history: list[dict], record: Callable[..., None], sse: Callable[[dict], str],
                 flush: Callable[[], list[str]] = list, allow_ask: bool = True,
                 stop: threading.Event | None = None, known: list[str] = (),
                 words: str | None = None) -> Generator[str, None, dict]:
    """Yield SSE strings while the agent works, including the final answer as it streams (citations
    already numbered); return {"answer", "law_rows", "local_rows", "sources", "citations", "questions", "offer_pin",
    "run"}. "questions" is the agent's question card, [{"question": str, "options": [str]}] (options empty for an open
    question), and [] when it answered; "offer_pin" says whether the card also offers to pin the place.

    `allow_ask=False` keeps the agent from asking the user again (the message answers its question).
    `flush` returns the pipeline events of the calls recorded so far: streamed (and so saved with the
    message) as the agent goes, so someone reopening the chat mid-run sees its progress.

    A stopped answer (AID-79) stops the agent's thread at its next event (a tool call or result, a model turn, a piece
    of the answer), so it starts no further model call: once `stop` is set, without waiting for the reader to see an
    event, or once the generator is closed.

    `known`: the chunk ids earlier answers of the chat cited (their work notes): they count as seen. `words`: the
    user's own words, when `question` puts the place context before them (run_agent)."""
    from agentic.agent import OFF_TOPIC, run_agent
    from agentic.tools import resolve_cited
    from agentic.trajectory import trajectory_dir

    tools = get_tools()
    events: queue.Queue = queue.Queue()
    outcome: dict = {}
    stopped = threading.Event()

    def on_event(event: dict) -> None:
        # The reader may be blocked waiting for this very event: `stop` is checked here, not only by the reader
        if stopped.is_set() or (stop is not None and stop.is_set()):
            raise AgentStopped
        events.put(event)

    def worker() -> None:
        try:
            outcome["run"] = run_agent(
                question, tools, history=history,
                effort=os.getenv("AGENT_EFFORT", "medium").strip(),
                explore_effort=os.getenv("AGENT_EXPLORE_EFFORT", "medium").strip() or None,
                max_steps=int(os.getenv("AGENT_MAX_STEPS", "10")),
                on_event=on_event, allow_ask=allow_ask, record=trajectory_dir() is not None, known=list(known),
                words=words,
            )
        except Exception as exc:  # noqa: BLE001 - one failing case, call or item must not stop the run
            outcome["error"] = exc
        finally:
            events.put(None)

    # In a copy of this context: the agent's model calls keep the user's own key (llm.openrouter_key, #108)
    threading.Thread(target=contextvars.copy_context().run, args=(worker,), daemon=True).start()
    seen: list[str] = list(known)  # chunks the tools showed: a miscopied cited id resolves against them
    numberer = CitationNumberer(lambda chunk_id: resolve_cited(tools.get_chunk, chunk_id, seen))
    answer = ""

    def delta(text: str) -> Generator[str]:
        nonlocal answer
        if text:
            answer += text
            yield sse({"type": "response.output_text.delta", "delta": text})

    try:
        while (event := events.get()) is not None:
            if event["type"] == "answer_delta":
                if not answer:
                    yield sse({"type": "thinking", "label": "Writing the answer"})
                yield from delta(numberer.feed(event["delta"]))
            elif event["type"] in ("tool_call", "tool_result"):
                yield sse({key: event[key] for key in ("type", "name", "input", "result", "chunks", "ms", "error") if key in event})
            elif event["type"] == "llm_turn":
                record(kind="llm", name=f"Agent turn {event['turn']}", model=event.get("model"),
                       reasoning_effort=event.get("effort"), usage=event.get("usage"), duration_ms=event.get("ms"),
                       output=event.get("summary"))
                yield from flush()
            elif event["type"] == "tool_done":
                seen.extend(event.get("chunk_ids") or [])
                # The image itself is not stored in the trace: the inspector re-renders it (/api/docs/tool-image)
                record(kind="tool", name=f"{event['name']}({event.get('input', '')[:80]})", input=event.get("input"),
                       output=event.get("output"), duration_ms=event.get("ms"), matches=event.get("chunks"),
                       tool=event["name"], image=event.get("image", False))
                yield from flush()
    finally:
        stopped.set()  # the run is over, or nobody reads it any more
    if "error" in outcome:
        raise outcome["error"]

    run = outcome["run"]
    if answer or numberer.pending:
        yield from delta(numberer.close())
    else:  # answered in an exploration turn (not streamed): send it whole
        yield from delta(numberer.feed(run.answer) + numberer.close())
    # Sources = cited chunks (falling back to everything the agent looked at), shown like the RAG retrieval; an
    # off-topic reply has none, also when the agent searched before declining
    chunks = numberer.chunks or ([] if run.mode == OFF_TOPIC else  # not the chunks known from earlier answers
                                 [c for c in (tools.get_chunk(i) for i in run.seen_chunks if i not in known) if c])
    law_rows = [chunk_row(c) for c in chunks if c["kind"] == "law"]
    local_rows = [chunk_row(c) for c in chunks if c["kind"] != "law"]
    return {"answer": answer, "law_rows": law_rows, "local_rows": local_rows, "sources": numberer.labels,
            "citations": numberer.citations(),
            "questions": [{"question": asked.question, "options": list(asked.options)} for asked in run.questions],
            "offer_pin": run.offer_pin, "run": run}
