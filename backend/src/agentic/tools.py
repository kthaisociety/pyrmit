"""
Tools over the structured local corpus (laws -> chapters -> §; kommun -> documents -> chunks/pages).

Every tool returns compact text for the model plus the chunk ids it exposed, so the benchmark can
measure which evidence the agent actually looked at.
"""

import base64
import json
import logging
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field

from corpus.common import MUNICIPALITIES_PATH
from corpus.pdf_files import ocr_path, pdf_path, split_doc_id
from corpus.plans import PLANS_PATH, TOPICS
from localrag.gazetteer import detect_kommuner, kommun_label
from localrag.index import chunk_text

logger = logging.getLogger(__name__)
# Where each tool stops. The descriptions the agent reads (TOOL_SCHEMAS) are written from these, so the two cannot drift
SNIPPET = 350            # characters of a search or grep excerpt
SEARCH_K, SEARCH_MAX_K = 8, 15              # search results per pool
GREP_RESULTS, GREP_MAX_RESULTS = 15, 40     # passages or documents a grep shows
LIST_PAGE, LIST_MAX_PAGE = 40, 100          # documents of one list_documents page
PLANS_PAGE, PLANS_MAX_PAGE = 25, 50         # plans of one plans page
PLAN_DOCUMENTS = 4       # documents shown on a plan's line of the plans tool
READ_CHUNKS, READ_MAX_CHUNKS = 4, 12        # chunks of one read
READ_LIMIT = 9000        # characters of one read
PLAN_READ_LIMIT = 20000  # characters of one read_plan call: a plan's map and description in one go, about 5k tokens
SCOPES = ("law", "kommun", "all")
GREP_OUTPUTS = ("chunks", "documents")
PLAN_STATUSES = ("in_force", "adopted", "review", "consultation", "in_progress", "unknown")  # corpus.plans
MAP_SIZES = {"near": 150, "medium": 250, "wide": 450}  # view_map_area: points shown around the label
# A page with less text than this is a scan for view_map_area: old stadsplaner carry a stamp or a title as text (a
# 41-character layer hid the OCR of a Svartbäcken plan, AID-128)
SCAN_TEXT = 200

# Short names the model is likely to use -> words of the statute title
LAW_ALIASES = {
    "pbl": "plan- och bygglag", "plan- och bygglagen": "plan- och bygglag",
    "pbf": "plan- och byggförordning", "mb": "miljöbalk", "miljöbalken": "miljöbalk",
    "jb": "jordabalk", "jordabalken": "jordabalk", "fbl": "fastighetsbildningslag",
    "fastighetsbildningslagen": "fastighetsbildningslag", "brl": "bostadsrättslag",
    "al": "anläggningslag", "anläggningslagen": "anläggningslag", "fmh": "miljöfarlig verksamhet och hälsoskydd",
    "lav": "allmänna vattentjänster", "expropriationslagen": "expropriationslag",
    "kml": "kulturmiljölag", "kulturmiljölagen": "kulturmiljölag",
    "mpf": "miljöprövningsförordning", "mbf": "miljöbedömningsförordning", "lrl": "ledningsrättslag",
    "ledningsrättslagen": "ledningsrättslag", "bostadsrättslagen": "bostadsrättslag",
}


def resolve_cited(get_chunk, chunk_id: str, seen) -> dict | None:
    """A chunk an answer cites. The model sometimes miscopies an id after its first characters ('4463112e2b2b1435'
    for '4463112e3a73206d', ~1 % of citations): it then resolves to the one chunk it was shown (`seen`) that
    shares the longest prefix, of at least 8 characters."""
    chunk = get_chunk(chunk_id)
    if chunk is not None or not seen:
        return chunk
    scored = sorted(((len(os.path.commonprefix([chunk_id, shown])), shown) for shown in set(seen)), reverse=True)
    if scored[0][0] >= 8 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
        return get_chunk(scored[0][1])
    return None


def _fold(text: str) -> str:
    """Lower case without Swedish diacritics: the model writes 'miljoprovningsforordning'."""
    return text.lower().translate(str.maketrans("åäöé", "aaoe"))


_ALIASES = {_fold(short): title for short, title in LAW_ALIASES.items()}  # 'miljobalken' is an alias too


def normalize_section(section: str) -> str:
    """'9 kap. 4 §' from '9 kap 4§', '9:4', '4a §', '7 kap. 18 c § punkt 1'."""
    text = re.sub(r"\s+", " ", section.replace("§§", "§")).strip()
    if match := re.fullmatch(r"(\d+ ?[a-z]?):(\d+ ?[a-z]?)", text):
        text = f"{match.group(1)} kap. {match.group(2)} §"
    text = re.sub(r"\bkap\b\.?", "kap.", text)
    text = re.sub(r"(\d)\s*([a-z])\s*(?=§|kap\.)", r"\1 \2 ", text)  # "4a §" -> "4 a §"
    text = re.sub(r"(\d)\s*§", r"\1 §", text)
    return text.split("§")[0].strip() + " §"  # drop "punkt 1", "första stycket"


# A statute's references to its own sections (AID-126): "enligt 2 §", "Trots 4–6 §§", "9 kap. 4 §", "4, 5 och 7 §§",
# "1--24 §§". A run of references joined by a list word, stycke or punkt ("2 kap. 8 § eller 9 §", "17 kap. 3 § 3 och
# 16 §") is one chain: a reference without its chapter takes the chain's, and the whole chain belongs to another law
# when one follows it ("8 kap. 4 § första stycket 7 och 8 plan- och bygglagen", "24 § samma lag", "i lagen (2010:900)")
_SECTION_KEY = re.compile(r"(?:(\d+(?: [a-z])?) kap\. )?(\d+)(?: ([a-z]))? §")
_ITEM = r"\d+(?: [a-z])?(?:\s*(?:--|[–—-])\s*\d+(?: [a-z])?)?"
# not a point number: never right after "§ ", "stycket " or "punkt(erna) ", nor inside a number
_REFERENCE = re.compile(rf"(?<![\d§])(?<!§ )(?<!stycket )(?<!punkt )(?<!punkterna )(?:(\d+(?: [a-z])?) kap\. )?"
                        rf"({_ITEM}(?:(?:,\s*|\s+och\s+|\s+eller\s+){_ITEM})*)\s*§§?")
_ORDINALS = "första|andra|tredje|fjärde|femte|sjätte|sjunde|åttonde|nionde|tionde|elfte|tolfte"
# what may stand between two references of one chain, and before the law name that ends it
_CHAIN_GAP = re.compile(rf"(?:[\s,–—-]|\d|\b(?:[a-z]|och|eller|samt|punkt(?:erna)?|stycket|{_ORDINALS})\b)*")
_OTHER_LAW = re.compile(r"(?:i\s+)?(?:samma\s+lag\b|[\w-]+(?:\s+och\s+[\w-]+)?(?:balken|lagen|förordningen)\b"
                        r"|(?:lagen|förordningen)\s*\(|\()")
_NUMBER = re.compile(r"(\d+)(?: ([a-z]))?")
_WHOLE_CHAPTER = re.compile(r"\bdetta kapitel\b", re.IGNORECASE)


def _section_key(section: str) -> tuple | None:
    """'9 kap. 4 a §' -> ('9', (4, 'a')); '13 §' -> (None, (13, ''))."""
    match = _SECTION_KEY.fullmatch(section or "")
    return (match.group(1), (int(match.group(2)), match.group(3) or "")) if match else None


def _chapter_number(chapter: str | None) -> tuple:
    return (int(chapter.split()[0]), chapter[len(chapter.split()[0]):].strip()) if chapter else (0, "")


def _names(sections: list[str], limit: int = 12) -> str:
    more = f" and {len(sections) - limit} more" if len(sections) > limit else ""
    return ", ".join(sections[:limit]) + more


def _references(text: str, chapter: str | None) -> list[tuple]:
    """The (chapter, first, last) section ranges a statute text refers to, a bare section in `chapter`."""
    text = " ".join(text.split())
    # "enligt andra bestämmelser i detta kapitel": the whole chapter, (chapter, None, None)
    found = [(chapter, None, None)] if _WHOLE_CHAPTER.search(text) else []
    chains: list[list] = []
    for match in _REFERENCE.finditer(text):
        if chains and _CHAIN_GAP.fullmatch(text, chains[-1][-1].end(), match.start()):
            chains[-1].append(match)
        else:
            chains.append([match])
    for chain in chains:
        tail = text[chain[-1].end():]
        if _OTHER_LAW.match(tail, _CHAIN_GAP.match(tail).end()):
            continue
        own = chapter
        for match in chain:
            own = match.group(1) or (own if match is not chain[0] else chapter)
            for item in re.split(r",\s*|\s+och\s+|\s+eller\s+", match.group(2)):
                ends = [(int(n), letter or "") for n, letter in _NUMBER.findall(item)]
                if ends:
                    found.append((own, ends[0], ends[-1]))
    return found


@dataclass
class ToolResult:
    """What a tool call gives back: `text` for the model, `chunk_ids` the chunks it showed (what the answer may
    cite), `image_png` an image for the next step, and `error`, the failure mark.

    `error` is "" for a call that worked, else why it returned nothing usable: unknown_id (an id the corpus does not
    have), bad_args, not_found (no such kommun / section / label), no_data (nothing to show), exception (a bug inside
    the tool, set by run_tool). It is recorded in the steps and the benchmark counts it per tool. A search, grep or
    listing that ran and matched nothing is an answer, not a failure: error stays "" (#153).

    The chat's process line does not read `error`: it shows a call as failed when its text opens with one of the
    phrases of Chat.tsx TOOL_ERROR ("Bad arguments ...", "Unknown ...").

    `place`: a place's registry data (look_up_place), which counts as a source of the answer's facts about that
    place, as a pinned place's does."""
    text: str
    chunk_ids: list[str] = field(default_factory=list)
    image_png: bytes | None = None
    error: str = ""
    place: str | None = None


def _failed(kind: str, text: str) -> ToolResult:
    return ToolResult(text, error=kind)


NO_FILTER = ("all", "any")  # what the model writes in a filter to mean "do not filter"


def _choice(value) -> str | None:
    """A filter as the model writes it: lower case, and None when empty or one of NO_FILTER."""
    value = str(value or "").strip().lower()
    return None if not value or value in NO_FILTER else value


def _words(value: str | None) -> str | None:
    """A text filter as the model sends it: None when empty or blank."""
    return (value or "").strip() or None


def _capped(value, default: int, cap: int) -> int:
    """How many results a call shows: `value`, `default` when it is missing or 0, never under 1 or over `cap`."""
    return max(1, min(int(value or default), cap))


def _next_page(offset: int, page_size: int, total: int) -> str:
    """The first-line note of a paged listing: where the next page starts, nothing on the last page."""
    return f"; next page: offset={offset + page_size}" if offset + page_size < total else ""


