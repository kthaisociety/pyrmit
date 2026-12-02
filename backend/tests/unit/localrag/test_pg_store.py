import csv
import gzip
import json
import multiprocessing
import re
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import numpy as np
import psycopg2
import pytest

from agentic.tools import _DiskCorpus
from corpus import pdf_files
from localrag import pg_store, store
from localrag.store import COLUMNS, DiskStore


class FakePostgres:
    """psycopg2.connect for PgStore and load(): records the connection URLs, the SQL run and the rows copied, and
    answers the few queries they read back."""

    def __init__(self, meta=()):
        self.meta, self.urls, self.run, self.copied = list(meta), [], [], []

    def connect(self, url, **settings):
        self.urls.append(url)
        return FakeConnection(self)


class FakeConnection:
    closed = 0

    def __init__(self, database):
        self.database = database

    def cursor(self, **settings):
        return FakeDatabaseCursor(self.database)

    def close(self):
        pass


class FakeDatabaseCursor:
    description = None

    def __init__(self, database):
        self.database, self.rows = database, []

    def __enter__(self):
        return self

    def __exit__(self, *error):
        pass

    def execute(self, sql, params=None):
        self.database.run.append((sql, params))
        answers = {"FROM corpus_meta": self.database.meta, "to_regnamespace": [(True,)], "pg_database_size": [(0,)]}
        self.rows = next((rows for asked, rows in answers.items() if asked in sql), [])
        self.description = bool(self.rows)

    def executemany(self, sql, rows):
        self.database.run.append((sql, list(rows)))

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return self.rows

    def copy_expert(self, sql, buffer):
        self.database.copied.extend(csv.reader(buffer))


@pytest.fixture
def postgres(monkeypatch):
    database = FakePostgres(meta=[("model", "st-bge-m3"), ("chunks", 100)])
    monkeypatch.setattr(psycopg2, "connect", database.connect)
    return database


def test_sqlite_sql_runs_on_postgres(postgres):
    pg_store.PgStore("postgresql://h/db").query(
        "SELECT * FROM chunks WHERE title LIKE ? AND kommun_code IN (?, ?) AND x = '5%'", ("a", "b", "c"))
    assert postgres.run[-1] == (
        "SELECT * FROM chunks WHERE title ILIKE %s AND kommun_code IN (%s, %s) AND x = '5%%'", ("a", "b", "c"))


@pytest.mark.parametrize("python, postgres_pattern", [
    (r"\bnockhöjd\b", r"\ynockhöjd\y"),        # \b is a backspace in Postgres' regex
    (r"\\b", r"\\b"),                           # an escaped backslash followed by b stays
    (r"(?i)byggnadsarea", "byggnadsarea"),     # ~* already ignores case
    (r"(?P<nr>\d+:\d+)", r"(\d+:\d+)"),         # named group
    (r"(?<=e)\d", r"(?<=e)\d"),                 # lookbehind kept
])
def test_python_regex_for_postgres(python, postgres_pattern):
    assert pg_store.PgStore.regexp("text", python) == ("text ~* ?", postgres_pattern)


@pytest.mark.parametrize("query, searched", [("byggnadsarea", True), ("9:6", False)], ids=["word", "reference"])
def test_keyword_search_looks_for_stems_of_letters_and_digits_only(postgres, query, searched):
    """"9:6" is not sent to the database."""
    corpus = pg_store.PgStore("postgresql://h/db")
    corpus.bm25_top(query, "law", None, 5)
    assert any("corpus_terms" in sql for sql, _ in postgres.run) == searched


def test_two_entries_of_one_model_give_the_same_vectors():
    assert pg_store.same_vectors("or-bge-m3", "st-bge-m3")  # baai/bge-m3 on OpenRouter = BAAI/bge-m3 locally


def test_different_models_give_different_vectors():
    assert not pg_store.same_vectors("st-arctic-l-v2", "st-bge-m3")


