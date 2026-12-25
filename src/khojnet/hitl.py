"""Human-in-the-loop: exact lookup cards for gated portals, and a drop-folder watcher that ingests what the human saves."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from pathlib import Path

from . import config
from .anchors import Anchors, expand_statutes

log = logging.getLogger("khojnet.hitl")
DROP_TIER = {"court": "IN_OFFICIAL", "official": "IN_OFFICIAL", "news": "IN_NEWS"}
# Delhi district -> district court complex (verify on eCourts; North matters may also sit at Rohini).
COURT_COMPLEX = {"North": "Tis Hazari (or Rohini)", "Central": "Tis Hazari", "West": "Tis Hazari",
                 "South": "Saket", "South East": "Saket", "East": "Karkardooma", "North East": "Karkardooma",
                 "Shahdara": "Karkardooma", "North West": "Rohini", "Outer": "Rohini", "South West": "Dwarka",
                 "New Delhi": "Patiala House"}


def _sections(a: Anchors) -> str:
    s = sorted(expand_statutes(a.statutes))
    return ", ".join(s) + " (IPC before 1 Jul 2024, BNS after)" if s else "(none given; leave blank)"


def _fields(url: str, a: Anchors) -> tuple[str, list[tuple[str, str]], str]:
    j = lambda xs: ", ".join(sorted(map(str, xs))) or "(unknown)"
    h = config.host(url)
    if "delhipolice" in h:
        return ("Delhi Police → Citizen Services → View FIR", [
            ("District", j(a.districts)), ("Police Station", j(a.police_stations)), ("Year", j(a.years)),
            ("FIR No.", "(if known; otherwise list all FIRs for the year and filter by sections)"),
            ("Sections to look for", _sections(a))], "court")
    if "ecourts" in h:
        complexes = sorted({COURT_COMPLEX.get(d, "(check)") for d in a.districts}) or ["(choose by district)"]
        return ("eCourts Services → Case Status → FIR Number / Party Name", [
            ("State", j(a.states)), ("District", j(a.districts)), ("Court Complex", ", ".join(complexes)),
            ("Police Station (FIR tab)", j(a.police_stations)), ("FIR Year / Case Year", j(a.years)),
            ("Party Name", j(a.persons)), ("Case type", "Criminal (MM) / MACT")], "court")
    if "gem.gov.in" in h:
        return ("GeM → Contracts / Bid Results", [
            ("Buyer organisation", j(a.employers)), ("Category", "Manpower outsourcing / Hiring of buses"),
            ("Date range", j(a.years))], "official")
    if "indiankanoon" in h:
        q = " ".join([f'"{p}"' for p in sorted(a.persons)] + [f'"{p}"' for p in sorted(a.police_stations)]
                     + [s.split()[1] for s in sorted(expand_statutes(a.statutes))])
        return ("Indian Kanoon search (open in your browser)", [("Search string", q or "(add names)"),
                                                                 ("Court filter", "Delhi High Court / Supreme Court")], "court")
    return ("Open in a normal browser", [("URL", url)], "official")


def card(url: str, a: Anchors, reason: str) -> Path:
    cid = hashlib.sha1(json.dumps([url, a.to_json()], sort_keys=True).encode()).hexdigest()[:10]
    portal, fields, folder = _fields(url, a)
    rows = "\n".join(f"| {k} | {v} |" for k, v in fields)
    # The same lookup asked in another way (say, with other sections) reuses the open card instead of adding a twin.
    who = lambda fs: {(k, v) for k, v in fs if k.startswith(("District", "Police Station", "Year", "FIR Year", "Party", "URL", "Search"))}
    for p in open_cards():
        c = read_card(p)
        if c["url"] == url and c["portal"] == portal and who([(f["name"], f["value"]) for f in c["fields"]]) == who(fields):
            return p
    text = f"""# HITL lookup card `{cid}`

**Portal:** {portal}
**URL:** {url}
**Why a human:** {reason}. KhojNet does not solve CAPTCHAs or bypass WAFs.

| Field | Enter / select |
| --- | --- |
{rows}

**Then:** save the PDF/HTML result as `{config.data_dir() / 'drop' / folder}/{cid}__<name>.pdf` (or .html).
`khojnet watch` indexes it within seconds and marks this card resolved.

Status: open
"""
    p = config.data_dir() / "hitl" / f"{cid}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(text, encoding="utf-8")
    return p


def open_cards() -> list[Path]:
    return sorted(p for p in (config.data_dir() / "hitl").glob("*.md") if "Status: open" in p.read_text(encoding="utf-8"))


def read_card(p: Path) -> dict:
    t = p.read_text(encoding="utf-8")
    grab = lambda rx: (m.group(1).strip() if (m := re.search(rx, t, re.M)) else "")
    status = grab(r"^Status: (.+)$")
    return {"id": p.stem, "portal": grab(r"^\*\*Portal:\*\* (.+)$"), "url": grab(r"^\*\*URL:\*\* (.+)$"),
            "reason": grab(r"^\*\*Why a human:\*\* (.+?)\. KhojNet does not"),
            "fields": [{"name": k.strip(), "value": v.strip()} for k, v in re.findall(r"^\| (.+?) \| (.+) \|$", t, re.M)
                       if k not in ("Field", "---")],
            "folder": grab(r"/drop/(court|official|news)/") or "official", "open": status == "open", "status": status,
            "created": p.stat().st_mtime}


def resolve(card_id: str, sha: str) -> None:
    p = config.data_dir() / "hitl" / f"{card_id}.md"
    if p.exists() and "Status: open" in (t := p.read_text(encoding="utf-8")):
        p.write_text(t.replace("Status: open", f"Status: resolved by {sha}"), encoding="utf-8")


def scan_drop(db, on_start=lambda name: None) -> list[dict]:
    """Ingest every new file in data/drop/<court|official|news>/; resolve cards named in the filename prefix.
    A file that cannot be read moves to data/drop/failed/ so it is reported once and never blocks the rest."""
    from . import store

    done = []
    for folder, tier in DROP_TIER.items():
        for f in sorted((config.data_dir() / "drop" / folder).glob("*")):
            if not f.is_file() or f.suffix.lower() not in store.INGEST_EXT:
                continue
            sha = store.sha256_file(f)
            known = db.execute("SELECT id FROM documents WHERE sha256=?", (sha,)).fetchone()
            cid = f.name.split("__", 1)[0] if "__" in f.name else None
            if known:
                if cid:  # the human saved something already archived: the lookup is still answered
                    resolve(cid, sha)
                continue
            on_start(f.name)
            try:
                did = store.ingest_file(db, f, tier=tier, label=f"drop/{folder}/{f.name}")
            except Exception as e:
                log.warning("cannot index %s: %s", f.name, e)
                failed = config.data_dir() / "drop" / "failed"
                failed.mkdir(exist_ok=True)
                f.replace(failed / f.name)
                done.append({"file": str(failed / f.name), "doc_id": None, "card": cid, "error": f"{type(e).__name__}: {e}"})
                continue
            if cid:
                resolve(cid, sha)
            done.append({"file": str(f), "doc_id": did, "card": cid})
    return done


def watch(db, interval: float = 5.0, once: bool = False) -> None:
    # shortcut: polling, not inotify; fine for a hand-fed drop folder, switch to watchdog if it ever holds 10k+ files.
    while True:
        for d in scan_drop(db):
            what = f"could not read {d['file']}: {d['error']}" if d.get("error") else f"indexed {d['file']} (doc {d['doc_id']})"
            print(what + (f", card {d['card']}" if d["card"] else ""), flush=True)
        if once:
            return
        time.sleep(interval)
