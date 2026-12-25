"""Local web app: `khojnet serve`. One investigator, one machine, bound to 127.0.0.1."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
from collections import deque
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import config, hitl, router, store, synth
from .anchors import STATES

log = logging.getLogger("khojnet.server")
WEB = Path(__file__).parent / "web"
MAX_UPLOAD = 200 * 1024 * 1024
ACTIVITY: deque[dict] = deque(maxlen=30)  # newest first: fetches and drop-folder files
_ids = count(1)
_slots = threading.Semaphore(2)  # investigations are CPU-heavy (embedding + reranking)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _activity(label: str) -> dict:
    a = {"id": next(_ids), "label": label, "status": "running", "detail": "", "doc_id": None, "card": None, "at": _now()}
    ACTIVITY.appendleft(a)
    return a


def _spawn(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


def _need(value, message: str):
    if not value:
        raise HTTPException(400, message)
    return value


# --- investigations --------------------------------------------------------

def _run(iid: int, query: str, state: str | None, online: bool, use_llm: bool) -> None:
    db = store.connect()

    def save(**cols) -> None:
        with db:
            db.execute(f"UPDATE investigations SET {', '.join(f'{c}=?' for c in cols)} WHERE id=?", (*cols.values(), iid))

    try:
        with _slots:
            save(status="running", stage="Reading the question")
            r = router.investigate(db, query, state=state, online=online, use_llm=use_llm, progress=lambda s: save(stage=s))
        for s in r["sections"]:
            s["hitl_cards"] = [Path(p).stem for p in s["hitl_cards"]]
        save(status="done", stage=None, finished_at=_now(), result_json=json.dumps(r, default=str, ensure_ascii=False))
    except Exception as e:
        log.exception("investigation %s failed", iid)
        save(status="failed", stage=None, finished_at=_now(), error=f"{type(e).__name__}: {e}")
    finally:
        db.close()


def list_investigations(_: Request) -> JSONResponse:
    rows = store.connect().execute("SELECT id, query, state, status, created_at FROM investigations ORDER BY id DESC LIMIT 50")
    return JSONResponse([dict(r) for r in rows])


async def create_investigation(req: Request) -> JSONResponse:
    b = await req.json()
    query = _need(str(b.get("query") or "").strip(), "Write a question first.")
    if len(query) > 2000:
        raise HTTPException(400, "Keep the question under 2,000 characters.")
    state, online, use_llm = b.get("state") or None, bool(b.get("online")), bool(b.get("use_llm", True))
    db = store.connect()
    with db:
        iid = db.execute("INSERT INTO investigations (query,state,online,use_llm,status,stage,created_at) VALUES (?,?,?,?,?,?,?)",
                         (query, state, online, use_llm, "running", "Waiting for a free slot", _now())).lastrowid
    db.close()
    _spawn(_run, iid, query, state, online, use_llm)
    return JSONResponse({"id": iid}, 201)


def get_investigation(req: Request) -> JSONResponse:
    r = store.connect().execute("SELECT * FROM investigations WHERE id=?", (req.path_params["id"],)).fetchone()
    if not r:
        raise HTTPException(404, "That investigation no longer exists.")
    d = dict(r)
    d["result"] = json.loads(d.pop("result_json") or "null")
    return JSONResponse(d)


def delete_investigation(req: Request) -> Response:
    db = store.connect()
    with db:
        db.execute("DELETE FROM investigations WHERE id=?", (req.path_params["id"],))
    return Response(status_code=204)


# --- archive ---------------------------------------------------------------

_DOC = ("SELECT d.id, d.label, d.url, d.local_path, d.sha256, d.fetched_at, d.http_status, d.tier, d.doc_type, "
        "d.jurisdiction_state, count(c.id) AS passages, max(c.page) AS pages, max(c.ocr) AS ocr "
        "FROM documents d LEFT JOIN chunks c ON c.doc_id=d.id ")


def _doc(r) -> dict:
    d = dict(r)
    d["title"] = store.title(d["label"], d.pop("local_path"))
    d["url"] = d["url"] if str(d["url"]).startswith("http") else None
    return d


def list_documents(_: Request) -> JSONResponse:
    return JSONResponse([_doc(r) for r in store.connect().execute(_DOC + "GROUP BY d.id ORDER BY d.id DESC")])


def get_document(req: Request) -> JSONResponse:
    db, i = store.connect(), req.path_params["id"]
    r = db.execute(_DOC + "WHERE d.id=? GROUP BY d.id", (i,)).fetchone()
    if not r:
        raise HTTPException(404, "That record is not in the archive.")
    passages = db.execute("SELECT id, page, section, text, ocr FROM chunks WHERE doc_id=? ORDER BY id LIMIT 60 OFFSET ?",
                          (i, max(0, int(req.query_params.get("offset", 0))))).fetchall()
    return JSONResponse({**_doc(r), "items": [dict(p) for p in passages]})


def document_file(req: Request) -> Response:
    r = store.connect().execute("SELECT local_path FROM documents WHERE id=?", (req.path_params["id"],)).fetchone()
    if not r or not Path(r[0]).exists():
        raise HTTPException(404, "The archived file is missing.")
    p = Path(r[0])
    if p.suffix == ".pdf":
        return FileResponse(p, media_type="application/pdf", content_disposition_type="inline")
    # Archived pages are untrusted: no scripts, no network, no access to this origin.
    kind = "text/html" if p.suffix in {".html", ".htm"} else "text/plain"
    return FileResponse(p, media_type=f"{kind}; charset=utf-8", headers={
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"})


def search_passages(req: Request) -> JSONResponse:
    q = _need(req.query_params.get("q", "").strip(), "Type something to search for.")
    tier = req.query_params.get("tier")
    hits = store.search(store.connect(), q[:500], filters={"source_tier": tier} if tier else None, k=20)
    return JSONResponse([{**e, "score": round(h["score"], 3)} for e, h in zip(synth.pack(hits), hits)])


def tender_record(req: Request) -> JSONResponse:
    rows = store.connect().execute("SELECT c.text, d.label FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE d.id=? "
                                   "ORDER BY c.page, c.id", (req.path_params["id"],)).fetchall()
    _need(rows, "This record has no readable text.")
    try:
        return JSONResponse(synth.extract_tender("\n".join(r[0] for r in rows), rows[0][1]).model_dump())
    except Exception as e:
        raise HTTPException(502, f"The language model could not extract this record ({type(e).__name__}). Try again.") from e


# --- getting records in ----------------------------------------------------

def _public_url(url: str) -> str:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise HTTPException(400, "Enter a full web address starting with https://")
    try:
        ips = {i[4][0] for i in socket.getaddrinfo(u.hostname, None)}
    except OSError:
        raise HTTPException(400, f"Cannot find {u.hostname}. Check the address.") from None
    if not all(ipaddress.ip_address(ip.split("%")[0]).is_global for ip in ips):
        raise HTTPException(400, "Only public web addresses can be archived.")
    return url


FETCH_WORDS = {"unreadable": "The file is empty or damaged.",
               "blocked": "The site refused automated access. Do this one by hand.",
               "captcha": "This portal needs a person. Do this one by hand.",
               "js_shell": "The page only works interactively. Do this one by hand.",
               "not_found": "Page not found, and no archived copy exists."}


def _fetch(a: dict, url: str) -> None:
    from . import acquire

    db = store.connect()
    try:
        out = acquire.fetch(db, url)
        out = out.get("snapshot") or out
        a["doc_id"] = out.get("doc_id")
        a["card"] = Path(out["card"]).stem if out.get("card") else None
        ok = out["state"] in ("ok", "ok_rendered")
        a["detail"] = ("Added to the archive" if a["doc_id"] else "Already in the archive") if ok else \
            FETCH_WORDS.get(out["state"], out.get("error", out["state"]))
        a["status"] = "done" if ok else "needs_you" if a["card"] else "failed"
    except Exception as e:
        log.exception("fetch failed")
        a.update(status="failed", detail=f"{type(e).__name__}: {e}")
    finally:
        db.close()


async def fetch_url(req: Request) -> JSONResponse:
    url = await run_in_threadpool(_public_url, str((await req.json()).get("url") or "").strip())
    a = _activity(url)
    _spawn(_fetch, a, url)
    return JSONResponse(a, 202)


async def upload(req: Request) -> JSONResponse:
    """Raw body -> data/drop/<folder>/; the watcher indexes it and resolves the card named in the prefix."""
    folder, card = req.query_params.get("folder", ""), req.query_params.get("card", "")
    name = re.sub(r"[^\w.\- ]+", "_", Path(req.query_params.get("name", "")).name).strip(". ")[-120:]
    if folder not in hitl.DROP_TIER:
        raise HTTPException(400, "Say whether this is an official, court or news record.")
    if card and not re.fullmatch(r"[0-9a-f]{10}", card):
        raise HTTPException(400, "Unknown lookup.")
    if Path(name).suffix.lower() not in store.INGEST_EXT:
        raise HTTPException(400, "Use a PDF, HTML or Markdown file.")
    dest = config.data_dir() / "drop" / folder / (f"{card}__{name}" if card else name)
    tmp, size = dest.with_name(f".{dest.name}.{next(_ids)}.part"), 0
    try:
        with open(tmp, "wb") as f:
            async for part in req.stream():
                size += len(part)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, "Files can be up to 200 MB.")
                f.write(part)
        _need(size, "That file is empty.")
        tmp.replace(dest)  # atomic: the watcher never sees half a file
    finally:
        tmp.unlink(missing_ok=True)
    return JSONResponse({"name": dest.name}, 202)


def _watch() -> None:
    db = store.connect()
    while True:
        current: list[dict] = []
        try:
            for d in hitl.scan_drop(db, on_start=lambda n: current.append(_activity(re.sub(r"^[0-9a-f]{10}__", "", n)))):
                a = next((x for x in current if x["status"] == "running"), None) or _activity(Path(d["file"]).name)
                a.update(status="failed" if d.get("error") else "done", doc_id=d["doc_id"], card=d["card"],
                         detail="This file could not be read. It was moved to data/drop/failed." if d.get("error")
                         else "Added to the archive")
        except Exception:
            log.exception("drop folder scan failed")
            for a in current:
                if a["status"] == "running":
                    a.update(status="failed", detail="Indexing stopped. It will be retried.")
        time.sleep(3)


# --- lookups and status ----------------------------------------------------

def list_cards(_: Request) -> JSONResponse:
    cards = [hitl.read_card(p) for p in (config.data_dir() / "hitl").glob("*.md")]
    return JSONResponse(sorted(cards, key=lambda c: (not c["open"], -c["created"])))


def status(_: Request) -> JSONResponse:
    db = store.connect()
    return JSONResponse({
        "records": db.execute("SELECT count(*) FROM documents").fetchone()[0],
        "passages": db.execute("SELECT count(*) FROM chunks").fetchone()[0],
        "model": os.environ.get("LLM_MODEL") if os.environ.get("LLM_API_KEY") else None,
        "open_lookups": len(hitl.open_cards()), "activity": list(ACTIVITY), "problems": PROBLEMS,
        "states": sorted(STATES)})


PROBLEMS: list[str] = []


# --- app -------------------------------------------------------------------

class Guard:
    """Other websites open in the same browser must not drive this app: writes need a header that forces a CORS
    preflight, which is never granted. Also sets a strict CSP on the app's own pages."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        if scope["method"] not in ("GET", "HEAD") and headers.get(b"x-khojnet") != b"1":
            return await JSONResponse({"error": "Missing X-KhojNet header."}, 403)(scope, receive, send)

        async def send_(m):
            if m["type"] == "http.response.start" and not scope["path"].endswith("/file"):
                m["headers"] = [*m["headers"], (b"content-security-policy", b"default-src 'self'; img-src 'self' data:; frame-ancestors 'none'"),
                                (b"x-content-type-options", b"nosniff"), (b"cache-control", b"no-cache")]
            await send(m)
        await self.app(scope, receive, send_)