def _not_one_of(tool: str, name: str, value, allowed) -> ToolResult:
    """A value outside a parameter's listed ones: refused, never read as the default."""
    return _failed("bad_args", f"Bad arguments for {tool}: {name} is one of {', '.join(allowed)}, not {value!r}.")


def _unknown_kommun(kommun: str) -> ToolResult:
    return _failed("not_found", f"Unknown kommun '{kommun}': find_kommun gives the name and 4-digit code of the kommun "
                                "a place is in.")


_NOTHING_TO_CITE = "(The corpus holds no text of this document, so what you read on the image cannot be cited: say so.) "
_NOT_A_PDF = ("Only crawled PDFs (doc_id 'pdf:<code>:<id>') can be viewed: read the text of a web page or a statute "
             "with read(doc_id).")


def _no_pdf_file(doc_id: str) -> ToolResult:
    return _failed("no_data", f"PDF file missing for {doc_id} (not downloadable from its URL): read its text with "
                              "read(doc_id).")


def _cite_tag(chunk_ids: list[str]) -> str:
    """What opens the text of an image result. An image has no id of its own: what is read on it is cited with the
    document's first chunk, or said to be uncitable when the corpus holds no text of the document."""
    return f"[c:{chunk_ids[0]}] " if chunk_ids else _NOTHING_TO_CITE


# corpus/extract.py document types: the filter of search, grep and list_documents
DOC_TYPES = ("detaljplan", "oversiktsplan", "bygglov", "strandskydd", "avlopp", "taxa", "other")


def parse_doc_types(value) -> list[str] | None:
    """doc_types as the model writes them: a list, one string, "detaljplan, oversiktsplan", "översiktsplan".
    ValueError on an unknown type."""
    if not value:
        return None
    values = [value] if isinstance(value, str) else list(value)
    types = [_fold(v).strip() for item in values for v in str(item).split(",") if v.strip()]
    unknown = [t for t in types if t not in DOC_TYPES]
    if unknown:
        raise ValueError(f"Unknown doc_types {unknown}: use {', '.join(DOC_TYPES)}.")
    return list(dict.fromkeys(types)) or None


def _headings(documents: dict[str, list[dict]]) -> str:
    """The headings of each document, in reading order: what read_plan's section can ask for."""
    lines = []
    for doc_id, chunks in documents.items():
        headings = list(dict.fromkeys(chunk["section"] for chunk in chunks if chunk.get("section")))
        lines.append(f"Headings of {doc_id}: {'; '.join(headings) if headings else 'none'}")
    return "\n".join(lines)


def _label_key(text: str) -> str:
    """A printed label as OCR may read it: '5.125' / '5,125' / '5;125' for the property number '5:125'."""
    text = text.strip(" .,;()[]").lower()
    return re.sub(r"^(\d+)[.,;:](\d+)$", r"\1:\2", text)


class _MemoryCorpus:
    """Chunks held in RAM (LocalRetriever, used by the benchmarks on a corpus subset)."""

    def __init__(self, chunks: list[dict]):
        self.chunks = {c["chunk_id"]: c for c in chunks}
        self.docs: dict[str, dict] = {}
        self.doc_ids: dict[str, list[str]] = defaultdict(list)
        for chunk in chunks:
            self.docs.setdefault(chunk["doc_id"], {key: chunk.get(key) for key in
                                                   ("doc_id", "title", "kind", "doc_type", "kommun", "kommun_code", "url")})
            self.doc_ids[chunk["doc_id"]].append(chunk["chunk_id"])
        for ids in self.doc_ids.values():
            ids.sort(key=lambda chunk_id: self.chunks[chunk_id].get("chunk_index") or 0)

    def chunk(self, chunk_id: str) -> dict | None:
        return self.chunks.get(chunk_id)

    def doc(self, doc_id: str) -> dict | None:
        return self.docs.get(doc_id)

    def doc_ids_ending(self, suffix: str, limit: int = 2) -> list[str]:
        return [doc_id for doc_id in self.docs if doc_id.endswith(":" + suffix)][:limit]

    def ids_with_prefix(self, prefix: str, limit: int = 2) -> list[str]:
        return [chunk_id for chunk_id in self.chunks if chunk_id.startswith(prefix)][:limit]

    def doc_chunk_ids(self, doc_id: str) -> list[str]:
        return self.doc_ids.get(doc_id, [])

    def doc_chunks(self, doc_id: str) -> list[dict]:
        return [self.chunks[chunk_id] for chunk_id in self.doc_ids.get(doc_id, [])]

    def documents(self, codes: set[str], doc_types: list[str] | None, title_contains: str | None) -> list[dict]:
        docs = [dict(d, chunks=len(self.doc_ids[d["doc_id"]])) for d in self.docs.values()
                if d["kommun_code"] in codes and (not doc_types or d["doc_type"] in doc_types)
                and (not title_contains or title_contains.lower() in d["title"].lower())]
        return sorted(docs, key=lambda d: d["title"])

    def doc_type_counts(self, code: str) -> dict[str, int]:
        counts: dict[str, int] = defaultdict(int)
        for doc in self.docs.values():
            if doc["kommun_code"] == code:
                counts[doc["doc_type"]] += 1
        return dict(counts)

    def kommun_codes(self) -> list[str]:
        return sorted({doc["kommun_code"] for doc in self.docs.values() if doc.get("kommun_code")})

    def grep(self, regex: re.Pattern, scope: str, codes: set[str], limit: int, doc_types: list[str] | None = None,
             title_contains: str | None = None) -> tuple[int, list[tuple[dict, re.Match]]]:
        total, hits = 0, []
        for chunk in self.chunks.values():
            is_law = chunk["kind"] == "law"
            if (scope == "law" and not is_law) or (scope == "kommun" and is_law):
                continue
            if codes and not is_law and chunk.get("kommun_code") not in codes:
                continue
            if (doc_types or title_contains) and (  # a document filter leaves the statutes out
                    is_law or (doc_types and chunk.get("doc_type") not in doc_types)
                    or (title_contains and title_contains.lower() not in (chunk.get("title") or "").lower())):
                continue
            match = regex.search(" ".join(chunk_text(chunk).split()))
            if match:
                total += 1
                if len(hits) < limit:
                    hits.append((chunk, match))
        return total, hits

    def law_hits(self, wanted: str, section: str) -> list[dict]:
        return [c for c in self.chunks.values() if c["kind"] == "law" and wanted in c["title"].lower()
                and c.get("section") == section]

    def law_titles(self) -> list[str]:
        return sorted({c["title"] for c in self.chunks.values() if c["kind"] == "law"})

    def law_chunks(self, title: str) -> list[dict]:
        return [c for c in self.chunks.values() if c["kind"] == "law" and c["title"] == title]


# Kinds of kommun chunks, spelled out so SQLite uses the (kind, kommun_code) index: `kind != 'law'` or no
# kind filter scans the whole chunks table (~0.7 s per query, find_kommun and list_documents took seconds)
LOCAL_KINDS = "('page', 'pdf')"  # corpus/extract.py: web pages and PDFs


class _DiskCorpus:
    """Chunks in SQLite (DiskStore) or Postgres (localrag.pg_store.PgStore, same SQL): nothing is loaded up front."""

    GREP_SCAN_LIMIT = 2000

    def __init__(self, store):
        self.store = store

    def chunk(self, chunk_id: str) -> dict | None:
        return self.store.chunk(chunk_id)

    def ids_with_prefix(self, prefix: str, limit: int = 2) -> list[str]:
        # Range on the chunk_id index: hex ids sort below the next character after "f"
        return [r[0] for r in self.store.query("SELECT chunk_id FROM chunks WHERE chunk_id >= ? AND chunk_id < ? "
                                               "LIMIT ?", (prefix, prefix + "g", limit))]

    def doc(self, doc_id: str) -> dict | None:
        rows = self.store.query("SELECT doc_id, title, kind, doc_type, kommun, kommun_code, url FROM chunks "
                                "WHERE doc_id = ? LIMIT 1", (doc_id,))
        return dict(rows[0]) if rows else None

    def doc_ids_ending(self, suffix: str, limit: int = 2) -> list[str]:
        # No index on the suffix (~0.3 s): only a fallback for an id read() could not resolve. Hex suffixes: no
        # LIKE wildcard in them
        return [r[0] for r in self.store.query("SELECT DISTINCT doc_id FROM chunks WHERE doc_id LIKE ? LIMIT ?",
                                               (f"%:{suffix}", limit))]

    def doc_chunk_ids(self, doc_id: str) -> list[str]:
        return [r[0] for r in self.store.query(
            "SELECT chunk_id FROM chunks WHERE doc_id = ? ORDER BY CAST(chunk_index AS INTEGER)", (doc_id,))]

    def doc_chunks(self, doc_id: str) -> list[dict]:
        # One query for the whole document: a query per chunk is a round trip each to the hosted corpus
        return [self.store._chunk(row) for row in self.store.query(
            "SELECT * FROM chunks WHERE doc_id = ? ORDER BY CAST(chunk_index AS INTEGER)", (doc_id,))]

    @staticmethod
    def _filters(doc_types: list[str] | None, title_contains: str | None) -> tuple[str, list]:
        sql, params = "", []
        if doc_types:
            sql += f" AND doc_type IN ({','.join('?' * len(doc_types))})"
            params += doc_types
        if title_contains:
            sql += " AND title LIKE ?"
            params.append(f"%{title_contains}%")
        return sql, params

    def documents(self, codes: set[str], doc_types: list[str] | None, title_contains: str | None) -> list[dict]:
        filters, params = self._filters(doc_types, title_contains)
        # MIN() of the document's columns (the same on all its chunks): Postgres wants every column aggregated
        sql = (f"SELECT doc_id, MIN(title) AS title, MIN(kind) AS kind, MIN(doc_type) AS doc_type, MIN(kommun) AS kommun, "
               f"MIN(kommun_code) AS kommun_code, MIN(url) AS url, COUNT(*) AS chunks FROM chunks "
               f"WHERE kind IN {LOCAL_KINDS} AND kommun_code IN ({','.join('?' * len(codes))}){filters}")
        return [dict(r) for r in self.store.query(sql + " GROUP BY doc_id ORDER BY MIN(title)", (*codes, *params))]

    def doc_type_counts(self, code: str) -> dict[str, int]:
        return {r[0]: r[1] for r in self.store.query(
            f"SELECT doc_type, COUNT(DISTINCT doc_id) FROM chunks WHERE kind IN {LOCAL_KINDS} AND kommun_code = ? "
            "GROUP BY doc_type", (code,))}

    def kommun_codes(self) -> list[str]:
        # From the store's summary (cached: summary.json next to the disk store, in memory for the corpus database)
        return sorted({row["kommun_code"] for row in self.store.summary() if row["kommun_code"]})

    def grep(self, regex: re.Pattern, scope: str, codes: set[str], limit: int, doc_types: list[str] | None = None,
             title_contains: str | None = None) -> tuple[int, list[tuple[dict, re.Match]]]:
        # Each branch on the (kind, kommun_code) index: "kind != 'law'" or "kind = 'law' OR kommun_code IN" scanned
        # the whole table with the regex (~5 s for a kommun-filtered grep instead of 0.25 s)
        local = f"kind IN {LOCAL_KINDS}"
        if codes:
            local += f" AND kommun_code IN ({','.join('?' * len(codes))})"
        filters, filter_params = self._filters(doc_types, title_contains)
        local += filters
        if filters and scope != "law":
            scope = "kommun"  # a document filter leaves the statutes out
        where = [{"law": "kind = 'law'", "kommun": local}.get(scope, f"(kind = 'law' OR ({local}))")]
        params: list = (list(codes) + filter_params) if scope != "law" else []
        condition, pattern = self.store.regexp("(header || ' ' || text)", regex.pattern)
        where.append(condition)
        params.append(pattern)
        # The count is capped: an unfiltered regex over the whole corpus scans every row once
        rows = self.store.query(f"SELECT * FROM chunks WHERE {' AND '.join(where)} LIMIT {self.GREP_SCAN_LIMIT}",
                                tuple(params))
        hits = []
        for row in rows[:limit]:
            chunk = self.store._chunk(row)
            match = regex.search(" ".join(chunk_text(chunk).split()))
            if match:
                hits.append((chunk, match))
        return len(rows), hits

    def law_hits(self, wanted: str, section: str) -> list[dict]:
        rows = self.store.query("SELECT * FROM chunks WHERE kind = 'law' AND lower(title) LIKE ? AND section = ?",
                                (f"%{wanted}%", section))
        return [self.store._chunk(r) for r in rows]

    def law_titles(self) -> list[str]:
        return [r[0] for r in self.store.query("SELECT DISTINCT title FROM chunks WHERE kind = 'law' ORDER BY title")]

    def law_chunks(self, title: str) -> list[dict]:
        return [self.store._chunk(r) for r in self.store.query("SELECT * FROM chunks WHERE kind = 'law' AND title = ?",
                                                               (title,))]