class FakeDatabase:
    """execute() answers the SQL load_files and sync_files send, over an in-memory corpus_files and corpus_meta."""

    def __init__(self, files: dict[str, bytes] | None = None, size_mb: float = 600.0, built: str = "v1",
                 places: list[tuple] = (), packed: dict[str, bytes] | None = None):
        self.files = packed if packed is not None else {path: gzip.compress(data) for path, data in (files or {}).items()}
        self.meta, self.places, self.size_mb = {"built": built}, list(places), size_mb

    def execute(self, sql: str, params: tuple = ()) -> list:
        if "pg_database_size" in sql:
            return [(int(self.size_mb * 1e6 + sum(len(d) for d in self.files.values())),)]
        if sql.startswith("SELECT path, octet_length"):
            return [(path, len(self.files[path])) for path in params[0] if path in self.files]
        if sql.startswith("SELECT path FROM"):
            return [(path,) for path in self.files]
        if sql.startswith("SELECT path, data"):
            return [(path, self.files[path]) for path in params[0]]
        if sql.startswith("INSERT INTO corpus_files"):
            self.files[params[0]] = bytes(params[1])
            return []
        if sql.startswith("INSERT INTO corpus_meta"):
            self.meta[params[0]] = json.loads(params[1])
            return []
        if "corpus_places" in sql:
            return [row for row in self.places if row[0] in params[0]]
        raise AssertionError(sql)

    def text(self, path: str) -> bytes:
        return gzip.decompress(self.files[path])



@pytest.fixture
def install(tmp_path, monkeypatch):
    """An install without data: the sync writes corpus/ files under the data root, geo/ files in the geo folder."""
    monkeypatch.setattr(pg_store, "DATA_ROOT", tmp_path / "data")
    monkeypatch.setattr(pg_store, "DATA_DIR", tmp_path / "data" / "corpus")
    monkeypatch.setattr(pg_store, "GEO_DIR", tmp_path / "geo")
    return tmp_path


def snapshot(geo: Path, code: str, plans: str) -> None:
    folder = geo / code
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"code": code}), encoding="utf-8")
    (folder / "plans.geojson").write_text(plans, encoding="utf-8")
    (folder / "plan_links.jsonl").write_text("", encoding="utf-8")


@pytest.fixture
def geo(install) -> Path:
    """Two kommuner with a snapshot on disk and one folder without a manifest (a fetch that never finished)."""
    tmp_path = install
    snapshot(tmp_path / "geo", "0380", '{"features": ["uppsala"]}')
    snapshot(tmp_path / "geo", "0180", '{"features": ["stockholm"]}')
    (tmp_path / "geo" / "0115").mkdir()
    (tmp_path / "geo" / "0115" / "plans.geojson").write_text("{}", encoding="utf-8")
    return tmp_path / "geo"



TWO_FILES = {"corpus/plans.jsonl": b"{}\n", "geo/0380/plans.geojson": b'{"features": []}'}


def test_sync_reports_the_files_it_writes(install):
    written = pg_store.sync_files(FakeDatabase(TWO_FILES, built="v1"))
    assert sorted(written) == ["corpus/plans.jsonl", "geo/0380/plans.geojson"]


@pytest.mark.parametrize("path, data", [("data/corpus/plans.jsonl", b"{}\n"),
                                        ("geo/0380/plans.geojson", b'{"features": []}')])
def test_sync_writes_the_missing_files(install, path, data):
    pg_store.sync_files(FakeDatabase(TWO_FILES, built="v1"))
    assert (install / path).read_bytes() == data


def test_sync_writes_nothing_twice_for_the_same_build(install):
    database = FakeDatabase(TWO_FILES, built="v1")
    pg_store.sync_files(database)
    assert pg_store.sync_files(database) == []


@pytest.fixture
def own_registry(install):
    """A registry a machine with the national corpus already has, which the sync never wrote."""
    own = install / "data" / "corpus" / "plans.jsonl"
    own.parent.mkdir(parents=True)
    own.write_bytes(b"the full registry\n")
    return own


def synced_over_two_builds():
    """What a sync writes for a first build, then for a later one."""
    database = FakeDatabase({"corpus/plans.jsonl": b"demo registry\n"}, built="v1")
    return pg_store.sync_files(database), pg_store.sync_files(FakeDatabase(built="v2", packed=database.files))


