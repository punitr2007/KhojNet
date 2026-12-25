"""Split a brief into sub-queries, then run Stage A (local) -> B (Tier 1) -> C (Tier 2) -> D (Tier 3 fallback)."""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from . import config, gate, hitl, store, synth
from .anchors import Anchors, expand_statutes, extract

log = logging.getLogger("khojnet.router")
_INCIDENT = re.compile(r"\b(accident|crash|fir|case|incident|arrest\w*|custody|remand|rash|collision|killed|injured)\b", re.I)
_HIRING = re.compile(r"\b(hir\w*|recruit\w*|driver|licen[cs]e|psv|badge|training|eligib\w*)\b", re.I)
_TENDER = re.compile(r"\b(tender|concession|rfp|gcc|contractors?|operators?|procure\w*|e-?bus)\b", re.I)  # not "contract driver"
_SPLIT = re.compile(r"\s*(?:;|\bplus\b|\bas well as\b|\balso\b|\band then\b)\s*", re.I)
BNS_FROM = 2024  # BNS in force from 1 July 2024


@dataclass
class SubQuery:
    kind: str  # "incident" | "rules"
    text: str
    anchors: Anchors
    question: str = ""  # the user's own wording, when `text` has search terms added

    def to_json(self) -> dict:
        return {"kind": self.kind, "text": self.text, "anchors": self.anchors.to_json()}


def _default_statutes(years) -> set[str]:
    """Road-accident sections for the code in force that year (aliases added later)."""
    out = set()
    for y in years or [BNS_FROM]:
        if y <= BNS_FROM:  # 2024 straddles the switch, so it gets both codes
            out |= {"IPC 279", "IPC 337", "IPC 338", "IPC 304A"}
        if y >= BNS_FROM:
            out |= {"BNS 281", "BNS 125", "BNS 106"}
    return out


def split(query: str, state: str | None = None) -> list[SubQuery]:
    full = extract(f"{query} {state or ''}", is_query=True)
    segments = [s.strip(" ,.&") for s in _SPLIT.split(query) if s.strip(" ,.&")]
    subs: list[SubQuery] = []
    rules_text = []
    for seg in segments:
        a = extract(f"{seg} {state or ''}", is_query=True)
        incident = bool(a.police_stations or a.statutes or (_INCIDENT.search(seg) and (a.years or a.persons
                            # "penalties after a fatal accident under the concession agreement" is about the contract,
                            # even when another part of the question names a person
                            or (full.persons and not _TENDER.search(seg))))
                        # a bare question about a named person still needs the gate
                        or (a.persons and not _TENDER.search(seg) and not _HIRING.search(seg)))
        if not incident:
            rules_text.append(seg)
            continue
        statutes = a.statutes or (_default_statutes(a.years) if _INCIDENT.search(seg) else frozenset())
        for ps in sorted(a.police_stations) or [None]:
            pa = extract(f"{seg} {ps or ''} {state or ''}", is_query=True) if ps else a
            subs.append(SubQuery("incident", seg, Anchors(
                states=pa.states or full.states, districts=pa.districts,
                police_stations=frozenset({ps}) if ps else frozenset(), years=a.years or full.years,
                statutes=expand_statutes(statutes), persons=full.persons, employers=full.employers)))
    if rules_text or not subs:
        text = question = " ".join(rules_text) or query
        if _HIRING.search(text):
            text += " driver licence experience years PSV badge eligibility verification training"
        if _TENDER.search(text):
            text += " concession agreement tender operator electric bus"
        subs.append(SubQuery("rules", text, Anchors(states=full.states, employers=full.employers), question))
    return subs


def coverage(kept: list[dict]) -> int:
    floor = config.tiers()["router"]["score_floor"]
    return sum(1 for h in kept if h["tier"] == "IN_OFFICIAL" and h["score"] > floor)


