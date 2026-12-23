"""SQLite store: archive + documents + chunks, FTS5 BM25 + dense cosine + metadata filters + rerank."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

import numpy as np

from . import config
from .anchors import Anchors, expand_statutes, extract
from .extract import html_units, pdf_units, windows

log = logging.getLogger("khojnet.store")

EMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
# shortcut: English-only reranker; switch to jinaai/jina-reranker-v2-base-multilingual when Hindi OCR chunks matter.
RERANK_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
TIER_WEIGHT = {"IN_OFFICIAL": 1.0, "IN_NEWS": 0.85, "GLOBAL_FALLBACK": 0.7}
INGEST_EXT = {".pdf", ".html", ".htm", ".md"}  # not .txt: trial sidecars are raw pypdf dumps

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL, url TEXT, label TEXT, local_path TEXT,
  fetched_at TEXT, http_status INTEGER, tier TEXT, doc_type TEXT, jurisdiction_state TEXT, year INTEGER,
  anchors_json TEXT);
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY, doc_id INTEGER REFERENCES documents(id), page INTEGER, section TEXT, text TEXT,
  ocr INTEGER, source_tier TEXT, doc_type TEXT, jurisdiction_state TEXT, year INTEGER, anchors_json TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content='chunks', content_rowid='id');
CREATE TABLE IF NOT EXISTS embeddings (chunk_id INTEGER PRIMARY KEY, vec BLOB);
CREATE TABLE IF NOT EXISTS ocr_cache (sha256 TEXT, page INTEGER, dpi INTEGER, text TEXT, PRIMARY KEY (sha256, page, dpi));
CREATE TABLE IF NOT EXISTS not_retrieved (url TEXT PRIMARY KEY, reason TEXT, at TEXT, card TEXT);
"""
FILTER_COLS = {"jurisdiction_state", "source_tier", "doc_type", "year"}
_STOP = set("""a an and are as at be by for from has have in into is it of on or that the this to was were with what which
who whom how why when where find plus records record status about any all between does do did their there these those""".split())


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or config.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


@cache
def embedder():
    from fastembed import TextEmbedding
    return TextEmbedding(EMBED_MODEL)


@cache
def reranker():
    from fastembed.rerank.cross_encoder import TextCrossEncoder
    return TextCrossEncoder(RERANK_MODEL)


def embed(texts: list[str]) -> np.ndarray:
    v = np.array(list(embedder().embed(texts)), dtype=np.float32)
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _doc_type(path: Path, url: str) -> str:
    s = f"{path} {url}".lower()
    if re.search(r"\bfir\b", s):
        return "fir"
    for key, kind in (("court", "court"), ("kanoon", "court"), ("tender", "tender"), ("amend", "tender"),
                      ("rfp", "tender"), ("circular", "circular"), ("recruit", "recruitment"), ("notice", "notice"),
                      ("loksabha", "parliament"), ("lsauq", "parliament"), ("permit", "rules"), ("rr-amend", "rules"),
                      ("news", "news")):
        if key in s:
            return kind
    return path.suffix.lstrip(".") or "doc"


def _primary_year(years) -> int | None:
    ys = [y for y in years if y <= datetime.now(UTC).year]
    return max(ys) if ys else None


def _primary_state(a: Anchors) -> str | None:
    return "Delhi" if "Delhi" in a.states else (sorted(a.states)[0] if a.states else None)


