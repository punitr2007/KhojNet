import os
import sqlite3
from pathlib import Path

import pytest

from khojnet import config

STATS: dict = {}
CORPUS = [config.RESEARCH / "sources", config.RESEARCH / "scraped_trials" / "pdfs"]


@pytest.fixture(scope="session")
def db(tmp_path_factory):
    """Fresh index of the real corpus, seeded from a persistent OCR cache so scans are OCR'd once ever."""
    if not config.RESEARCH.exists():
        pytest.skip("research corpus ../dtc-driver-hiring not present")
    data = tmp_path_factory.mktemp("data")
    os.environ["KHOJNET_DATA"] = str(data)
    os.environ["KHOJNET_DB"] = str(data / "khojnet.db")
    os.environ.setdefault("FASTEMBED_CACHE_PATH", str(config.ROOT / "data" / "models"))
    config.setup()
    from khojnet import store

    conn = store.connect()
    cache = config.ROOT / "data" / "test_ocr_cache.db"
    cache.parent.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(cache).executescript(
        "CREATE TABLE IF NOT EXISTS ocr_cache (sha256 TEXT, page INTEGER, dpi INTEGER, text TEXT, PRIMARY KEY (sha256, page, dpi));")
    conn.execute("ATTACH ? AS oc", (str(cache),))
    conn.execute("INSERT OR IGNORE INTO ocr_cache SELECT * FROM oc.ocr_cache")
    main = config.ROOT / "data" / "khojnet.db"  # reuse OCR already done by a real `khojnet ingest`
    if main.exists():
        conn.execute("ATTACH ? AS mn", (str(main),))
        conn.execute("INSERT OR IGNORE INTO ocr_cache SELECT * FROM mn.ocr_cache")
        conn.commit()
        conn.execute("DETACH mn")
    conn.commit()
    stats = store.ingest_paths(conn, CORPUS)
    conn.execute("INSERT OR IGNORE INTO oc.ocr_cache SELECT * FROM ocr_cache")
    conn.commit()
    conn.execute("DETACH oc")
    STATS.update(stats)
    return conn


@pytest.fixture
def bench(db):
    """Real-case identity for the homonym benchmark, kept out of the repo: set in .env (gitignored).
    KHOJNET_BENCH_PERSON = the accused driver's full name as reported;
    KHOJNET_BENCH_HOMONYM_DOC = file name of the older same-name judgment in the corpus."""
    person, doc = os.environ.get("KHOJNET_BENCH_PERSON"), os.environ.get("KHOJNET_BENCH_HOMONYM_DOC")
    if not (person and doc):
        pytest.skip("set KHOJNET_BENCH_PERSON and KHOJNET_BENCH_HOMONYM_DOC in .env to run the homonym benchmark")
    return person, doc


def doc_hits(hits, name):
    return [h for h in hits if Path(h["label"]).name == name]
