"""Fetch -> classify -> archive. Gated portals are never bypassed: they become HITL cards."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import httpx

from . import config, hitl, store
from .anchors import Anchors

log = logging.getLogger("khojnet.acquire")
UA = "KhojNet/0.1 (public-record research; respects CAPTCHA/robots, no bypass)"
# A real CAPTCHA is a form element or visible prompt; JS config like "internationalCaptcha":"0" is not.
_CAPTCHA_ATTR = re.compile(r"""(?:id|name|class)\s*=\s*["'][^"']*(?:captcha|recaptcha|securimage)""", re.I)
_CAPTCHA_TEXT = re.compile(r"captcha", re.I)
_CLOUDFLARE = re.compile(r"cf-chl|cf_chl_opt|just a moment\.\.\.|attention required! \| cloudflare|"
                         r"checking your browser|enable javascript and cookies to continue", re.I)
_TAGS = re.compile(r"<script.*?</script>|<style.*?</style>|<[^>]+>", re.S | re.I)


def visible_chars(html: str) -> int:
    return len(" ".join(_TAGS.sub(" ", html).split()))


def classify(status: int, body: str, url: str = "", content_type: str = "") -> str:
    """ok | not_found | blocked | captcha | js_shell"""
    if status == 404 or status == 410:
        return "not_found"
    if status in (401, 403, 429) or _CLOUDFLARE.search(body[:20000]):
        return "blocked"
    if url and config.is_gated(url):
        return "captcha"
    if "pdf" in content_type:
        return "ok"
    if _CAPTCHA_ATTR.search(body) or _CAPTCHA_TEXT.search(_TAGS.sub(" ", body)):
        return "captcha"
    if "html" in content_type or body.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        return "js_shell" if visible_chars(body) < 500 else "ok"
    return "ok" if body.strip() else "js_shell"


def _ext(url: str, content_type: str) -> str:
    if "pdf" in content_type or url.lower().split("?")[0].endswith(".pdf"):
        return ".pdf"
    return ".html" if "html" in content_type else ".md"


def _save_and_ingest(db: sqlite3.Connection, data: bytes, url: str, ext: str, tier: str, status: int) -> int | None:
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False, dir=config.data_dir()) as f:
        f.write(data)
    try:
        doc_id = store.ingest_file(db, Path(f.name), tier=tier, url=url, http_status=status, label=url)
        if row := db.execute("SELECT card FROM not_retrieved WHERE url=?", (url,)).fetchone():
            hitl.resolve(Path(row[0]).stem, store.sha256_file(Path(f.name)))  # it opened this time: nothing left to do by hand
            with db:
                db.execute("DELETE FROM not_retrieved WHERE url=?", (url,))
        return doc_id
    finally:
        Path(f.name).unlink(missing_ok=True)


def _not_retrieved(db: sqlite3.Connection, url: str, reason: str, anchors: Anchors | None) -> str:
    card = hitl.card(url, anchors or Anchors(), reason)
    db.execute("INSERT OR REPLACE INTO not_retrieved VALUES (?,?,?,?)",
               (url, reason, datetime.now(UTC).isoformat(timespec="seconds"), str(card)))
    db.commit()
    return str(card)


def fetch(db: sqlite3.Connection, url: str, *, tier: str | None = None, anchors: Anchors | None = None,
          client: httpx.Client | None = None, _wayback: bool = True) -> dict:
    """Never raises for a bad page or file: one unreadable PDF must not end an investigation."""
    try:
        return _fetch(db, url, tier, anchors, client, _wayback)
    except Exception as e:
        log.warning("could not archive %s: %s", url, type(e).__name__)
        return {"url": url, "state": "unreadable", "error": f"{type(e).__name__}: {e}"}