# A property designation's block and unit ("Kvarngärdet 10:2"): never an area, even when only the area matches
PROPERTY_NUMBER = re.compile(r"\b\d+:\d+\b")
# What Nominatim calls an area rather than one site (its addresstype; a street comes as its road class, e.g.
# "residential"): one point's plans are not the area's rules
AREA_KINDS = {"country", "state", "region", "county", "municipality", "city", "town", "village", "hamlet", "suburb",
              "city_district", "district", "borough", "quarter", "neighbourhood", "locality", "postcode",
              "road", "residential", "living_street", "pedestrian", "service", "unclassified", "tertiary", "secondary",
              "primary", "trunk", "motorway"}


def _search_places(query: str) -> list[dict]:
    from place.geocode import search_places

    return search_places(query)


def _build_profile(lat: float, lon: float) -> dict:
    from place.profile import build_profile

    return build_profile(lat, lon)


class CorpusTools:
    """The agent's tools over one corpus: each public method below that TOOL_SCHEMAS names is a tool and returns a
    ToolResult. `retriever` gives the search and, through its store or its chunks, the corpus the other tools read."""

    def __init__(self, retriever):
        self.retriever = retriever
        self.corpus = _DiskCorpus(retriever.store) if hasattr(retriever, "store") else _MemoryCorpus(retriever.chunks)
        self.municipalities = json.loads(MUNICIPALITIES_PATH.read_text(encoding="utf-8"))
        self._plan_registry: dict[str, list[dict]] | None = None
        self._kommuner: list[str] | None = None

    def corpus_kommuner(self) -> list[str]:
        """Codes of the kommuner the corpus has documents of: (almost) all 290 in the national corpus, a few in a
        snapshot such as the Neon demo (the gazetteer still knows all 290)."""
        if getattr(self, "_kommuner", None) is None:
            self._kommuner = self.corpus.kommun_codes()
        return self._kommuner

    def get_chunk(self, chunk_id: str) -> dict | None:
        """A chunk by id; a truncated id (8-15 hex characters, the model sometimes drops some) is resolved
        when it is the prefix of exactly one chunk id."""
        chunk = self.corpus.chunk(chunk_id)
        if chunk is not None or not 8 <= len(chunk_id) < 16:
            return chunk
        matches = self.corpus.ids_with_prefix(chunk_id)
        return self.corpus.chunk(matches[0]) if len(matches) == 1 else None

    def warm_up(self) -> None:
        """Load the query embedding model now (lazy otherwise: ~20-30 s on the first search)."""
        embedder = getattr(self.retriever, "embedder", None)
        if embedder is not None:
            embedder.embed_query("bygglov")

    # --- helpers ------------------------------------------------------------------

    @staticmethod
    def _source(chunk: dict) -> str:
        """Where a chunk is from, as a result line names it: the statute's title, or the kommun and the document's."""
        return chunk["title"] if chunk["kind"] == "law" else f"{chunk.get('kommun')} – {chunk['title']}"

    @staticmethod
    def _version(chunk: dict | None) -> str:
        """Which version of its document a chunk is (AID-127): the plan stage and the day it was fetched, ", stage
        adopted, fetched 2026-10-23"; "" when the corpus has neither. Lets the agent tell a draft from an adopted plan
        and an older copy from a newer one."""
        labels = [f"stage {chunk['plan_stage']}" if (chunk or {}).get("plan_stage") else "",
                  f"fetched {str(chunk['fetched_at'])[:10]}" if (chunk or {}).get("fetched_at") else ""]
        return "".join(f", {label}" for label in labels if label)

    def _line(self, chunk: dict, snippet: str | None = None) -> str:
        text = snippet if snippet is not None else " ".join(chunk["text"].split())[:SNIPPET]
        where = chunk["section"] if chunk["kind"] == "law" else (chunk.get("section") or "")
        return (f"[c:{chunk['chunk_id']}] {self._source(chunk)}{f' | {where}' if where else ''} "
                f"(doc {chunk['doc_id']}{self._version(chunk)})\n    {text}")

    def _doc_id(self, doc_id: str | None) -> str | None:
        """The doc_id as stored: the model sometimes drops the 'pdf:' / 'page:' prefix ('0115:be42...') or copies the
        "(doc pdf:...)" of the tool output with its "doc " (14 stored reads, found by agentic.replay)."""
        doc_id = re.sub(r"^doc[: ]", "", (doc_id or "").strip().strip("[]()")).strip()  # also "doc:page:..."
        if re.fullmatch(r"\d{4}:\w+", doc_id):
            return next((f"{kind}:{doc_id}" for kind in ("pdf", "page") if self.corpus.doc(f"{kind}:{doc_id}")), doc_id)
        # Only the hash of 'page:0115:7e86b453f43e469e', often written as a chunk id ('c:7e86b453f43e469e')
        if re.fullmatch(r"[0-9a-f]{16}", doc_id) and self.corpus.doc(doc_id) is None:
            matches = self.corpus.doc_ids_ending(doc_id)
            if len(matches) == 1:
                return matches[0]
        return doc_id or None

    def _kommun_codes(self, kommun: str | None) -> list[str] | None:
        if not kommun:
            return None
        if re.fullmatch(r"\d{4}", kommun.strip()):
            return [kommun.strip()]
        codes = detect_kommuner(kommun) or detect_kommuner(kommun.title())
        return codes or None

    # --- tools --------------------------------------------------------------------

    def find_kommun(self, place: str) -> ToolResult:
        """The kommuner a place name (kommun, town, village) can mean, the one named outright first, each with its
        code, county, website and the documents the corpus holds of it by type. A lookup: its lines cannot be cited
        and it returns no chunk ids. not_found when no kommun matches, with what to try."""
        codes = detect_kommuner(place) or detect_kommuner(place.title()) or self.retriever.places.detect(place)
        if not codes:
            return _failed("not_found", f"No kommun found for '{place}'. Try the kommun name or a nearby town.")
        # "Kårsta, Vallentuna": the kommun named outright first, not the other kommun that has a Kårsta
        names = {m["code"]: m["short_name"] for m in self.municipalities}
        named = [c for c in codes if names.get(c) and re.search(rf"\b{re.escape(names[c])}\b", place, re.IGNORECASE)]
        codes = named + [c for c in codes if c not in named]
        lines = []
        for code in codes:
            kommun = next((m for m in self.municipalities if m["code"] == code), None)
            by_type = self.corpus.doc_type_counts(code)
            held = (f"{sum(by_type.values())} documents in the corpus: {by_type}" if by_type else
                    "no documents in this corpus (only the statutes apply to it here)")
            lines.append(f"{kommun_label(code)} – {kommun['county'] if kommun else ''}, website "
                         f"{kommun['website'] if kommun else '?'}; {held}")
        return ToolResult("\n".join(lines))

    @staticmethod
    def _filter_note(doc_types: list[str] | None, title_contains: str | None) -> str:
        parts = ([f"doc_types {', '.join(doc_types)}"] if doc_types else []) + \
                ([f"title contains '{title_contains}'"] if title_contains else [])
        return f"; documents: {'; '.join(parts)}" if parts else ""

    def search(self, query: str, scope: str = "all", kommun: str | None = None, k: int = SEARCH_K, doc_types=None,
               title_contains: str | None = None) -> ToolResult:
        """Semantic search (Swedish query works best). scope: law | kommun | all. doc_types / title_contains narrow
        the kommun documents searched (not the statutes). At most `k` hits per pool (SEARCH_K by default, never more
        than SEARCH_MAX_K), each tagged [c:<id>].

        Guarantees (#153):
        - a scope other than law, kommun or all: bad_args naming the three, never read as 'all';
        - a `kommun` no kommun matches: not_found naming find_kommun, never a search over every kommun. With
          scope='law' the kommun is not needed and is ignored;
        - no hit: the text says "No results." and what to try (other Swedish terms, grep, fewer filters). Not a
          failure: error stays ""."""
        scope = scope or "all"
        if scope not in SCOPES:
            return _not_one_of("search", "scope", scope, SCOPES)
        k = _capped(k, SEARCH_K, SEARCH_MAX_K)
        try:
            types = parse_doc_types(doc_types)
        except ValueError as exc:
            return _failed("bad_args", str(exc))
        title_contains = _words(title_contains)
        codes = self._kommun_codes(kommun)
        if kommun and not codes and scope != "law":
            return _unknown_kommun(kommun)
        # Hybrid when a BM25 index is available: exact Swedish wording ("20 meter", plan names) that the
        # embedding model ranks low still comes up
        hybrid = "stem" in self.retriever.bm25
        filters = {"doc_types": types, "title_contains": title_contains} if types or title_contains else {}
        result = self.retriever.search(query, query_sv=query, k=k, mode="hybrid" if hybrid else "dense",
                                       dense_lang="sv", bm25_mode="stem" if hybrid else None,
                                       kommuner=codes if codes is not None else "auto", **filters)
        lines, ids = [], []
        for pool in {"law": ["law"], "kommun": ["local"], "all": ["law", "local"]}[scope]:
            for hit in result[pool]:
                lines.append(self._line(hit.chunk))
                ids.append(hit.chunk["chunk_id"])
        header = (f"kommun filter: {', '.join(kommun_label(c) for c in result['kommuner']) or 'none'}"
                  + self._filter_note(types, title_contains))
        nothing = ("No results. Try other Swedish terms, grep for an exact word, or a wider call (another scope, no "
                   "doc_types / title_contains); find_kommun shows what the corpus holds for a kommun.")
        return ToolResult(header + "\n" + ("\n".join(lines) or nothing), ids)

    def grep(self, pattern: str, kommun: str | None = None, scope: str = "all", max_results: int = GREP_RESULTS,
             doc_types=None, title_contains: str | None = None, output: str = "chunks") -> ToolResult:
        """Case-insensitive regex over chunk texts: exact terms, plan numbers, property designations.
        output='documents': which documents match and how often (one line each) instead of the passages. Shows
        `max_results` passages or documents (GREP_RESULTS by default, never more than GREP_MAX_RESULTS), each tagged
        [c:<id>]. Needs a kommun, or scope='law'.

        Guarantees (#153):
        - an empty or blank pattern, a scope other than law, kommun or all, an output other than chunks or
          documents: bad_args naming what is accepted, never read as the default;
        - with scope='law' the kommun is not needed and is ignored, also one no kommun matches;
        - the first line starts "<n> matching chunks"; "<n> matching chunks or more" when the count stopped at the
          corpus's scan limit (_DiskCorpus.GREP_SCAN_LIMIT);
        - more matching chunks than shown: the text says "<n> more not shown" and how to reach them (max_results up to
          its cap, a narrower pattern or filter, output='documents');
        - no match: the first line starts "0 matching chunks" and the text says what to try (search for the meaning,
          another spelling). Not a failure: error stays ""."""
        scope, output = scope or "all", output or "chunks"
        if scope not in SCOPES:
            return _not_one_of("grep", "scope", scope, SCOPES)
        if output not in GREP_OUTPUTS:
            return _not_one_of("grep", "output", output, GREP_OUTPUTS)
        if not (pattern or "").strip():
            return _failed("bad_args", "Bad arguments for grep: the pattern is empty.")
        try:
            regex = re.compile(pattern, re.IGNORECASE)
            types = parse_doc_types(doc_types)
        except (re.error, ValueError) as exc:
            return _failed("bad_args", f"Invalid regex: {exc}" if isinstance(exc, re.error) else str(exc))
        title_contains = _words(title_contains)
        codes = set(self._kommun_codes(kommun) or [])
        if kommun and not codes and scope != "law":
            return _unknown_kommun(kommun)
        # A regex over the whole corpus scans 349k chunks (12-28 s): grep needs a kommun, or the laws only
        if not codes and scope != "law":
            return _failed("bad_args", "grep needs a kommun (name or 4-digit code), or scope='law' for the statutes only. "
                              "To search every kommun, use search.")
        max_results = _capped(max_results, GREP_RESULTS, GREP_MAX_RESULTS)
        by_document = output == "documents"
        total, hits = self.corpus.grep(regex, scope, codes, _DiskCorpus.GREP_SCAN_LIMIT if by_document else max_results,
                                       types, title_contains)
        note = self._filter_note(types, title_contains)
        count_is_a_floor = total >= _DiskCorpus.GREP_SCAN_LIMIT
        counted = f"{total} matching chunks{' or more' if count_is_a_floor else ''}"
        nothing = ("No match. Check the spelling, try a looser pattern (a word stem, alternatives with |), drop doc_types "
                   "/ title_contains, or use search to find it by meaning.")
        narrow = (f"raise max_results (max {GREP_MAX_RESULTS}), narrow the pattern, or keep to some documents (doc_types, "
                  "title_contains)")
        if by_document:
            documents: dict[str, list] = {}
            for chunk, match in hits:
                documents.setdefault(chunk["doc_id"], []).append((chunk, match))
            ranked = sorted(documents.values(), key=len, reverse=True)[:max_results]
            lines, ids = [], []
            for matches in ranked:
                chunk, match = matches[0]
                text = " ".join(chunk_text(chunk).split())
                start = max(0, match.start() - 60)
                lines.append(f"{chunk['doc_id']} | {chunk.get('doc_type') or 'law'} | {self._source(chunk)} | "
                             f"{len(matches)} matching chunk(s), first [c:{chunk['chunk_id']}] …{text[start:start + 160]}…")
                ids.append(chunk["chunk_id"])
            if len(documents) > len(lines):
                lines.append(f"{len(documents) - len(lines)} more documents not shown: {narrow}.")
            return ToolResult(f"{counted} in {len(documents)} documents{note} (showing {len(ranked)}, most "
                              f"matches first):\n" + ("\n".join(lines) or nothing), ids)
        lines, ids = [], []
        for chunk, match in hits:
            text = " ".join(chunk_text(chunk).split())
            start = max(0, match.start() - 150)
            lines.append(self._line(chunk, "…" + text[start:start + SNIPPET] + "…"))
            ids.append(chunk["chunk_id"])
        if total > len(ids):
            lines.append(f"{total - len(ids)}{' or' if count_is_a_floor else ''} more not shown: "
                         f"{narrow}; output='documents' shows which documents hold them.")
        return ToolResult(f"{counted}{note} (showing {len(ids)}):\n" + ("\n".join(lines) if ids else nothing), ids)

    def list_documents(self, kommun: str, doc_type=None, title_contains: str | None = None, limit: int = LIST_PAGE,
                       offset: int = 0, doc_types=None) -> ToolResult:
        """A kommun's documents by title, `limit` per page (LIST_PAGE by default, never more than LIST_MAX_PAGE) from
        `offset`; the first line says how many there are, which are shown and the offset of the next page. `doc_type` is the old name of
        `doc_types`, kept for stored calls and not told to the agent. A listing: its lines cannot be cited and it
        returns no chunk ids.

        Guarantees (#153):
        - a `kommun` no kommun matches: not_found naming find_kommun;
        - the filter matches no document: the first line starts "0 documents" and the text says how many documents
          of each type the corpus holds of the kommun. Not a failure: error stays "";
        - an offset at or past the number of matching documents, when there are some: bad_args saying how many
          there are."""
        codes = set(self._kommun_codes(kommun) or [])
        if not codes:
            return _unknown_kommun(kommun)
        try:
            types = parse_doc_types(doc_types or doc_type)
        except ValueError as exc:
            return _failed("bad_args", str(exc))
        title_contains = _words(title_contains)
        docs = self.corpus.documents(codes, types, title_contains)
        if not docs:
            held = {doc_type: count for code in sorted(codes) for doc_type, count in self.corpus.doc_type_counts(code).items()}
            asked = self._filter_note(types, title_contains).removeprefix("; documents: ")
            return ToolResult(f"0 documents{f' ({asked})' if asked else ''}. " + (
                f"The corpus holds of this kommun: {held}. Change or drop the filter." if held else
                "The corpus holds no document of this kommun: only the statutes apply to it here."))
        offset, limit = max(0, int(offset or 0)), _capped(limit, LIST_PAGE, LIST_MAX_PAGE)
        if offset >= len(docs):
            return _failed("bad_args", f"Bad arguments for list_documents: offset {offset} is past the end, there are "
                                       f"{len(docs)} documents (offsets 0-{len(docs) - 1}).")
        lines = [f"{d['doc_id']} | {d['doc_type']} | {d['kind']} | {d['title'][:110]} ({d['chunks']} chunks)"
                 for d in docs[offset:offset + limit]]
        more = _next_page(offset, limit, len(docs))
        return ToolResult(f"{len(docs)} documents (showing {offset + 1}-{offset + len(lines)}{more}). doc_types: "
                          f"{', '.join(DOC_TYPES)}\n" + "\n".join(lines))

    def read(self, chunk_id: str | None = None, doc_id: str | None = None, start: int = 0,
             count: int = READ_CHUNKS) -> ToolResult:
        """Read a chunk with its neighbours, or a document from chunk position `start`: `count` chunks (READ_CHUNKS by
        default, never more than READ_MAX_CHUNKS) and at most READ_LIMIT characters, each chunk tagged [c:<id>] with
        its position.

        Guarantees (#153):
        - neither chunk_id nor doc_id: bad_args saying one of them is needed;
        - a call that succeeds returns at least one chunk, also one longer than READ_LIMIT;
        - when the document has chunks after the last one shown, the text ends with the call that continues,
          "More to read: read(doc_id='<doc_id>', start=<position>)"; following it reads every chunk once;
        - an id the corpus does not hold: unknown_id, saying where a chunk_id comes from (as printed, [c:<id>]) and
          that the doc_id comes from search, grep or list_documents."""
        if not chunk_id and not doc_id:
            return _failed("bad_args", "Bad arguments for read: give a chunk_id (the [c:<id>] of a tool result) or a "
                                       "doc_id.")
        if not chunk_id and doc_id and self.corpus.doc(self._doc_id(doc_id)) is None:
            chunk_id, doc_id = doc_id, None  # a chunk id passed as doc_id ("c:371d66b20e844cf5")
        if chunk_id:
            # The model copies ids as the tools print them ("[c:<id>]", "doc page:..."), passes a doc_id here, or
            # glues a chunk id to a doc prefix ("page:0305:<chunk id>"); agentic.replay checks these forms
            chunk_id = re.sub(r"^doc[: ]", "", chunk_id.strip().strip("[]")).removeprefix("c:").strip()
            chunk = self.get_chunk(chunk_id)
            if chunk is None:
                chunk = next((c for c in map(self.corpus.chunk, re.findall(r"(?<![0-9a-f])[0-9a-f]{16}(?![0-9a-f])",
                                                                           chunk_id)) if c), None)
            if chunk is None and self.corpus.doc(self._doc_id(chunk_id)) is not None:
                doc_id = chunk_id
            elif chunk is None and doc_id:
                pass  # a stale or invented chunk id next to a valid doc_id: read the document
            elif chunk is None:
                return _failed("unknown_id", f"Unknown chunk_id {chunk_id}: copy the 16 characters of a [c:<id>] a "
                                             "tool result showed, or pass the document's doc_id.")
            else:
                doc_id = chunk["doc_id"]
                ids = self.corpus.doc_chunk_ids(doc_id)
                start = max(0, ids.index(chunk["chunk_id"]) - 1)
                count = max(int(count or 3), 3)
        doc_id = self._doc_id(doc_id)
        doc = self.corpus.doc(doc_id) if doc_id else None
        if doc is None:
            return _failed("unknown_id", f"Unknown doc_id {doc_id}: copy it from a tool result, the (doc <id>) of search "
                                         "and grep or the first column of list_documents.")
        ids = self.corpus.doc_chunk_ids(doc_id)
        start = max(0, int(start or 0))
        if start >= len(ids):
            return _failed("bad_args", f"{doc_id} has {len(ids)} chunks (positions 0-{len(ids) - 1}); start {start} is past the end.")
        selected = ids[start:start + _capped(count, READ_CHUNKS, READ_MAX_CHUNKS)]
        parts, size = [], 0
        for position, chunk_id_ in enumerate(selected, start=start):
            text = chunk_text(self.corpus.chunk(chunk_id_))
            if parts and size + len(text) > READ_LIMIT:
                break
            parts.append(f"--- [c:{chunk_id_}] position {position}/{len(ids)}\n{text}")
            size += len(text)
        shown = selected[:len(parts)]
        if start + len(shown) < len(ids):
            parts.append(f"More to read: read(doc_id={doc_id!r}, start={start + len(shown)})")
        header = (f"{doc['title']} ({doc.get('kommun') or 'law'}, {doc['doc_type']}, {len(ids)} chunks"
                  f"{self._version(self.corpus.chunk(ids[0]))}{', url ' + doc['url'] if doc.get('url') else ''})")
        return ToolResult(header + "\n" + "\n".join(parts), shown)

    def law_section(self, law: str, section: str) -> ToolResult:
        """Exact statute text, e.g. law='PBL', section='9 kap. 4 §', every chunk of the section tagged [c:<id>].
        `law` is an abbreviation (LAW_ALIASES) or words of the title, with or without Swedish diacritics, in either
        form ('Miljobalken' for 'miljöbalken', #153). not_found names the laws there are, or the law it took `law`
        for, and how sections are written."""
        wanted = _fold(_ALIASES.get(_fold(law.strip()), law.strip()))
        # Match on the title without diacritics, then query by that exact title
        titles = [t for t in self.corpus.law_titles() if wanted in _fold(t)]
        normalized = normalize_section(section)
        hits = [hit for title in titles for hit in self.corpus.law_hits(title.lower(), normalized)]
        if not hits:
            hint = ""
            if titles and titles[0].startswith("Plan- och bygglag") and normalized.startswith("9 kap."):
                hint = (" PBL 9 kap. was renumbered by SFS 2025:974 (bygglov 9 kap. 56-57 §, liten avvikelse 60-61 §, "
                        "förhandsbesked 74 §): find the provision by its wording with search or grep.")
            known = f"Laws: {self.corpus.law_titles()}." if not titles else f"'{law}' = {', '.join(titles)}."
            return _failed("not_found", f"No section '{normalized}' in '{law}'. {known} Sections look like '9 kap. 4 §' or "
                              f"'13 §' (laws without chapters).{hint}")
        text = "\n\n".join(f"[c:{c['chunk_id']}] {chunk_text(c)}" for c in hits)
        return ToolResult(text + self._cross_references(hits[0]["title"], hits[0]["section"]), [c["chunk_id"] for c in hits])

    def _cross_references(self, title: str, section: str) -> str:
        """The lines law_section adds (AID-126): the sections of the same law this section refers to, and those that
        refer to it, where exceptions, conditions and rules that bring a requirement back usually sit. Empty when
        there are none."""
        sections = self._law_index(title)
        target = _section_key(section)
        if target is None or section not in sections:
            return ""
        chapter, key = target

        def within(ref, place) -> bool:
            return ref[0] == place[0] and (ref[1] is None or ref[1] <= place[1] <= ref[2])

        # A reference to the whole chapter counts for the sections it reaches, not as a list of every section
        own = [ref for ref in sections[section][1] if ref[1] is not None]
        refers = [name for name, (place, _) in sections.items() if name != section
                  and any(within(ref, place) for ref in own)]
        # those naming this section first: a long list of whole-chapter references would cut them off
        naming = [name for name, (_, refs) in sections.items() if name != section
                  and any(ref[1] is not None and within(ref, (chapter, key)) for ref in refs)]
        whole = [name for name, (_, refs) in sections.items() if name != section and name not in naming
                 and any(within(ref, (chapter, key)) for ref in refs)]
        lines = []
        if refers:
            lines.append(f"Refers to: {_names(refers)}.")
        if naming or whole:
            lines.append(f"Referred to by: {_names(naming + whole)} (they may add exceptions or conditions, or bring "
                         "a requirement back).")
        return "\n\n" + "\n".join(lines) if lines else ""

    def _law_index(self, title: str) -> dict[str, tuple]:
        """Each section of a law, in law order: {section: ((chapter, key), references)}, built once per law."""
        cache = self.__dict__.setdefault("_law_indexes", {})
        if title not in cache:
            texts: dict[str, list[str]] = defaultdict(list)
            for chunk in self.corpus.law_chunks(title):
                texts[chunk.get("section") or ""].append(chunk.get("text") or "")
            places = {name: place for name in texts if (place := _section_key(name))}
            order = sorted(places, key=lambda name: (_chapter_number(places[name][0]), places[name][1]))
            cache[title] = {name: (places[name], _references(" ".join(texts[name]), places[name][0])) for name in order}
        return cache[title]

    def read_plan(self, doc_ids, section: str | None = None, start: int = 0) -> ToolResult:
        """The documents of a plan as one text in reading order: `doc_ids` in the order given (a list, one id or a
        comma-separated string, written as read accepts them), each document's chunks in chunk order, every chunk
        tagged [c:<id>] with its position in what is being read. At most PLAN_READ_LIMIT characters per call, never
        less than one chunk; when more remains the text ends with the call that continues from position `start`, so
        repeating it reads every chunk once. `section`: only the chunks whose heading contains these words
        (case-insensitive). Without `section` each document's headings are listed first.

        Reads the corpus store only: no local file, snapshot, link table or plan registry, so it works on an install
        that has nothing but the hosted corpus (ADR-0010). An id the corpus does not hold is named in the text and
        skipped. Errors, as ToolResult.error: bad_args (no ids, or `start` past the end), unknown_id (no id is in the
        corpus; the text says to copy the ids as the pinned place lists them, or to find the plan's documents with
        list_documents, #153), not_found (no heading contains `section`; the text lists the headings there are)."""
        written = [doc_ids] if isinstance(doc_ids, str) else list(doc_ids or [])
        ids = list(dict.fromkeys(self._doc_id(part) for item in written for part in str(item).split(",") if part.strip()))
        if not ids:
            return _failed("bad_args", "read_plan needs doc_ids, as the pinned place lists them.")
        documents = {doc_id: chunks for doc_id in ids if (chunks := self.corpus.doc_chunks(doc_id))}
        if not documents:
            return _failed("unknown_id", f"Not in the corpus: {', '.join(ids)}. Pass the doc_ids as the pinned place "
                                         "lists them; list_documents(doc_types=['detaljplan']) shows the plan documents "
                                         "the corpus holds of a kommun.")
        words = (section or "").strip().lower()
        wanted = [chunk for chunks in documents.values() for chunk in chunks
                  if not words or words in (chunk.get("section") or "").lower()]
        if not wanted:
            return _failed("not_found", f"No heading contains '{section}'. {_headings(documents)}")
        start = max(0, int(start or 0))
        if start >= len(wanted):
            return _failed("bad_args", f"{len(wanted)} chunks to read (positions 0-{len(wanted) - 1}); start {start} is "
                                       "past the end.")
        missing = [doc_id for doc_id in ids if doc_id not in documents]
        parts = [f"Not in the corpus, skipped: {', '.join(missing)}."] if missing else []
        if not words and start == 0:
            parts.append(_headings(documents))
        shown, size, current = [], 0, None
        for position, chunk in enumerate(wanted[start:], start=start):
            text = chunk_text(chunk)
            if shown and size + len(text) > PLAN_READ_LIMIT:
                break
            if chunk["doc_id"] != current:
                current = chunk["doc_id"]
                url = f", url {chunk['url']}" if chunk.get("url") else ""
                parts.append(f"=== {chunk.get('title')} ({current}{url})")
            heading = f" | {chunk['section']}" if chunk.get("section") else ""
            parts.append(f"--- [c:{chunk['chunk_id']}] position {position}/{len(wanted)}{heading}\n{text}")
            shown.append(chunk["chunk_id"])
            size += len(text)
        following = start + len(shown)
        if following < len(wanted):
            within = f", section={section!r}" if words else ""
            parts.append(f"More to read: read_plan(doc_ids={list(documents)}{within}, start={following})")
        return ToolResult("\n".join(parts), shown)

    def _plans(self) -> dict[str, list[dict]]:
        """The plan registry (corpus.plans), by kommun code; loaded on first use."""
        if self._plan_registry is None:
            registry: dict[str, list[dict]] = defaultdict(list)
            if PLANS_PATH.exists():
                for line in PLANS_PATH.open(encoding="utf-8"):
                    plan = json.loads(line)
                    registry[plan["kommun_code"]].append(plan)
            self._plan_registry = registry
        return self._plan_registry

    @staticmethod
    def _plan_page(plan: dict) -> str:
        """The web page of a plan, as a document read can open."""
        page = plan.get("page") or {}
        return f"web page {page['doc_id']}" if page.get("doc_id") else ""

    @staticmethod
    def _plan_topics(plan: dict) -> list[str]:
        """The topics the plan's provisions are on, sorted."""
        return sorted({topic for rule in plan["provisions"] for topic in rule["topics"]})

    def _plan_line(self, plan: dict) -> str:
        """A plan as the plans tool lists it: id, name, status, rules and topics, then its first PLAN_DOCUMENTS
        documents and how many were left out, or its web page."""
        topics = self._plan_topics(plan)
        roles = ", ".join(f"{d['role']}{' (scanned)' if d['scanned'] else ''} {d['doc_id']}"
                          for d in plan["documents"][:PLAN_DOCUMENTS])
        if len(plan["documents"]) > PLAN_DOCUMENTS:
            roles += f", +{len(plan['documents']) - PLAN_DOCUMENTS} more (plan_rules lists them)"
        date = f" laga kraft {plan['laga_kraft']}" if plan.get("laga_kraft") else ""
        return (f"{plan['plan_id']} | {plan['name'][:90]} | {plan['status']}{date}"
                f"{' | nr ' + plan['plan_number'] if plan.get('plan_number') else ''} | "
                f"{len(plan['provisions'])} rules {topics if topics else ''} | "
                f"{roles or self._plan_page(plan) or 'no document in the corpus'}")

    def plans(self, kommun: str, query: str | None = None, status: str | None = None, limit: int = PLANS_PAGE,
              offset: int = 0) -> ToolResult:
        """The kommun's detaljplaner from the registry, filtered by words of the name / document titles: `limit` plans
        per page (PLANS_PAGE by default, never more than PLANS_MAX_PAGE) from `offset`, plans with provisions and
        plans in force first. A listing: its lines cannot be cited and it returns no chunk ids.

        Guarantees (#153):
        - the first line reads "<n> of <m> plans (showing <a>-<b>; next page: offset=<k>; ...": n matching of the m
          the registry holds of the kommun, without the next-page part on the last page. Following the offsets lists
          every matching plan once;
        - a `kommun` no kommun matches: not_found naming find_kommun;
        - a status other than in_force, adopted, review, consultation, in_progress or unknown: bad_args naming them.
          'all' and 'any' mean no filter;
        - no plan matches: the first line starts "0 of <m> plans" and the text says what to try (fewer words,
          list_documents). Not a failure: error stays "";
        - an offset at or past the number of matching plans, when there are some: bad_args saying how many there are;
        - a plan line shows at most PLAN_DOCUMENTS of its documents, then "+<n> more" for the rest (plan_rules
          lists them all);
        - a plan with no PDF shows the doc_id of its web page instead."""
        codes = self._kommun_codes(kommun)
        if not codes:
            return _unknown_kommun(kommun)
        status = _choice(status)
        if status and status not in PLAN_STATUSES:
            return _not_one_of("plans", "status", status, PLAN_STATUSES)
        found = [plan for code in codes for plan in self._plans().get(code, [])]
        if not found:
            return _failed("no_data", "No plan registry for this kommun; use list_documents(doc_types=['detaljplan']).")
        words = [w for w in (query or "").lower().split() if len(w) > 1]
        def haystack(plan: dict) -> str:
            return " ".join([plan["name"], plan.get("plan_number") or ""] + [d.get("title") or "" for d in plan["documents"]]).lower()
        matching = [p for p in found if all(w in haystack(p) for w in words) and (not status or p["status"] == status)]
        if not matching:
            return ToolResult(f"0 of {len(found)} plans match. Try fewer or other words of the plan or area name, without "
                              "status; a plan the registry lacks may still have documents: "
                              "list_documents(doc_types=['detaljplan'], title_contains=...) or grep its name.")
        offset, limit = max(0, int(offset or 0)), _capped(limit, PLANS_PAGE, PLANS_MAX_PAGE)
        if offset >= len(matching):
            return _failed("bad_args", f"Bad arguments for plans: offset {offset} is past the end, {len(matching)} plans "
                                       f"match (offsets 0-{len(matching) - 1}).")
        ordered = sorted(matching, key=lambda p: (not p["provisions"], p["status"] != "in_force", p["name"]))
        lines = [self._plan_line(plan) for plan in ordered[offset:offset + limit]]
        more = _next_page(offset, limit, len(matching))
        return ToolResult(f"{len(matching)} of {len(found)} plans (showing {offset + 1}-{offset + len(lines)}{more}; "
                          f"status: {', '.join(PLAN_STATUSES)}):\n" + "\n".join(lines))

    @staticmethod
    def _provision_line(rule: dict) -> str:
        """A provision as plan_rules lists it: its citation tag, code, text and law reference, " *" when the wording
        is the plankarta's standard one. The ~2 % of the registry's provisions tied to no chunk (their plankarta has
        no text in the corpus) carry no tag and say where to check them."""
        tag = f"[c:{rule['chunk_id']}] " if rule.get("chunk_id") else ""
        unsourced = "" if rule.get("chunk_id") else (f" (no source id: check it on {rule.get('doc_id') or 'the plankarta'} "
                                                     "with view_pdf_page before stating it)")
        return (f"{tag}{rule['code'] + ': ' if rule['code'] else ''}{rule['text']}"
                f"{' (' + rule['law_ref'] + ')' if rule.get('law_ref') else ''}{'' if rule.get('exact', True) else ' *'}"
                f"{unsourced}")

    def plan_rules(self, plan_id: str, topic: str | None = None) -> ToolResult:
        """A plan's planbestämmelser as extracted from its plankarta (or planbeskrivning), each tagged with the chunk
        it was read from, after the plan's status and its documents (the doc_id of its web page too, when it has one).

        Guarantees (#153):
        - a topic that is not one of corpus.plans.TOPICS: bad_args naming them. 'all' and 'any' mean no filter;
        - a topic none of the plan's provisions has, in a plan that has provisions: not_found, naming the topics its
          provisions do have. Never the text of a plan without provisions;
        - a plan without provisions: no_data, "No provisions extracted ...", as before;
        - a provision the registry ties to no chunk: listed without a [c:...] tag and marked "(no source id: ...)"
          with where to check it; chunk_ids holds real ids only."""
        plan = next((p for plans in self._plans().values() for p in plans if p["plan_id"] == plan_id), None)
        if plan is None:
            return _failed("unknown_id", f"Unknown plan_id {plan_id}; get ids from the plans tool.")
        topic = _choice(topic)
        if topic and topic not in TOPICS:
            return _not_one_of("plan_rules", "topic", topic, TOPICS)
        rules = [r for r in plan["provisions"] if not topic or topic in r["topics"]]
        docs = "\n".join([f"  {d['role']}: {d['doc_id']} {d.get('title') or ''}{' (scanned, see view_pdf_page)' if d['scanned'] else ''}"
                          for d in plan["documents"]] + [f"  {page}" for page in [self._plan_page(plan)] if page])
        header = (f"{plan['name']} ({plan['kommun']}), status {plan['status']}"
                  f"{', laga kraft ' + plan['laga_kraft'] if plan.get('laga_kraft') else ''}\nDocuments:\n{docs or '  none'}\n")
        if not plan["provisions"]:
            how = ("read the plankarta (read / view_pdf_page) or the planbeskrivning" if plan["documents"] else
                   "the corpus holds no plankarta of this plan, read what is listed above with read")
            return _failed("no_data", header + f"No provisions extracted (scanned map or none in the text): {how}.")
        if not rules:
            topics = ", ".join(self._plan_topics(plan)) or "none"
            return _failed("not_found", header + f"None of this plan's {len(plan['provisions'])} provisions is on '{topic}' "
                                                 f"(its topics: {topics}): call plan_rules without topic to see them all.")
        lines = [self._provision_line(rule) for rule in rules]
        note = ("\nCodes (e1, f2, h1, B...) apply to the map areas carrying them: which area of the map has which code "
                "is only on the plankarta (view_pdf_page). * = standard wording quoted from the plankarta, the chunk "
                "cited is the plankarta.")
        of = f" (topic {topic}, of {len(plan['provisions'])} in the plan)" if topic else ""
        return ToolResult(header + f"{len(rules)} provisions:{of}\n" + "\n".join(lines) + note,
                          list(dict.fromkeys(r["chunk_id"] for r in rules if r.get("chunk_id"))))

    def _code_definitions(self, doc_id: str) -> dict[str, tuple[str, str | None]]:
        """code -> (provision text, chunk id of the legend line), from the plan registry entry of this plankarta."""
        for plans in self._plans().values():
            for plan in plans:
                if any(d["doc_id"] == doc_id for d in plan["documents"]):
                    return {r["code"]: (r["text"], r.get("chunk_id")) for r in plan["provisions"] if r.get("code")}
        return {}

    def _pdf_file(self, doc_id: str):
        """The PDF's local file; downloaded from its original URL when this install has no crawl folder."""
        doc = self.corpus.doc(doc_id)
        return pdf_path(doc_id, doc.get("url") if doc else None)

    @staticmethod
    def _ocr_words(doc_id: str, page_index: int) -> list[tuple] | None:
        """Words corpus.ocr read on a scanned page, as (Rect, text) in unrotated PDF points like get_text("words");
        None when the PDF has no OCR output with word boxes."""
        import pymupdf

        path = ocr_path(doc_id)
        try:
            words = json.loads(path.read_text(encoding="utf-8")).get("words") if path else None
        except (OSError, ValueError):
            return None
        if not words:
            return None
        return [(pymupdf.Rect(x0, y0, x1, y1), text) for number, x0, y0, x1, y1, text, *_ in words if number == page_index]

    @staticmethod
    def _find_in_words(words: list[tuple], around: str) -> list:
        """Rects of `around` among OCR words: one word ('5:125', also read '5.125'), or consecutive words."""
        import pymupdf

        wanted = [_label_key(t) for t in around.split()]
        hits = []
        for i in range(len(words) - len(wanted) + 1):
            window = words[i:i + len(wanted)]
            if [_label_key(text) for _, text in window] == wanted:
                rect = pymupdf.Rect(window[0][0])
                for word_rect, _ in window[1:]:
                    rect |= word_rect
                hits.append(rect)
        return hits

    def look_up_place(self, query: str) -> ToolResult:
        """The registry data of a place the question names (AID-129): an address, property or place name searched as
        the map's search does (place.geocode.search_places), and the place profile of the match written out as for a
        pin (place.context.place_context), also as `place`. Matches in more than one kommun are listed for the agent
        to ask about; no match (not_found) and a search that cannot be reached (no_data) say to ask for a pin.
        `find_places` and `place_profile` (query -> matches, lat, lon -> profile) replace the real ones in tests."""
        from place.context import place_context

        query = str(query or "").strip()
        if not query:
            return _failed("bad_args", "look_up_place needs the address, property or place as the user wrote it.")
        find = getattr(self, "find_places", None) or _search_places
        profile_of = getattr(self, "place_profile", None) or _build_profile
        try:
            matches = find(query)
        except Exception:  # Nominatim down or rate limited
            logger.warning("look_up_place could not search %r", query, exc_info=True)
            return _failed("no_data", "The place search could not be reached: the place can only be known from a pin "
                                      "on the map or from the user.")
        if not matches:
            return _failed("not_found", f"No place found for '{query}': add the kommun (e.g. 'Kungsgatan 47, Uppsala') "
                                        "and look it up again; else the place can only be known from a pin on the map "
                                        "or from the user.")
        options = list(dict.fromkeys(f"{match['label']} ({match['kommun']})" if match.get("kommun") else match["label"]
                                     for match in matches))
        if len({match.get("kommun") for match in matches if match.get("kommun")}) > 1:
            return ToolResult(f"Several places match '{query}': {'; '.join(options)}. Which one the user means is not "
                              "known, unless the conversation names the kommun: then look it up again with it.")
        match = matches[0]
        if match.get("kind") in AREA_KINDS and PROPERTY_NUMBER.search(query):
            return _failed("not_found", f"The property '{query}' is in no property register this search reads: only "
                                        f"{options[0]}, a {match['kind']}, matches, and its rules are not the "
                                        "property's. Find the property's plan in the kommun's documents (plans, grep on "
                                        "its designation) and say that its site data is not known; else the place can "
                                        "only be known from a pin on the map or from the user.")
        if match.get("kind") in AREA_KINDS:
            return ToolResult(f"'{query}' is found as {options[0]}, a {match['kind']}: an area, not one site. Its "
                              "rules are not those of one point in it: answer for the area from the kommun's documents "
                              "and the statutes, or look up an address or property in it.")
        try:
            profile = profile_of(match["lat"], match["lon"])
        except Exception:  # a register or live service down
            logger.warning("look_up_place could not build the profile of %r", match, exc_info=True)
            return _failed("no_data", f"'{match['label']}' was found but its data could not be read: the place can "
                                      "only be known from a pin on the map or from the user.")
        text = place_context(profile, named=f"{query} ({match['label']})")
        return ToolResult(text, place=text)

    def view_map_area(self, doc_id: str, around: str, page: int = 1, size: str = "medium") -> ToolResult:
        """Zoom on a plankarta around a label (property designation such as '5:125', a street, a code), and list
        the codes printed in that area with their meaning: which zone rules apply to a given property. Scanned
        plankartor: the label is looked up in the words corpus.ocr read (with their positions). The text is tagged
        with the document's first chunk, and each code with the chunk that defines it.

        Guarantees (#153):
        - a doc_id written as read accepts it (without its 'pdf:' prefix, with "doc "): the same text, code meanings
          and chunk ids as for the id as stored;
        - a label that is not on the page: not_found, saying how many pages the document has."""
        stored = self._doc_id(doc_id)
        if split_doc_id(stored) is None:
            return _failed("bad_args", _NOT_A_PDF)
        path = self._pdf_file(stored)
        if path is None:
            return _no_pdf_file(doc_id)
        import pymupdf

        pdf = pymupdf.open(path)
        page_index = max(1, int(page or 1)) - 1
        if page_index >= len(pdf):
            return _failed("bad_args", f"{doc_id} has {len(pdf)} pages.")
        target = pdf[page_index]
        hits = target.search_for(str(around).strip())
        ocr = None
        layer = target.get_text("text").strip()
        if not hits and len(layer) < SCAN_TEXT:  # a scan: no text layer, or a stray one (its OCR words, when read)
            ocr = self._ocr_words(stored, page_index)
            if ocr is None and not layer:
                return self._whole_page(stored, pdf, page_index, "no_data", f"Page {page_index + 1} of {doc_id} is a "
                                        "scan not read by the OCR yet.")
            hits = self._find_in_words(ocr, str(around)) if ocr is not None else []
        if not hits:
            where = "read by the OCR on the scanned" if ocr is not None else "printed as text on"
            missing = f"'{around}' is not {where} page {page_index + 1} of {doc_id}"
            if len(pdf) > 1:
                return _failed("not_found", f"{missing} (another spelling: try the bare number like '5:125', or "
                                            f"view_pdf_page). The PDF has {len(pdf)} pages and only this one was "
                                            "searched: pass another page.")
            # One page: the map does not print it (old plans print no property numbers), so show the map whole
            return self._whole_page(stored, pdf, page_index, "not_found", f"{missing}: this map may not print it "
                                    "(or another spelling: try the bare number like '5:125'). Find the place on the "
                                    "image by the streets, blocks and names around it.")
        margin = MAP_SIZES.get(size, MAP_SIZES["medium"])

        def area(hit):  # search and word coordinates are unrotated; rendering uses the rotated page
            return pymupdf.Rect(hit.x0 - margin, hit.y0 - margin, hit.x1 + margin, hit.y1 + margin) & target.mediabox

        def words_in(clip) -> list[str]:
            if ocr is not None:
                return [text for rect, text in ocr if rect.intersects(clip)]
            return [w[4] for w in target.get_text("words", clip=clip)]

        def codes_in(clip) -> list[str]:
            codes = []
            for word in words_in(clip):
                if re.fullmatch(r"(?:[a-zåäö]\d{1,2})+", word):        # "h3e3f1f3o3": several codes printed together
                    codes += re.findall(r"[a-zåäö]\d{1,2}", word)
                elif re.fullmatch(r"[A-ZÅÄÖ]{1,4}\d?|\+\d{1,3}[.,]\d{1,2}", word):
                    codes.append(word)
            return list(dict.fromkeys(codes))

        # The label also appears in the title block or legend: keep the occurrence surrounded by map codes
        hit = max(hits, key=lambda h: len(codes_in(area(h))))
        clip = area(hit)
        shown = (clip * target.rotation_matrix) & target.rect
        zoom = 1200 / max(shown.width, shown.height)
        png = target.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=shown).tobytes("png")
        definitions = self._code_definitions(stored)
        codes = codes_in(clip)
        # Each code cites the legend chunk that defines it, so the answer's citations hold the rule's wording
        lines = [(f"[c:{definitions[code][1]}] " if definitions[code][1] else "") + f"{code}: {definitions[code][0]}"
                 if code in definitions else f"{code}: (meaning not in the registry: check the legend with plan_rules "
                 "/ read)" for code in codes]
        legend_ids = [definitions[code][1] for code in codes if code in definitions and definitions[code][1]]
        chunk_ids = list(dict.fromkeys(self.corpus.doc_chunk_ids(stored)[:1] + legend_ids))
        scanned = (" The map is a scan: the label and codes were read by OCR, check them on the image."
                   if ocr is not None else "")
        text = (f"{_cite_tag(chunk_ids)}Area of page {page_index + 1} of {doc_id} around '{around}' ({len(hits)} occurrence(s) on the "
                f"page) attached as an image.{scanned} Codes printed in this area:\n" + ("\n".join(lines) or "none") +
                "\nA code applies to the zone (outlined area) it is printed in: check on the image which zone the "
                "property is in before applying a rule.")
        return ToolResult(text, chunk_ids, image_png=png)

    def view_pdf_page(self, doc_id: str, page: int = 1) -> ToolResult:
        """Render a PDF page as an image (plankarta maps, tables, scanned pages). The text is tagged with the
        document's first chunk, [c:<id>], which is also its chunk_ids: the source to cite for what is read on the
        image (#153). A document the corpus holds no chunk of: the text says there is nothing to cite. A failure says
        what to try instead (read for a web page or a PDF whose file is missing)."""
        stored = self._doc_id(doc_id)
        if split_doc_id(stored) is None:
            return _failed("bad_args", _NOT_A_PDF)
        path = self._pdf_file(stored)
        if path is None:
            return _no_pdf_file(doc_id)
        import pymupdf

        pdf = pymupdf.open(path)
        page_index = max(1, int(page or 1)) - 1
        if page_index >= len(pdf):
            return _failed("bad_args", f"{doc_id} has {len(pdf)} pages.")
        return self._whole_page(stored, pdf, page_index)

    def _whole_page(self, stored: str, pdf, page_index: int, error: str = "", note: str = "") -> ToolResult:
        """Page `page_index` of `pdf` as an image, tagged with the document's first chunk; view_map_area gives it with
        its `error` and `note` when it cannot zoom (AID-128), which saves the view_pdf_page call that followed."""
        import pymupdf

        target = pdf[page_index]
        # ~1600 px on the long side: legible for legends without blowing up the context
        zoom = 1600 / max(target.rect.width, target.rect.height)
        png = target.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png")
        chunk_ids = self.corpus.doc_chunk_ids(stored)[:1]
        attached = f"{'the whole ' if note else ''}page {page_index + 1}/{len(pdf)} of {stored} attached as an image."
        text = f"{note} Here is {attached}" if note else attached[0].upper() + attached[1:]
        return ToolResult(f"{_cite_tag(chunk_ids)}{text}", chunk_ids, image_png=png, error=error)


