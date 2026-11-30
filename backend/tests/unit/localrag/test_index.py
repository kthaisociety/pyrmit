"""VectorStore: vectors written in place in a memmap that grows, re-embedded chunks replaced, reopened after a save."""

import numpy as np
import pytest

from localrag import index


def chunk(chunk_id, text="text", header="h"):
    return {"chunk_id": chunk_id, "header": header, "text": text}


@pytest.fixture
def grown(tmp_path, monkeypatch):
    """A store saved with two chunks, grown by six, one of them re-embedded, saved again and reopened."""
    monkeypatch.setattr(index, "INDEX_DIR", tmp_path)
    store = index.VectorStore("m", writable=True)
    store.add([chunk("a"), chunk("b")], np.array([[1, 0], [0, 1]], dtype=np.float32))
    store.save()
    store.add([chunk("c")] + [chunk(f"x{i}") for i in range(5)], np.full((6, 2), 2, dtype=np.float32))  # grows
    store.add([chunk("a", header="new header")], np.array([[3, 3]], dtype=np.float32))  # re-embedded in place
    store.save()
    return index.VectorStore("m")


def test_a_grown_store_keeps_every_chunk_in_the_order_added(grown):
    assert grown.ids == ["a", "b", "c"] + [f"x{i}" for i in range(5)]


def test_a_re_embedded_chunk_is_replaced_and_the_others_keep_their_vectors(grown):
    assert grown.get(["a", "b", "c"]).tolist() == [[3, 3], [0, 1], [2, 2]]


def test_a_chunk_embedded_with_its_current_text_needs_no_embedding(grown):
    assert not grown.needs(chunk("a", header="new header"))


@pytest.mark.parametrize("changed", [chunk("a"), chunk("d")], ids=["text changed", "unseen"])
def test_a_chunk_without_a_vector_of_its_text_needs_embedding(grown, changed):
    assert grown.needs(changed)


@pytest.fixture
def interrupted(tmp_path, monkeypatch):
    """A store with room asked for ten rows, saved with one chunk, then stopped before saving a second."""
    monkeypatch.setattr(index, "INDEX_DIR", tmp_path)
    store = index.VectorStore("m", writable=True)
    store.capacity_hint = 10
    store.add([chunk("a")], np.ones((1, 2), dtype=np.float32))
    store.save()
    store.add([chunk("b")], np.ones((1, 2), dtype=np.float32))  # interrupted before save
    del store
    return tmp_path


def test_unsaved_rows_are_ignored_on_reopen(interrupted):
    assert index.VectorStore("m").ids == ["a"]


def test_a_capacity_hint_makes_room_in_the_vector_file(interrupted):
    assert np.load(interrupted / "dense" / "m" / "vectors.npy").shape == (10, 2)


@pytest.mark.parametrize("source, named", [
    ({"kind": "law", "title": "Plan- och bygglag (2010:900)", "section": "9 kap. 6 §", "kommun": None},
     "Plan- och bygglag (2010:900), 9 kap. 6 §"),
    ({"kind": "pdf", "title": "Detaljplan för centrum", "kommun": "Vallentuna"},
     "Vallentuna – Detaljplan för centrum"),
    ({"kind": "page", "title": "Bygga nytt", "kommun": None}, "Bygga nytt"),
    ({"kind": "page", "title": "Bygga nytt"}, "Bygga nytt"),
], ids=["law", "municipal", "municipality unknown", "no municipality"])
def test_a_chunk_is_named_by_where_it_comes_from(source, named):
    """The law and section, or the municipality and document title."""
    assert index.chunk_source(source) == named


def test_adding_labels_to_embedded_chunks_needs_no_embedding(tmp_path, monkeypatch):
    """chunks.jsonl rebuilt with the schema labels (#106): every chunk keeps its vector."""
    monkeypatch.setattr(index, "INDEX_DIR", tmp_path)
    before = [chunk("a", "Byggnadsarea 200 m2", "Vallentuna kommun – Plan"), chunk("b", "1 § Text.", "PBL, 1 §")]
    store = index.VectorStore("m", writable=True)
    store.add(before, np.ones((2, 2), dtype=np.float32))
    store.save()
    labels = {"place": "Vallentuna", "fetched_at": "2026-10-22T14:08:43+00:00", "fetched_at_source": "file_mtime",
              "plan_id": "0123456789abcdef", "plan_stage": "in_force", "content_sha1": "f" * 40}
    assert index.VectorStore("m").missing([{**c, **labels} for c in before]) == []
