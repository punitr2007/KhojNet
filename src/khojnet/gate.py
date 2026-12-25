"""Entity Disambiguation Gate: never merge an Indian record on name or police-station name alone."""

from __future__ import annotations

from .anchors import POLICE_STATIONS, Anchors, expand_statutes, extract


def mentions(hit: dict, q: Anchors, doc_persons: dict[int, set[str]]) -> tuple[set[str], set[str]]:
    persons = set(extract(hit["text"], q.persons).persons) if q.persons else set()
    persons |= doc_persons.get(hit.get("doc_id"), set())  # e.g. a judgment titled "DTC vs <name>": gate every chunk
    return persons, set(hit["anchors"].police_stations & q.police_stations)


def _districts(hit: dict) -> set[str]:
    """Districts the hit states, minus those implied only by another, unambiguous PS in the same text (e.g. an article
    covering both a Sangam Vihar crash and a Kotwali case): they say nothing about where an ambiguous PS is."""
    a, d = hit["anchors"], hit["doc_anchors"]
    ps = a.police_stations or d.police_stations
    implied = {dist for p in ps if len(POLICE_STATIONS.get(p, {})) == 1 for dist in POLICE_STATIONS[p].values()}
    return set(a.districts or d.districts) - implied


def check(q: Anchors, hit: dict, doc_persons: dict[int, set[str]] | None = None) -> str | None:
    """None = keep. Otherwise the exclusion reason. Applies only to hits whose chunk or document names a query
    person, or whose chunk names a query PS."""
    persons, ps = mentions(hit, q, doc_persons or {})
    if not persons and not ps:
        return None  # rules/tender text: not about the entity, nothing to disambiguate
    a, d = hit["anchors"], hit["doc_anchors"]
    states = a.states or d.states
    years = a.years | d.years
    reasons = []
    if q.states and states and states.isdisjoint(q.states):
        reasons.append(f"state mismatch: {', '.join(sorted(states))} vs {', '.join(sorted(q.states))}")
    if q.police_stations:
        hit_ps = a.police_stations or d.police_stations
        if hit_ps and hit_ps.isdisjoint(q.police_stations):
            reasons.append(f"PS mismatch: {', '.join(sorted(hit_ps))} vs {', '.join(sorted(q.police_stations))}")
        else:
            hit_d = _districts(hit)
            ambiguous = {p for p in ps if len(POLICE_STATIONS.get(p, {})) != 1}
            if ambiguous and q.districts and hit_d and hit_d.isdisjoint(q.districts):
                ps = ambiguous
                reasons.append(f"PS name collision: {', '.join(sorted(ps))} in {', '.join(sorted(hit_d))}")
    if q.years and years and years.isdisjoint(q.years):
        reasons.append(f"incident year {', '.join(map(str, sorted(years)))} ∉ {{{', '.join(map(str, sorted(q.years)))}}}")
    if reasons:
        return "; ".join(reasons)
    if persons:
        corroborating = [
            bool(q.states & states and (not q.districts or q.districts & (a.districts | d.districts))),
            bool(q.police_stations & (a.police_stations | d.police_stations)),
            bool(q.years & years),
            bool(q.employers & (a.employers | d.employers)),
            bool(expand_statutes(q.statutes) & (a.statutes | d.statutes)),
        ]
        if sum(corroborating) < 2:
            return f"name-only match on {', '.join(sorted(persons))} ({sum(corroborating)} corroborating anchor(s), need 2)"
    return None


def compare(q: Anchors, hit: dict, doc_persons: dict[int, set[str]] | None = None) -> list[dict]:
    """What the query asked for beside what the record says, one row per anchor the query fixes."""
    persons, _ = mentions(hit, q, doc_persons or {})
    a, d = hit["anchors"], hit["doc_anchors"]
    ps = a.police_stations or d.police_stations
    found = {"name": persons, "state": a.states or d.states,
             "district": _districts(hit) if ps & q.police_stations else a.districts or d.districts, "police station": ps, "year": a.years | d.years,
             "section": a.statutes | d.statutes, "employer": a.employers | d.employers}
    asked = {"name": q.persons, "state": q.states, "district": q.districts, "police station": q.police_stations,
             "year": q.years, "section": expand_statutes(q.statutes), "employer": q.employers}
    return [{"anchor": k, "asked": sorted(map(str, asked[k])), "found": sorted(map(str, found[k])),
             "match": None if not found[k] else bool(asked[k] & found[k])} for k in asked if asked[k]]


def gate(q: Anchors, hits: list[dict], doc_persons: dict[int, set[str]] | None = None) -> tuple[list[dict], list[dict]]:
    """doc_persons: doc_id -> query persons named anywhere in that document (store.docs_naming)."""
    kept, excluded = [], []
    for h in hits:
        reason = check(q, h, doc_persons)
        if reason:
            excluded.append({**h, "tag": "excluded_false_positive", "exclusion_reason": reason})
        else:
            kept.append(h)
    return kept, excluded