@pytest.mark.parametrize("build", [0, 1], ids=["first build", "new build"])
def test_sync_reports_nothing_written_over_a_file_it_did_not_write(own_registry, build):
    assert synced_over_two_builds()[build] == []


def test_sync_keeps_files_it_did_not_write(own_registry):
    synced_over_two_builds()
    assert own_registry.read_bytes() == b"the full registry\n"


def refreshed_on_a_new_build():
    pg_store.sync_files(FakeDatabase({"corpus/plans.jsonl": b"old\n"}, built="v1"))
    return pg_store.sync_files(FakeDatabase({"corpus/plans.jsonl": b"new\n"}, built="v2"))


def test_sync_reports_the_files_it_refreshes_on_a_new_build(install):
    assert refreshed_on_a_new_build() == ["corpus/plans.jsonl"]


def test_sync_refreshes_its_files_on_a_new_build(install):
    refreshed_on_a_new_build()
    assert (install / "data" / "corpus" / "plans.jsonl").read_bytes() == b"new\n"


def test_places_detected_in_one_query():
    store = FakeDatabase(places=[("fyrisån", "0380", 40), ("kårsta", "0115", 9), ("kårsta", "1880", 1),
                                        ("centrum", "0380", 5), ("centrum", "0115", 5)])
    # Fyrisån: Uppsala only; Kårsta: 90 % Vallentuna; centrum: split between kommuner, not a clue
    assert pg_store.PgPlaces(store).detect("Bygga vid Fyrisån", "Kårsta centrum") == ["0380", "0115"]


@pytest.fixture
def sqlite_store(tmp_path, monkeypatch):
    """A DiskStore over a three-chunk SQLite file (no vectors: the SQL of the agent tools only)."""
    connection = sqlite3.connect(tmp_path / "corpus.sqlite")
    connection.execute(f"CREATE TABLE chunks (rowid INTEGER PRIMARY KEY, {', '.join(f'{c} TEXT' for c in COLUMNS)})")
    rows = [("c1", "pdf:0115:aa11", "0", "pdf", "detaljplan", "0115", "Vallentuna", "Plan B", "u1", "Nockhöjd 8 m"),
            ("c2", "pdf:0115:aa11", "1", "pdf", "detaljplan", "0115", "Vallentuna", "Plan B", "u1", "Byggnadsarea 200"),
            ("c3", "pdf:0115:bb22", "0", "pdf", "taxa", "0115", "Vallentuna", "Avgifter", "u2", "Avgift för nockhöjden")]
    for rowid, (chunk_id, doc_id, index, kind, doc_type, code, kommun, title, url, text) in enumerate(rows):
        values = {"chunk_id": chunk_id, "doc_id": doc_id, "chunk_index": index, "kind": kind, "doc_type": doc_type,
                  "kommun_code": code, "kommun": kommun, "title": title, "url": url, "header": title, "text": text}
        connection.execute(f"INSERT INTO chunks VALUES ({', '.join('?' * (len(COLUMNS) + 1))})",
                           (rowid, *[values.get(c) for c in COLUMNS]))
    connection.commit()
    connection.close()
    np.save(tmp_path / "vectors.npy", np.zeros((len(rows), 4), dtype=np.float16))
    monkeypatch.setattr(store, "STORE_DIR", tmp_path.parent)
    return DiskStore(tmp_path.name)


# The SQL made portable for Postgres (MIN() per document, LIKE, regexp condition) still runs on the disk store


def test_the_document_list_runs_on_sqlite(sqlite_store):
    docs = _DiskCorpus(sqlite_store).documents({"0115"}, None, None)
    assert [(d["doc_id"], d["title"], d["chunks"]) for d in docs] == [("pdf:0115:bb22", "Avgifter", 1),
                                                                       ("pdf:0115:aa11", "Plan B", 2)]


def test_the_document_id_lookup_runs_on_sqlite(sqlite_store):
    assert _DiskCorpus(sqlite_store).doc_ids_ending("bb22") == ["pdf:0115:bb22"]