def plan(db: sqlite3.Connection, sub: SubQuery, *, online: bool = False, filters: dict | None = None, k: int = 14,
         progress: Callable[[str], None] = lambda _: None) -> dict:
    def stage_a():
        hits = store.search(db, sub.text, question=sub.question, anchors=sub.anchors, filters=filters, k=k)
        named = store.docs_naming(db, sub.anchors.persons)
        if not filters:  # every record that states the full name is judged, even when search ranked it out of sight
            hits += [h for d in sorted(set(named) - {h["doc_id"] for h in hits})
                     if (h := store.naming_hit(db, d, named[d]))]
        for h in hits:
            h["checks"] = gate.compare(sub.anchors, h, named)
        kept_, excluded_ = gate.gate(sub.anchors, hits, named)
        if sub.kind == "incident":  # incident evidence must name the person or PS; the rest is off-topic, not a homonym
            kept_ = [h for h in kept_ if any(gate.mentions(h, sub.anchors, named))]
        have = {h["chunk_id"] for h in kept_}  # a rule travels with the order that amended it
        for d in dict.fromkeys(h["doc_id"] for h in kept_ if h["tier"] == "IN_OFFICIAL"):
            kept_ += [h | {"checks": []} for h in store.amendment_hits(db, d) if h["chunk_id"] not in have]
        return kept_, excluded_

    progress("Searching the archive")
    kept, excluded = stage_a()
    stages = ["A:local"]
    fetched: list[dict] = []
    need = config.tiers()["router"]["min_official_hits"]
    if online and coverage(kept) < need:
        from . import acquire
        for name, what, domains in (("B:tier1", "Indian official portals", config.tiers()["tier1"]["extra"][:10]),
                                    ("C:tier2", "Indian press", config.tiers()["tier2"]["domains"][:10]),
                                    ("D:tier3", "foreign and archive sources", config.tiers()["tier3"]["domains"])):
            stages.append(name)
            progress(f"Searching {what}")
            for url in discover(sub.question or sub.text, domains):
                progress(f"Reading {config.host(url)}")
                fetched.append(acquire.fetch(db, url, anchors=sub.anchors))
            kept, excluded = stage_a()
            if coverage(kept) >= need:
                break
    cards = []
    if is_case(sub) and not any(h["doc_type"] in ("court", "fir") for h in kept):
        for portal in ("https://delhipolice.gov.in/", "https://services.ecourts.gov.in/"):
            cards.append(str(hitl.card(portal, sub.anchors, "no matching official record in the archive")))
    return {"sub": sub, "kept": kept, "excluded": excluded, "stages": stages, "fetched": fetched, "cards": cards,
            "coverage": coverage(kept)}


def is_case(sub: SubQuery) -> bool:
    """A police or court matter, as opposed to a plain question about a named person."""
    return sub.kind == "incident" and bool(sub.anchors.police_stations or sub.anchors.statutes)


def discover(text: str, domains: list[str], max_results: int = 5) -> list[str]:
    from ddgs import DDGS

    q = re.sub(r"\s+", " ", text)[:200] + " (" + " OR ".join(f"site:{d}" for d in domains) + ")"
    for _ in range(3):  # ddgs rotates engines, and one of them sometimes returns only relative "/go/..." links
        try:
            res = DDGS().text(q, region="in-en", max_results=max_results * 2)
        except Exception as e:
            log.warning("ddgs failed: %s", type(e).__name__)
            continue
        found: dict[str, str] = {}
        for r in res:
            u = r.get("href") or ""
            if u.startswith(("http://", "https://")) and any(config.host(u) == d or config.host(u).endswith("." + d) for d in domains):
                found.setdefault(u.rstrip("/").rsplit("/", 1)[-1], u)  # one report is often mirrored on several paths
        if found:
            return sorted(found.values(), key=lambda u: not u.lower().endswith(".pdf"))[:max_results]
    return []


def investigate(db: sqlite3.Connection, query: str, *, state: str | None = None, online: bool = False,
                use_llm: bool = True, filters: dict | None = None,
                progress: Callable[[str], None] = lambda _: None) -> dict:
    sections = []
    for sub in split(query, state):
        r = plan(db, sub, online=online, filters=filters, progress=progress)
        evidence = synth.pack(store.whole_pages(db, r["kept"]), limit=5000)
        used = {h["doc_id"] for h in r["kept"]}  # an article covering two matters is used for its relevant part, not also set aside
        progress("Writing cited findings" if use_llm else "Picking key passages")
        s = synth.synthesize(sub.question or sub.text, evidence, use_llm=use_llm)
        sections.append({
            "sub_query": sub.to_json(), "stages": r["stages"], "coverage": r["coverage"],
            "claims": s["claims"], "gaps": s["gaps"], "mode": s["mode"], "evidence": evidence,
            "excluded_false_positives": [{**_record(h), "reason": h["exclusion_reason"]}
                                         for h in _dedupe_docs(r["excluded"]) if h["doc_id"] not in used],
            "records_used": [_record(h) for h in _dedupe_docs(r["kept"])],
            "hitl_cards": r["cards"], "fetched": r["fetched"],
            "rti": synth.rti_questions(sub.anchors.to_json()) if is_case(sub) else [],
        })
    return {"query": query, "sections": sections}


def _record(h: dict) -> dict:
    return {"cite": h["cite"], "doc_id": h["doc_id"], "title": h["title"], "tag": synth.tag(h), "checks": h["checks"]}


def _dedupe_docs(excluded: list[dict]) -> list[dict]:
    seen, out = set(), []
    for h in excluded:
        if h["doc_id"] not in seen:
            seen.add(h["doc_id"])
            out.append(h)
    return out