_CITE = "[c:<chunk_id>]"  # the tag a chunk carries in every tool result, and in the answer's citations
_DOC_TYPES = {"type": "array", "items": {"type": "string", "enum": list(DOC_TYPES)}}

# What the agent reads about each tool (#153). A description says what the tool needs, what it gives back, whether its
# lines can be cited, and where it stops: how much one call returns, with the numbers the tool applies, and how to get
# the rest. The three lookups (find_kommun, list_documents, plans) say their lines cannot be cited and name the tool
# that gives a citeable source. `properties` are the tool function's parameters, all of them and no other
# (list_documents' old `doc_type` aside), and a parameter with a fixed list of values carries it as `enum`.
TOOL_SCHEMAS = [
    {"type": "function", "name": "find_kommun",
     "description": "Resolve a place name (kommun, town, village) to the kommun it is in. Gives one line per kommun that has a place of that name, the kommun named outright first: its name and 4-digit code, county, website, and how many documents of each type the corpus holds of it. A lookup, not a source: its lines cannot be cited, cite what search, grep or read return.",
     "parameters": {"type": "object", "properties": {"place": {"type": "string"}}, "required": ["place"]}},
    {"type": "function", "name": "search",
     "description": "Semantic search over Swedish laws and municipal documents. Write the query in Swedish with the legal/planning terms (bygglov, detaljplan, strandskydd, enskilt avlopp...). scope: 'law', 'kommun' or 'all' (the default: the laws first, then the kommun documents). Give the kommun to restrict municipal results; without it they are those of the kommuner the query names, or of every kommun when it names none. doc_types / title_contains restrict them to some documents (e.g. doc_types=['oversiktsplan'] for the kommun's growth intentions) and do not filter the laws. "
                    f"Gives the k best chunks of each pool, each as {_CITE}, its source, heading and (doc <doc_id>, its plan stage and fetch day when known), with the first {SNIPPET} characters of its text: read(chunk_id) gives the whole chunk and its neighbours. There is no next page: for more, raise k or change the query.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string"}, "scope": {"type": "string", "enum": list(SCOPES)},
         "kommun": {"type": "string", "description": "kommun name or 4-digit code"},
         "k": {"type": "integer", "description": f"results per pool, default {SEARCH_K}, max {SEARCH_MAX_K}"},
         "doc_types": {**_DOC_TYPES, "description": "only kommun documents of these types"},
         "title_contains": {"type": "string", "description": "only kommun documents whose title contains this"}},
         "required": ["query"]}},
    {"type": "function", "name": "grep",
     "description": "Exact / regex search (case-insensitive) in chunk texts. Best for precise terms: plan numbers (B670323), property designations (Vallentuna-Mörby 1:357), place names, 'nockhöjd', 'byggnadsarea', amounts in kronor. Needs a kommun, whose documents and the laws are then searched, or scope='law' for the laws only: it never searches every kommun. doc_types / title_contains keep to some of the kommun's documents and leave the laws out. "
                    f"Gives the number of matching chunks (counted up to {_DiskCorpus.GREP_SCAN_LIMIT}) and the first max_results of them, each as {_CITE}, its source and (doc <doc_id>, its plan stage and fetch day when known), with {SNIPPET} characters around the match: read(chunk_id) gives the whole chunk. output='documents' gives one line per matching document instead, most matches first. There is no next page: when more match than are shown, narrow the pattern or the documents.",
     "parameters": {"type": "object", "properties": {
         "pattern": {"type": "string"}, "kommun": {"type": "string", "description": "kommun name or 4-digit code"},
         "scope": {"type": "string", "enum": list(SCOPES)},
         "doc_types": _DOC_TYPES,
         "title_contains": {"type": "string"},
         "output": {"type": "string", "enum": list(GREP_OUTPUTS)},
         "max_results": {"type": "integer", "description": f"passages or documents shown, default {GREP_RESULTS}, max {GREP_MAX_RESULTS}"}},
         "required": ["pattern"]}},
    {"type": "function", "name": "list_documents",
     "description": f"List the documents the corpus holds of a kommun (web pages and PDFs), sorted by title, optionally of some doc_types ({', '.join(DOC_TYPES)}) or with a title substring. Gives per document its doc_id (for read and view_pdf_page), type, kind, title and number of chunks. A listing, not a source: its lines cannot be cited, cite what read returns. "
                    f"{LIST_PAGE} documents per call (limit, max {LIST_MAX_PAGE}): the first line gives the total and the offset of the next page.",
     "parameters": {"type": "object", "properties": {
         "kommun": {"type": "string", "description": "kommun name or 4-digit code"},
         "doc_types": _DOC_TYPES,
         "title_contains": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}},
         "required": ["kommun"]}},
    {"type": "function", "name": "read",
     "description": f"Read text in full; the first line names the document, with its plan stage and fetch day when known. With chunk_id: that chunk, the one before it and those after it. With doc_id: the document from chunk position start. Write the ids as the tools print them. Gives up to count chunks and at most {READ_LIMIT} characters, each chunk tagged {_CITE} to cite, with its position in the document. When the document goes on, the text ends with the read call that continues.",
     "parameters": {"type": "object", "properties": {
         "chunk_id": {"type": "string"}, "doc_id": {"type": "string"},
         "start": {"type": "integer", "description": "chunk position to read from with doc_id, default 0"},
         "count": {"type": "integer", "description": f"chunks to read, default {READ_CHUNKS}, max {READ_MAX_CHUNKS}"}}}},
    {"type": "function", "name": "law_section",
     "description": f"Exact, whole text of one statute section, tagged {_CITE} to cite, e.g. law='PBL', section='9 kap. 4 §'; law='FMH', section='13 §'. One section per call: to read around it, pass its chunk id to read. A section with a second version in force later comes with both. The reply ends with the sections of the same law it refers to (Refers to) and those that refer to it (Referred to by, also through 'detta kapitel'), where its exceptions and conditions usually sit; a reference to another law is not listed. When the law has no such section, the reply says which laws there are and how their sections are numbered. Laws: PBL, PBF, MB, JB, FBL, BRL, AL (anläggningslag), FMH (förordning om miljöfarlig verksamhet och hälsoskydd), LAV (vattentjänster), expropriationslag, ledningsrättslag, kulturmiljölag, samfälligheter, miljöbedömningsförordning, miljöprövningsförordning.",
     "parameters": {"type": "object", "properties": {"law": {"type": "string"}, "section": {"type": "string"}},
                    "required": ["law", "section"]}},
    {"type": "function", "name": "plans",
     "description": "List a kommun's detaljplaner from the plan registry, which is built from the kommun's documents and can lack a plan. Gives per plan its plan_id (for plan_rules), name, status, laga kraft date, plan number, how many rules were extracted and on which topics, and "
                    f"its first {PLAN_DOCUMENTS} documents with their role and doc_id (plankarta / planbeskrivning, for read and view_map_area), or its web page. Filter with words of the plan or area name (query: every word must be found) and status ({', '.join(PLAN_STATUSES)}). A register, not a source: its lines cannot be cited, cite what plan_rules or read return. "
                    f"Plans with extracted rules come first. {PLANS_PAGE} plans per call (limit, max {PLANS_MAX_PAGE}): the first line gives the total and the offset of the next page.",
     "parameters": {"type": "object", "properties": {
         "kommun": {"type": "string", "description": "kommun name or 4-digit code"},
         "query": {"type": "string", "description": "words of the plan / area name"},
         "status": {"type": "string", "enum": list(PLAN_STATUSES)},
         "offset": {"type": "integer"}, "limit": {"type": "integer"}}, "required": ["kommun"]}},
    {"type": "function", "name": "read_plan",
     "description": "Read the documents of a plan the pinned place lists, in reading order, whole or one section: no search needed to find them. Pass doc_ids as the pinned place lists them; for an amendment (tillägg), also those of the plan it amends. "
                    f"Gives each document's headings, then its chunks, each tagged {_CITE} to cite; a document the corpus does not hold is named and skipped. At most {PLAN_READ_LIMIT} characters per call: when more remains, the text ends with the read_plan call that continues.",
     "parameters": {"type": "object", "properties": {
         "doc_ids": {"type": "array", "items": {"type": "string"}, "description": "the documents, in the order listed"},
         "section": {"type": "string", "description": "only the chunks whose heading contains these words"},
         "start": {"type": "integer", "description": "position to continue from"}}, "required": ["doc_ids"]}},
    {"type": "function", "name": "plan_rules",
     "description": "The planbestämmelser the registry extracted from a plan's plankarta or planbeskrivning (plan_id from plans): building area, heights, storeys, plot size, prickmark, ancillary buildings, genomförandetid... Gives the plan's name, status and documents with their doc_ids, then every provision in one call, or only those on one topic, "
                    f"each with its code and the {_CITE} to cite. A provision without that tag has no source: check it on the plankarta before stating it. A plan without extracted provisions says so: read its plankarta or planbeskrivning instead. topic: {', '.join(TOPICS)}.",
     "parameters": {"type": "object", "properties": {"plan_id": {"type": "string"},
                                                     "topic": {"type": "string", "enum": list(TOPICS)}},
                    "required": ["plan_id"]}},
    {"type": "function", "name": "look_up_place",
     "description": "The registry data of a place the user names (an address, a property designation, a place name; add the kommun when the conversation gives it): its property, kommun, the detaljplaner that apply with their documents and the read_plan call that reads them, zones, protected areas and likely permits, as for a place pinned on the map. Use it when the question names a place, also when another place is pinned: answer for the named place. When the matches lie in more than one kommun it lists them; a town, district or street is an area and gets no site data; when nothing matches it says so. Registry data, not a source with an id: state its facts as the place's data and cite the plan documents read_plan returns.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"type": "function", "name": "view_map_area",
     "description": "Zoom on a plankarta around a label printed on the map (property designation such as '5:125', a street or block name) and get the codes printed there with their meaning. Use it whenever the question is about a specific property or place inside a detaljplan: the plan's rules differ by zone and only the map tells which zone the property is in. Works on scanned plankartor once they are OCRed (labels read by OCR: check them on the image). "
                    f"Gives an image of the area, the {_CITE} of the plankarta to cite what you read on it, and each code with its meaning and the {_CITE} of its legend line when the registry has it. Only the given page is searched for the label. When a one-page map does not print the label (old stadsplaner print no property numbers), or a scan is not OCRed yet, the whole page comes back as the image instead, with the error: no view_pdf_page call is needed. The image is shown for one step only: note what you read on it.",
     "parameters": {"type": "object", "properties": {
         "doc_id": {"type": "string", "description": "the plankarta doc_id, a crawled PDF 'pdf:<code>:<id>' (from plans / plan_rules)"},
         "around": {"type": "string", "description": "text printed on the map, e.g. '5:125'"},
         "page": {"type": "integer", "description": "page searched, default 1"},
         "size": {"type": "string", "enum": list(MAP_SIZES), "description": "how much of the map around the label, default medium"}},
         "required": ["doc_id", "around"]}},
    {"type": "function", "name": "view_pdf_page",
     "description": "Look at one page of a crawled PDF (doc_id 'pdf:<code>:<id>') as an image: plankarta maps (zones, heights, legend), tables, scanned documents. "
                    f"Gives the image, how many pages the PDF has, and the {_CITE} of the document to cite what you read on the image. One page per call. Expensive: use only when the text is missing or spatial. The image is shown for one step only: note what you read on it.",
     "parameters": {"type": "object", "properties": {"doc_id": {"type": "string"},
                                                     "page": {"type": "integer", "description": "default 1"}},
                    "required": ["doc_id"]}},
]