def test_the_regex_search_runs_on_sqlite(sqlite_store):
    total, hits = _DiskCorpus(sqlite_store).grep(re.compile(r"\bnockhöjd\b", re.IGNORECASE), "kommun", {"0115"}, 10)
    assert (total, hits[0][0]["chunk_id"]) == (1, "c1")  # "nockhöjden" is another word


def loaded():
    """A database after a load with no kommuner given, and what the load said."""
    db = FakeDatabase()
    return db, pg_store.load_files(db)


def test_load_reports_every_kommun_snapshot(geo):
    """A load with no kommuner given loads every snapshot on disk."""
    assert sorted(loaded()[1]["kommuner"]) == ["0180", "0380"]


def test_load_counts_the_files_it_writes(geo):
    assert loaded()[1]["files"] == 6


@pytest.mark.parametrize("path, text", [("geo/0380/plans.geojson", b'{"features": ["uppsala"]}'),
                                        ("geo/0180/manifest.json", b'{"code": "0180"}')])
def test_load_writes_every_kommun_snapshot(geo, path, text):
    """Each snapshot goes in the database file by file, gzip."""
    assert loaded()[0].text(path) == text


def test_load_skips_a_folder_without_a_manifest(geo):
    """A kommun folder without a manifest is not a snapshot: nothing of it is loaded."""
    db = FakeDatabase()
    pg_store.load_files(db)
    assert not any(path.startswith("geo/0115/") for path in db.files)


def test_load_replaces_a_kommun_snapshot(geo):
    """A second load of a kommun replaces its files with what is on disk now."""
    db = FakeDatabase()
    pg_store.load_files(db, ["0380"])
    (geo / "0380" / "plans.geojson").write_text('{"features": ["uppsala", "new"]}', encoding="utf-8")
    pg_store.load_files(db, ["0380"])
    assert db.text("geo/0380/plans.geojson") == b'{"features": ["uppsala", "new"]}'


OTHER_ROWS = {"corpus/plans.jsonl": b"registry\n", "geo/0180/plans.geojson": b"old stockholm"}


@pytest.mark.parametrize("path", OTHER_ROWS)
def test_load_leaves_other_rows_untouched(geo, path):
    """A load of one kommun leaves the registry, the gazetteer and the other kommuner's files as they were."""
    db = FakeDatabase(OTHER_ROWS)
    pg_store.load_files(db, ["0380"])
    assert db.text(path) == OTHER_ROWS[path]


def test_load_of_one_kommun_writes_its_files(geo):
    db = FakeDatabase(OTHER_ROWS)
    pg_store.load_files(db, ["0380"])
    assert "geo/0380/plans.geojson" in db.files


def refused_load():
    """A load into a database just under its limit: the database afterwards and the refusal."""
    db = FakeDatabase(size_mb=999.9999)
    with pytest.raises(pg_store.StorageLimitError) as raised:
        pg_store.load_files(db, limit_mb=1000)
    return db, raised.value


def test_load_stops_before_the_storage_limit(geo):
    """A load that would pass the storage limit writes nothing."""
    assert refused_load()[0].files == {}


def test_a_refused_load_says_how_much_it_needed(geo):
    assert refused_load()[1].needed_mb > 1000


def test_a_refused_load_says_the_limit(geo):
    assert refused_load()[1].limit_mb == 1000


def test_load_counts_the_rows_it_replaces(geo):
    """The space a load needs is net of the rows it replaces: reloading the same files needs nothing new."""
    db = FakeDatabase()
    pg_store.load_files(db)
    db.size_mb = 1000 - sum(len(d) for d in db.files.values()) / 1e6 - 0.0001  # just under the limit with them
    assert pg_store.load_files(db, limit_mb=1000)["files"] == 6  # the same bytes again: not refused


def test_load_marks_when_the_files_were_built(geo):
    """A load records when it ran, so an install can tell the snapshots changed."""
    db = FakeDatabase()
    pg_store.load_files(db)
    assert db.meta[pg_store.FILES_BUILT]


