"""Split a brief into sub-queries, then run Stage A (local) -> B (Tier 1) -> C (Tier 2) -> D (Tier 3 fallback)."""

from __future__ import annotations

import logging
import re
import sqlite3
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

    def to_json(self) -> dict:
        return {"kind": self.kind, "text": self.text, "anchors": self.anchors.to_json()}


def _default_statutes(years) -> set[str]:
    """Road-accident sections for the code in force that year (aliases added later)."""
    out = set()
    for y in years or [BNS_FROM]:
        out |= {"IPC 279", "IPC 337", "IPC 338", "IPC 304A"} if y < BNS_FROM else {"BNS 281", "BNS 125", "BNS 106"}
    return out


def split(query: str, state: str | None = None) -> list[SubQuery]:
    full = extract(f"{query} {state or ''}", is_query=True)
    segments = [s.strip(" ,.&") for s in _SPLIT.split(query) if s.strip(" ,.&")]
    subs: list[SubQuery] = []
    rules_text = []
    for seg in segments:
        a = extract(f"{seg} {state or ''}", is_query=True)
        incident = bool(a.police_stations or a.statutes or (_INCIDENT.search(seg) and (a.years or full.persons)))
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
        text = " ".join(rules_text) or query
        if _HIRING.search(text):
            text += " driver licence experience years PSV badge eligibility verification training"
        if _TENDER.search(text):
            text += " concession agreement tender operator electric bus"
        subs.append(SubQuery("rules", text, Anchors(states=full.states, employers=full.employers)))
    return subs


def coverage(kept: list[dict]) -> int:
    floor = config.tiers()["router"]["score_floor"]
    return sum(1 for h in kept if h["tier"] == "IN_OFFICIAL" and h["score"] > floor)


def plan(db: sqlite3.Connection, sub: SubQuery, *, online: bool = False, filters: dict | None = None, k: int = 12) -> dict:
    def stage_a():
        hits = store.search(db, sub.text, anchors=sub.anchors, filters=filters, k=k)
        named = store.docs_naming(db, sub.anchors.persons)
        kept_, excluded_ = gate.gate(sub.anchors, hits, named)
        if sub.kind == "incident":  # incident evidence must name the person or PS; the rest is off-topic, not a homonym
            kept_ = [h for h in kept_ if any(gate.mentions(h, sub.anchors, named))]
        return kept_, excluded_

    kept, excluded = stage_a()
    stages = ["A:local"]
    fetched: list[dict] = []
    need = config.tiers()["router"]["min_official_hits"]
    if online and coverage(kept) < need:
        from . import acquire
        for name, domains in (("B:tier1", config.tiers()["tier1"]["extra"][:10]),
                              ("C:tier2", config.tiers()["tier2"]["domains"][:10]),
                              ("D:tier3", config.tiers()["tier3"]["domains"])):
            stages.append(name)
            for url in discover(sub.text, domains):
                fetched.append(acquire.fetch(db, url, anchors=sub.anchors))
            kept, excluded = stage_a()
            if coverage(kept) >= need:
                break
    cards = []
    if sub.kind == "incident" and not any(h["doc_type"] in ("court", "fir") for h in kept):
        for portal in ("https://delhipolice.gov.in/", "https://services.ecourts.gov.in/"):
            cards.append(str(hitl.card(portal, sub.anchors, "no matching official record in the archive")))
    return {"sub": sub, "kept": kept, "excluded": excluded, "stages": stages, "fetched": fetched, "cards": cards,
            "coverage": coverage(kept)}


def discover(text: str, domains: list[str], max_results: int = 5) -> list[str]:
    from ddgs import DDGS

    q = re.sub(r"\s+", " ", text)[:200] + " (" + " OR ".join(f"site:{d}" for d in domains) + ")"
    try:
        res = DDGS().text(q, region="in-en", max_results=max_results)
    except Exception as e:
        log.warning("ddgs failed: %s", type(e).__name__)
        return []
    urls = [r["href"] for r in res if r.get("href")]
    return sorted(urls, key=lambda u: not u.lower().endswith(".pdf"))


def investigate(db: sqlite3.Connection, query: str, *, state: str | None = None, online: bool = False,
                use_llm: bool = True, filters: dict | None = None) -> dict:
    sections = []
    for sub in split(query, state):
        r = plan(db, sub, online=online, filters=filters)
        evidence = synth.pack(r["kept"])
        s = synth.synthesize(sub.text, evidence, use_llm=use_llm)
        sections.append({
            "sub_query": sub.to_json(), "stages": r["stages"], "coverage": r["coverage"],
            "claims": s["claims"], "gaps": s["gaps"], "mode": s["mode"], "evidence": evidence,
            "excluded_false_positives": [{"cite": h["cite"], "reason": h["exclusion_reason"]}
                                         for h in _dedupe_docs(r["excluded"])],
            "hitl_cards": r["cards"], "fetched": r["fetched"],
            "rti": synth.rti_questions(sub.anchors.to_json()) if sub.kind == "incident" else [],
        })
    return {"query": query, "sections": sections}


def _dedupe_docs(excluded: list[dict]) -> list[dict]:
    seen, out = set(), []
    for h in excluded:
        if h["doc_id"] not in seen:
            seen.add(h["doc_id"])
            out.append(h)
    return out