async def _http_error(_: Request, e: HTTPException) -> JSONResponse:
    return JSONResponse({"error": e.detail}, e.status_code)


def create_app(watch: bool = True) -> Starlette:
    db = store.connect()
    with db:
        db.execute("UPDATE investigations SET status='failed', error='KhojNet was closed before this finished. Run it again.' "
                   "WHERE status='running'")
    db.close()
    PROBLEMS[:] = config.check_startup()
    if watch:
        _spawn(_watch)
        _spawn(lambda: (store.embedder(), store.reranker()))  # first question should not wait for model loading
    R = Route
    return Starlette(exception_handlers={HTTPException: _http_error}, middleware=[
        Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"]), Middleware(Guard)], routes=[
        R("/", lambda _: FileResponse(WEB / "index.html")),
        R("/api/status", status),
        R("/api/investigations", list_investigations),
        R("/api/investigations", create_investigation, methods=["POST"]),
        R("/api/investigations/{id:int}", get_investigation),
        R("/api/investigations/{id:int}", delete_investigation, methods=["DELETE"]),
        R("/api/documents", list_documents),
        R("/api/documents/{id:int}", get_document),
        R("/api/documents/{id:int}/file", document_file),
        R("/api/documents/{id:int}/tender", tender_record, methods=["POST"]),
        R("/api/search", search_passages),
        R("/api/fetch", fetch_url, methods=["POST"]),
        R("/api/upload", upload, methods=["POST"]),
        R("/api/cards", list_cards),
        Mount("/static", StaticFiles(directory=WEB)),
    ])


def main(port: int = 8790) -> None:
    config.setup()
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"Port {port} is already in use. Try: khojnet serve --port {port + 1}")
    print(f"KhojNet is running at http://127.0.0.1:{port}  (Ctrl+C to stop)", flush=True)
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")