def run_tool(tools: CorpusTools, name: str, arguments: dict) -> ToolResult:
    """Run the tool `name` with `arguments`. Never raises: every failure is a ToolResult with `error` set and a text
    the agent can act on (#153).
    - a name that is no tool: bad_args, naming the tools there are;
    - arguments the tool does not take, or a required one missing: bad_args, naming the parameters the tool takes;
    - an exception inside the tool: "exception", with the tool's name."""
    handlers = {
        "find_kommun": tools.find_kommun, "search": tools.search, "grep": tools.grep,
        "list_documents": tools.list_documents, "read": tools.read, "law_section": tools.law_section,
        "view_pdf_page": tools.view_pdf_page, "plans": tools.plans, "plan_rules": tools.plan_rules,
        "read_plan": tools.read_plan,
        "view_map_area": tools.view_map_area, "look_up_place": tools.look_up_place,
    }
    if name not in handlers:
        return _failed("bad_args", f"Unknown tool {name}. The tools are: {', '.join(handlers)}.")
    try:
        return handlers[name](**arguments)
    except TypeError as exc:
        return _failed("bad_args", f"Bad arguments for {name}: {exc}. {_takes(name)}")
    except Exception as exc:  # a tool bug must not end the run; counted as "exception" by the benchmark and the replay
        logger.exception("tool %s failed on %s", name, arguments)
        return _failed("exception", f"{name} failed: {exc!r}. Try it with other arguments, or another tool.")


def _takes(name: str) -> str:
    """The parameters a tool takes, required ones marked, as its schema gives them."""
    parameters = next(schema["parameters"] for schema in TOOL_SCHEMAS if schema["name"] == name)
    required = parameters.get("required", [])
    return f"{name} takes: {', '.join(p + (' (required)' if p in required else '') for p in parameters['properties'])}."


IMAGE_ONCE = ("\nThis image is attached for your next step only, then removed: write down now, in a line or two before "
              "your next tool call, what you need from it (codes, zones, values, which zone the property is in).")


def image_message(result: ToolResult) -> dict:
    """The user message that carries a tool result's image to the model, with the note that it is shown once."""
    data = base64.b64encode(result.image_png).decode()
    return {"role": "user", "content": [
        {"type": "input_text", "text": result.text + IMAGE_ONCE},
        {"type": "input_image", "image_url": f"data:image/png;base64,{data}"},
    ]}