@pytest.fixture
def emptied_install(geo):
    """A database holding the loaded snapshots, and an install that no longer has them."""
    db = FakeDatabase()
    pg_store.load_files(db)
    for folder in (geo / "0380", geo / "0180"):
        for file in folder.iterdir():
            file.unlink()
        folder.rmdir()
    return db


def test_sync_reports_the_loaded_snapshots_it_writes(emptied_install):
    assert "geo/0380/plans.geojson" in pg_store.sync_files(emptied_install)


def test_sync_writes_the_loaded_snapshots_to_an_install(emptied_install, geo):
    """A backend starting without a snapshot gets it on disk from the database, where the place lookup reads it."""
    pg_store.sync_files(emptied_install)
    assert (geo / "0380" / "plans.geojson").read_bytes() == b'{"features": ["uppsala"]}'


def synced_after_a_new_load():
    """What a sync writes after a snapshot it wrote earlier was loaded again."""
    db = FakeDatabase({"geo/0188/plans.geojson": b"first"})
    db.meta[pg_store.FILES_BUILT] = "2026-11-05T10:00:00+00:00"
    pg_store.sync_files(db)
    db.files["geo/0188/plans.geojson"] = gzip.compress(b"second")
    db.meta[pg_store.FILES_BUILT] = "2026-11-05T11:00:00+00:00"
    return pg_store.sync_files(db)


def test_sync_reports_a_snapshot_loaded_again(geo):
    assert synced_after_a_new_load() == ["geo/0188/plans.geojson"]


def test_sync_refreshes_its_snapshots_after_a_new_load(geo):
    """A snapshot the sync wrote is written again after a later load replaced it in the database."""
    synced_after_a_new_load()
    assert (geo / "0188" / "plans.geojson").read_bytes() == b"second"


# --- schema labels (#106) -------------------------------------------------------------------------------------------

LABELS = {"place": "Vallentuna", "fetched_at": "2026-10-22T14:08:43+00:00", "fetched_at_source": "file_mtime",
          "plan_id": None, "plan_stage": None, "content_sha1": "f" * 40}


def lite_store(columns, rows, path=":memory:"):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute(f"CREATE TABLE chunks (rowid INTEGER PRIMARY KEY, {', '.join(f'{c} TEXT' for c in columns)})")
    for rowid, values in enumerate(rows):
        connection.execute(f"INSERT INTO chunks VALUES ({', '.join('?' * (len(columns) + 1))})",
                           (rowid, *[values.get(c) for c in columns]))
    connection.execute("CREATE TABLE places (word TEXT, kommun_code TEXT, count INTEGER)")
    connection.commit()
    return connection


def labelled_row(chunk_id, **labels):
    return {"chunk_id": chunk_id, "doc_id": "pdf:0115:a", "chunk_index": "0", "kind": "pdf", "url": "https://x.se/a",
            "header": "Plan", "text": "Byggnadsarea 200.", **LABELS, **labels}


class InProcessPool:
    """multiprocessing.Pool running its jobs here, where the fake database is."""

    def __init__(self, workers):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *error):
        pass

    def map(self, function, jobs):
        return [function(job) for job in jobs]