def ingest_file(db: sqlite3.Connection, path: Path, *, tier: str, url: str | None = None,
                http_status: int | None = None, label: str | None = None) -> int | None:
    """Archive + index one file. Returns new doc id, or None if this SHA-256 is already indexed."""
    sha = sha256_file(path)
    if db.execute("SELECT 1 FROM documents WHERE sha256=?", (sha,)).fetchone():
        return None
    dest = config.data_dir() / "archive" / sha[:2] / f"{sha}{path.suffix.lower()}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copy2(path, dest)
    url = url or str(path)
    label = label or path.name

    ext = path.suffix.lower()
    if ext == ".pdf":
        get = lambda p: (r := db.execute("SELECT text FROM ocr_cache WHERE sha256=? AND page=? AND dpi=?",
                                         (sha, p, _dpi())).fetchone()) and r[0]
        put = lambda p, t: db.execute("INSERT OR REPLACE INTO ocr_cache VALUES (?,?,?,?)", (sha, p, _dpi(), t))
        units = list(pdf_units(str(path), (get, put)))
    elif ext in {".html", ".htm"}:
        units = list(html_units(path.read_text(encoding="utf-8", errors="ignore")))
    else:
        from .extract import Unit
        units = [Unit(None, "text", path.read_text(encoding="utf-8", errors="ignore"))]

    # HTML headings (e.g. "Delhi Transport Corporation vs <name>") go into the chunk text so FTS and the gate see them.
    pieces = [(u, w if u.page or u.section in ("top", "text") else f"{u.section}\n{w}")
              for u in units for w in windows(u.text) if len(w) >= 40]
    chunk_anchors = [extract(w) for u, w in pieces]
    doc_a = Anchors()
    for a in chunk_anchors:
        doc_a = doc_a | a
    doc_type = _doc_type(path, url)
    cur = db.execute(
        "INSERT INTO documents (sha256,url,label,local_path,fetched_at,http_status,tier,doc_type,jurisdiction_state,year,anchors_json)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (sha, url, label, str(dest), datetime.now(UTC).isoformat(timespec="seconds"), http_status, tier, doc_type,
         _primary_state(doc_a), _primary_year(doc_a.years), json.dumps(doc_a.to_json())))
    doc_id = cur.lastrowid
    texts = []
    for (u, w), a in zip(pieces, chunk_anchors):
        c = db.execute(
            "INSERT INTO chunks (doc_id,page,section,text,ocr,source_tier,doc_type,jurisdiction_state,year,anchors_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (doc_id, u.page, u.section, w, int(u.ocr), tier, doc_type, _primary_state(doc_a),
             _primary_year(doc_a.years), json.dumps(a.to_json())))
        db.execute("INSERT INTO chunks_fts(rowid, text) VALUES (?,?)", (c.lastrowid, w))
        texts.append((c.lastrowid, w))
    for i in range(0, len(texts), 64):
        batch = texts[i:i + 64]
        for (cid, _), v in zip(batch, embed([t for _, t in batch])):
            db.execute("INSERT INTO embeddings VALUES (?,?)", (cid, v.tobytes()))
    db.commit()
    log.info("ingested %s: %d chunks", label, len(texts))
    return doc_id


def _dpi() -> int:
    return int(os.environ.get("OCR_DPI", "200"))


# --- corpus ingest ---------------------------------------------------------

FOLDER_TIER = {"official": "IN_OFFICIAL", "court": "IN_OFFICIAL", "news": "IN_NEWS"}


def manifest_urls() -> dict[str, str]:
    """basename -> original URL, from both scraping-trial manifests."""
    out = {}
    for m in ("scraped_trials/pdfs/discovered_pdfs_summary.json", "scraped_trials/followup_results.json"):
        p = config.RESEARCH / m
        if p.exists():
            for e in json.loads(p.read_text(encoding="utf-8")):
                if e.get("saved_path") and e.get("url"):
                    out[Path(e["saved_path"]).name] = e["url"]
    return out


def ingest_paths(db: sqlite3.Connection, paths: list[Path], tier: str | None = None) -> dict:
    urls = manifest_urls()
    stats = {"new": 0, "skipped": 0, "files": 0}
    files = [f for p in paths for f in (sorted(p.rglob("*")) if p.is_dir() else [p])]
    for f in files:
        if not f.is_file() or f.suffix.lower() not in INGEST_EXT or f.name.lower() == "readme.md":
            continue
        stats["files"] += 1
        url = urls.get(f.name)
        t = tier or next((FOLDER_TIER[part] for part in reversed(f.parts) if part in FOLDER_TIER), None)
        t = t or (config.tier_of(url) if url else "IN_OFFICIAL")
        label = _label(f)
        did = ingest_file(db, f, tier=t, url=url, label=label)
        stats["new" if did else "skipped"] += 1
    stats["documents"] = db.execute("SELECT count(*) FROM documents").fetchone()[0]
    stats["chunks"] = db.execute("SELECT count(*) FROM chunks").fetchone()[0]
    stats["ocr_pages"] = db.execute("SELECT count(DISTINCT doc_id||'-'||page) FROM chunks WHERE ocr=1").fetchone()[0]
    return stats


def _label(f: Path) -> str:
    parts = f.parts
    for anchor in ("sources", "scraped_trials", "drop", "archive"):
        if anchor in parts:
            return "/".join(parts[parts.index(anchor):])
    return f.name


# --- search ----------------------------------------------------------------

def fts_query(text: str, anchors: Anchors | None = None) -> str:
    words = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}|\d{3,4}", text) if w.lower() not in _STOP}
    if anchors:
        for s in expand_statutes(anchors.statutes):
            words.add(re.sub(r"\D", "", s.split()[1]) or s)
    return " OR ".join(f'"{w}"' for w in sorted(words)) or '""'


