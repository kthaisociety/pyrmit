"""A corpus held in memory and an AI client, standing in for the real ones in the search test's tests."""

from types import SimpleNamespace

import llm
from localrag.retriever import Hit

PBL = "Plan- och bygglag (2010:900)"
# A sentence no prompt would hold by chance: how a test fails the model on one chunk only
PLAN_TEXT = "Fastigheten Kragsta 5:125 berörs av detaljplanen."


def law_chunk(chunk_id, section="9 kap. 6 §", text=None, title=PBL):
    chapter = section.split(" kap.")[0] if " kap." in section else None
    number = section.split("kap. ")[-1].removesuffix(" §")
    return {"chunk_id": chunk_id, "doc_id": f"law:{title}", "chunk_index": 0, "kind": "law", "doc_type": "law",
            "kommun_code": None, "kommun": None, "title": title, "url": "https://data.riksdagen.se/dokument/x.html",
            "section": section, "chapter": chapter, "paragraph": number, "heading": None,
            "header": f"{title}, {section}", "text": text or f"{number} § Bygglov krävs för åtgärden {chunk_id}."}


def plan_chunk(chunk_id, text="Byggnadsarea får vara högst 200 kvadratmeter.", header=None, kommun_code="0115",
               kommun="Vallentuna", kind="pdf"):
    return {"chunk_id": chunk_id, "doc_id": f"{kind}:{kommun_code}:{chunk_id}", "chunk_index": 0, "kind": kind,
            "doc_type": "detaljplan", "kommun_code": kommun_code, "kommun": kommun, "title": "Detaljplan för centrum",
            "url": f"https://example.se/{chunk_id}.pdf", "section": None, "chapter": None, "paragraph": None,
            "heading": None, "header": header or f"{kommun} kommun – Detaljplan för centrum", "text": text}


LAWS = [law_chunk(f"law{i}", section=f"9 kap. {i} §") for i in range(1, 11)]
PLANS = [plan_chunk(f"plan{i}") for i in range(10)]


class FakeCorpus:
    """A retriever holding its chunks in memory, as LocalRetriever does. `ranking` gives the order a retriever mode
    ("dense", "bm25", "hybrid") returns chunks in; a mode without one returns them as held. The first
    `dense_failures` dense or hybrid searches fail although the question can be embedded."""

    def __init__(self, chunks, ranking=None, embedding_works=True, readable=True, dense_failures=0):
        self.held = list(chunks)
        self.ranking = ranking or {}
        self.embedding_works = embedding_works
        self.readable = readable
        self.dense_failures = dense_failures
        self.bm25 = {"stem": True}
        self.reranker = None
        self.model = "fake"
        self.embedder = SimpleNamespace(embed_query=self.embed)
        self.keys_seen = []  # the OpenRouter key in force at each embedding

    def _check(self):
        if not self.readable:
            raise OSError("the corpus cannot be reached")

    @property
    def chunks(self):
        self._check()
        return self.held

    def embed(self, text):
        self.keys_seen.append(llm.openrouter_api_key())
        if not self.embedding_works:
            raise RuntimeError("no embeddings")
        return [1.0, 0.0]

    def search(self, query, query_sv=None, k=5, mode="dense", kommuner="auto", **settings):
        self._check()
        if mode != "bm25":
            self.embed(query)
            if self.dense_failures:
                self.dense_failures -= 1
                raise OSError("the search timed out")
        ordered = self.ranking.get(mode, self.held)
        every = not kommuner or kommuner == "auto"
        pools = {"law": [c for c in ordered if c["kind"] == "law"],
                 "local": [c for c in ordered if c["kind"] != "law" and (every or c["kommun_code"] in kommuner)]}
        results = {pool: [Hit(c, 1.0 / rank, rank) for rank, c in enumerate(found[:k], start=1)]
                   for pool, found in pools.items()}
        results["kommuner"] = [] if every else list(kommuner)
        return results


class FakeModel:
    """Stands in for llm.OpenAI and the client it builds: each request is answered with `answer(request as text)`."""

    def __init__(self, answer=lambda request: "Vad får man bygga här?"):
        self.answer = answer
        self.requests = []
        self.client_keys = []
        self.responses = SimpleNamespace(create=self.create)

    def __call__(self, api_key=None, **settings):
        self.client_keys.append(api_key)
        return self

    def create(self, **request):
        self.requests.append(request)
        return SimpleNamespace(output_text=self.answer(repr(request)))


def fail_on(word):
    """A model whose request fails for the chunk that holds `word`."""
    def answer(request):
        if word in request:
            raise TimeoutError("the model did not answer")
        return "Vad får man bygga här?"
    return answer