def _fetch(db: sqlite3.Connection, url: str, tier: str | None, anchors: Anchors | None,
           client: httpx.Client | None, _wayback: bool) -> dict:
    tier = tier or config.tier_of(url)
    if config.is_gated(url):
        return {"url": url, "state": "captcha", "card": _not_retrieved(db, url, "gated portal (CAPTCHA/WAF/login)", anchors)}
    client = client or httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=30)
    try:
        r = client.get(url)
    except httpx.HTTPError as e:
        return {"url": url, "state": "error", "error": f"{type(e).__name__}: {e}"}
    ctype = r.headers.get("content-type", "").lower()
    body = "" if "pdf" in ctype else r.text
    state = classify(r.status_code, body, url, ctype) if r.content else "unreadable"
    out = {"url": url, "state": state, "http_status": r.status_code}
    if state == "ok":
        out["doc_id"] = _save_and_ingest(db, r.content, url, _ext(url, ctype), tier, r.status_code)
    elif state == "js_shell":
        md = render_crawl4ai(url) or jina(url, client)
        if md and visible_chars(md) >= 500 and classify(200, md) not in ("blocked", "captcha"):
            out.update(state="ok_rendered", doc_id=_save_and_ingest(db, md.encode(), url, ".md", tier, r.status_code))
        else:
            out["card"] = _not_retrieved(db, url, "script shell: needs interactive session", anchors)
    elif state == "not_found" and _wayback:
        snap = wayback(url, client)
        out["wayback"] = snap
        if snap:
            out["snapshot"] = fetch(db, snap, tier="GLOBAL_FALLBACK", anchors=anchors, client=client, _wayback=False)
    elif state in ("captcha", "blocked"):
        out["card"] = _not_retrieved(db, url, f"{state} (HTTP {r.status_code})", anchors)
    return out


def wayback(url: str, client: httpx.Client) -> str | None:
    """Latest 200 snapshot. Availability API first; it times out server-side at times, so fall back to CDX."""
    try:
        snap = (client.get("https://archive.org/wayback/available", params={"url": url}).json()
                .get("archived_snapshots", {}).get("closest") or {})
        if snap.get("available"):
            return snap["url"]
    except (httpx.HTTPError, ValueError):
        pass
    try:
        rows = client.get("https://web.archive.org/cdx/search/cdx", params={
            "url": url, "output": "json", "limit": "-1", "filter": "statuscode:200", "fl": "timestamp,original"},
            timeout=60).json()
        return f"https://web.archive.org/web/{rows[1][0]}/{rows[1][1]}" if len(rows) > 1 else None
    except (httpx.HTTPError, ValueError, IndexError):
        return None


def jina(url: str, client: httpx.Client) -> str | None:
    try:
        r = client.get("https://r.jina.ai/" + quote(url, safe=":/?&=%"), timeout=60)
        return r.text if r.status_code == 200 else None
    except httpx.HTTPError:
        return None


def render_crawl4ai(url: str) -> str | None:
    """Headless Chromium over CDP (pattern from dtc-driver-hiring/scraper_trials/run_trials.py)."""
    chromium = shutil.which("chromium") or shutil.which("chromium-browser")
    if not chromium:
        return None
    from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    profile = tempfile.mkdtemp(prefix="cdp-", dir=config.data_dir() / ".crawl4ai")
    proc = subprocess.Popen([chromium, "--headless=new", "--disable-gpu", f"--remote-debugging-port={port}",
                             f"--user-data-dir={profile}", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    async def run() -> str | None:
        await asyncio.sleep(1.5)
        cfg = BrowserConfig(browser_mode="cdp", cdp_url=f"http://127.0.0.1:{port}", headless=True, verbose=False)
        async with AsyncWebCrawler(config=cfg) as crawler:
            res = await crawler.arun(url=url, config=CrawlerRunConfig(page_timeout=25000, verbose=False))
            return str(res.markdown or "") if res.success and getattr(res, "status_code", 200) not in (403, 429) else None

    try:
        with contextlib.redirect_stdout(sys.stderr):  # Crawl4AI prints banners; stdout is the MCP channel
            return asyncio.run(run())
    except Exception as e:
        log.warning("crawl4ai failed for %s: %s", url, type(e).__name__)
        return None
    finally:
        proc.terminate()
        shutil.rmtree(profile, ignore_errors=True)