def _where(filters: dict | None) -> tuple[str, list]:
    if not filters:
        return "", []
    clauses, args = [], []
    for k, v in filters.items():
        if k not in FILTER_COLS:
            raise ValueError(f"unknown filter {k}")
        if k == "year" and isinstance(v, (tuple, list)) and len(v) == 2:
            clauses.append("c.year BETWEEN ? AND ?")
            args += list(v)
        elif isinstance(v, (list, tuple, set)):
            clauses.append(f"c.{k} IN ({','.join('?' * len(v))})")
            args += list(v)
        else:
            clauses.append(f"c.{k} = ?")
            args.append(v)
    return " AND " + " AND ".join(clauses), args


def search(db: sqlite3.Connection, text: str, *, anchors: Anchors | None = None, filters: dict | None = None,
           k: int = 20, rerank: bool = True) -> list[dict]:
    where, args = _where(filters)
    lexical = [r[0] for r in db.execute(
        f"SELECT c.id FROM chunks_fts f JOIN chunks c ON c.id=f.rowid WHERE chunks_fts MATCH ? {where}"
        " ORDER BY bm25(chunks_fts) LIMIT 50", [fts_query(text, anchors), *args])]
    rows = db.execute(f"SELECT c.id, e.vec FROM chunks c JOIN embeddings e ON e.chunk_id=c.id WHERE 1=1 {where}", args).fetchall()
    dense: list[int] = []
    if rows:
        # shortcut: brute-force cosine, fine to ~200k chunks; move to sqlite-vec when slower than 200 ms.
        mat = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32).reshape(len(rows), -1)
        sims = mat @ embed([text])[0]
        dense = [rows[i][0] for i in np.argsort(-sims)[:50]]
    fused: dict[int, float] = {}
    for ranked in (lexical, dense):
        for rank, cid in enumerate(ranked):
            fused[cid] = fused.get(cid, 0.0) + 1.0 / (60 + rank + 1)
    hits = [_hit(db, cid) for cid in fused]
    for h in hits:
        h["score"] = fused[h["chunk_id"]] * TIER_WEIGHT.get(h["tier"], 0.7)
    hits.sort(key=lambda h: -h["score"])
    hits = hits[: max(k, 20)]
    if rerank and hits:
        logits = list(reranker().rerank(text, [h["text"] for h in hits]))
        for h, z in zip(hits, logits):
            h["rerank"] = float(z)
            h["score"] = (1 / (1 + math.exp(-z))) * TIER_WEIGHT.get(h["tier"], 0.7)
        hits.sort(key=lambda h: -h["score"])
    return diversify(hits)[:k]


def diversify(hits: list[dict]) -> list[dict]:
    """Best chunk of every document first (score order), then each document's 2nd chunk, and so on."""
    seen: dict[int, int] = {}
    for h in hits:
        h["_round"] = seen[h["doc_id"]] = seen.get(h["doc_id"], -1) + 1
    return sorted(hits, key=lambda h: h.pop("_round"))  # stable: keeps score order inside a round


def docs_naming(db: sqlite3.Connection, persons) -> dict[int, set[str]]:
    """doc_id -> full names (not given names alone) that occur anywhere in the document."""
    out: dict[int, set[str]] = {}
    for p in persons:
        phrase = '"' + p.replace('"', "") + '"'
        for (doc_id,) in db.execute("SELECT DISTINCT c.doc_id FROM chunks_fts f JOIN chunks c ON c.id=f.rowid "
                                    "WHERE chunks_fts MATCH ?", (phrase,)):
            out.setdefault(doc_id, set()).add(p)
    return out


def _hit(db: sqlite3.Connection, cid: int) -> dict:
    r = db.execute("SELECT c.*, d.url, d.label, d.anchors_json AS doc_anchors, d.year AS doc_year FROM chunks c "
                   "JOIN documents d ON d.id=c.doc_id WHERE c.id=?", (cid,)).fetchone()
    cite = f"{r['label']}#p{r['page']}" if r["page"] else (r["url"] if str(r["url"]).startswith("http") else r["label"])
    return {"chunk_id": cid, "id": f"C{cid}", "doc_id": r["doc_id"], "label": r["label"], "url": r["url"],
            "page": r["page"], "section": r["section"], "text": r["text"], "tier": r["source_tier"],
            "doc_type": r["doc_type"], "year": r["doc_year"], "cite": f"[{cite}]",
            "anchors": Anchors.from_json(json.loads(r["anchors_json"])),
            "doc_anchors": Anchors.from_json(json.loads(r["doc_anchors"]))}