@pytest.fixture
def load_rows(tmp_path, monkeypatch, postgres):
    """Runs pg_store.load on a disk store holding `rows`. Returns the chunk rows copied to Postgres."""
    monkeypatch.setattr(multiprocessing, "Pool", InProcessPool)
    monkeypatch.setattr(store, "STORE_DIR", tmp_path / "store")
    monkeypatch.setattr(pg_store, "GEO_DIR", tmp_path / "geo")
    for name in ("MUNICIPALITIES_PATH", "PLANS_PATH"):
        (tmp_path / name).write_text("[]", encoding="utf-8")
        monkeypatch.setattr(pg_store, name, tmp_path / name)
    monkeypatch.setattr(pdf_files, "WEB_DIR", tmp_path / "web")
    monkeypatch.setattr(pdf_files, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(pdf_files, "remote_ocr", None)

    def load(rows, **settings):
        directory = tmp_path / "store" / "m"
        directory.mkdir(parents=True)
        lite_store(COLUMNS, rows, directory / "corpus.sqlite").close()
        np.save(directory / "vectors.npy", np.zeros((len(rows), 4), dtype=np.float16))
        pg_store.load("m", "postgresql://h/db", **settings)
        return [row for row in postgres.copied if len(row) == len(COLUMNS) + 3]

    return load


INCOMPLETE = [labelled_row("a"), labelled_row("b", fetched_at=None), labelled_row("c", place=""), labelled_row("d")]


def test_the_rows_missing_a_required_label_are_counted():
    assert pg_store.labelled_chunks(lite_store(COLUMNS, INCOMPLETE)) == (2, 2)


def test_load_leaves_out_store_rows_missing_a_required_label(load_rows):
    assert [row[1] for row in load_rows(INCOMPLETE)] == ["a", "d"]


def test_load_copies_each_chunks_labels(load_rows):
    assert load_rows(INCOMPLETE)[0][1 + COLUMNS.index("place")] == "Vallentuna"


@pytest.mark.parametrize("label", ["place", "content_sha1"])
def test_load_inserts_the_labels_into_the_chunks_table(load_rows, postgres, label):
    load_rows(INCOMPLETE)
    insert = next(sql for sql, _ in postgres.run if "INSERT INTO corpus_chunks" in sql)
    assert label in insert


def test_load_refuses_a_store_built_before_the_labels():
    old_columns = COLUMNS[:COLUMNS.index("place")]
    with pytest.raises(SystemExit, match="built before the schema labels"):
        pg_store.labelled_chunks(lite_store(old_columns, [labelled_row("a")]))


@pytest.mark.parametrize("column", ["place text NOT NULL", "fetched_at text NOT NULL", "url text NOT NULL",
                                    "plan_id text", "plan_stage text", "content_sha1 text"])
def test_postgres_chunks_carry_the_store_columns(load_rows, postgres, column):
    load_rows(INCOMPLETE)
    created = next(sql for sql, _ in postgres.run if "CREATE TABLE corpus_chunks" in sql)
    assert column in created


def test_a_parallel_load_copies_every_chunk_exactly_once(load_rows, monkeypatch):
    """The parallel load's workers each copy one rowid range: together, every labelled chunk exactly once."""
    monkeypatch.setattr(pg_store, "BATCH", 3)
    staged = load_rows([labelled_row(f"c{i}") for i in range(10)], workers=2)
    assert sorted(int(row[0]) for row in staged) == list(range(10))


# --- the corpus schema (issue #114) ------------------------------------------------------------------------------------

def schema_url_parts():
    return urlsplit(pg_store.schema_url(
        "postgresql://u:p@host:5432/db?sslmode=require&options=-cstatement_timeout%3D5000", "corpus_next"))


def test_schema_url_sets_the_search_path_after_the_other_options():
    options = parse_qs(schema_url_parts().query)["options"]
    assert options == ["-cstatement_timeout=5000 -csearch_path=corpus_next,public"]


def test_schema_url_keeps_the_other_settings():
    assert parse_qs(schema_url_parts().query)["sslmode"] == ["require"]


def test_schema_url_keeps_the_server():
    assert schema_url_parts().netloc == "u:p@host:5432"


def test_schema_url_refuses_anything_but_a_schema_name():
    with pytest.raises(ValueError):
        pg_store.schema_url("postgresql://h/db", "corpus; DROP TABLE users")


def test_the_store_connects_to_schema_corpus(postgres):
    pg_store.PgStore("postgresql://u:p@h/db")
    assert "search_path%3Dcorpus%2Cpublic" in postgres.urls[0]


def test_the_store_reads_its_meta_when_opened(postgres):
    assert pg_store.PgStore("postgresql://u:p@h/db").meta == {"model": "st-bge-m3", "chunks": 100}


class FakeCursor:
    """Answers the catalog queries of move_public_corpus and records the statements."""

    def __init__(self, corpus_exists=False, public=None, views=("chunks", "places")):
        self.corpus_exists, self.views = corpus_exists, list(views)
        self.public = public if public is not None else {"corpus_chunks": "r", "corpus_meta": "r", "corpus_files": "r",
                                                         "chunks": "v", "places": "v"}
        self.executed, self.result = [], []

    def execute(self, sql, params=()):
        self.executed.append(sql)
        if "to_regnamespace" in sql:
            self.result = [(self.corpus_exists,)]
        elif "FROM pg_class" in sql:
            self.result = list(self.public.items())
        elif "FROM pg_views" in sql:
            self.result = [(name,) for name in self.views]
        else:
            self.result = []

    def fetchone(self):
        return self.result[0]

    def fetchall(self):
        return self.result


def test_an_older_installs_corpus_tables_are_reported_as_moved():
    assert pg_store.move_public_corpus(FakeCursor()) == ["corpus_chunks", "corpus_files", "corpus_meta", "chunks",
                                                         "places"]


def test_an_older_install_moves_its_corpus_tables_into_schema_corpus():
    cursor = FakeCursor()
    pg_store.move_public_corpus(cursor)
    assert cursor.executed[-1] == (
        "BEGIN; CREATE SCHEMA corpus; ALTER TABLE public.corpus_chunks SET SCHEMA corpus; "
        "ALTER TABLE public.corpus_files SET SCHEMA corpus; ALTER TABLE public.corpus_meta SET SCHEMA corpus; "
        "ALTER VIEW public.chunks SET SCHEMA corpus; ALTER VIEW public.places SET SCHEMA corpus; COMMIT")


NOTHING_TO_MOVE = {"schema corpus exists": {"corpus_exists": True}, "no corpus tables": {"public": {"chunks": "v"}}}


@pytest.mark.parametrize("catalog", NOTHING_TO_MOVE.values(), ids=NOTHING_TO_MOVE)
def test_nothing_is_reported_as_moved(catalog):
    assert pg_store.move_public_corpus(FakeCursor(**catalog)) == []


@pytest.mark.parametrize("catalog", NOTHING_TO_MOVE.values(), ids=NOTHING_TO_MOVE)
def test_nothing_moves(catalog):
    cursor = FakeCursor(**catalog)
    pg_store.move_public_corpus(cursor)
    assert not any(sql.startswith("BEGIN") for sql in cursor.executed)


def test_a_public_view_named_chunks_that_is_not_the_corpus_is_not_reported_as_moved():
    assert "chunks" not in pg_store.move_public_corpus(FakeCursor(views=()))


def test_a_public_view_named_chunks_that_is_not_the_corpus_stays():
    cursor = FakeCursor(views=())
    pg_store.move_public_corpus(cursor)
    assert "ALTER VIEW" not in cursor.executed[-1]


# --- a smaller corpus: some kommuner and the laws -----------------------------------------------------------------

class RecordingCursor:
    """The cursor _copy_range writes to: keeps the SQL it ran and the rows it copied."""

    def __init__(self):
        self.sql, self.copied = [], []

    def execute(self, sql, params=None):
        self.sql.append(sql)

    def copy_expert(self, sql, buffer):
        self.copied.extend(csv.reader(buffer))


def test_kommun_scope_keeps_the_kommuner_and_the_laws():
    lite = lite_store(COLUMNS, [labelled_row("u", kommun_code="0380"), labelled_row("s", kommun_code="0180"),
                                labelled_row("g", kommun_code="1480"), labelled_row("law", kommun_code=None)])
    scope = pg_store.kommun_scope(["0380", "0180"])
    assert pg_store.labelled_chunks(lite, scope) == (3, 0)
    cursor = RecordingCursor()
    assert pg_store._copy_range(cursor, lite, np.zeros((4, 4), dtype=np.float16), 0, 4, lambda n: None, scope) == 3
    copied = {row[COLUMNS.index("chunk_id") + 1] for row in cursor.copied if len(row) == len(COLUMNS) + 3}
    assert copied == {"u", "s", "law"}


def test_no_kommun_scope_keeps_everything():
    assert pg_store.kommun_scope(None) == pg_store.kommun_scope([]) == "1 = 1"


def test_kommun_scope_takes_only_kommun_codes():
    with pytest.raises(ValueError, match="Not kommun codes"):
        pg_store.kommun_scope(["0380", "0380'); DROP TABLE x; --"])
