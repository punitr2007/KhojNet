"""One deterministic anchor extractor for queries AND documents (so both normalise the same way)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, fields

STATES = {
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat", "Haryana",
    "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur",
    "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana",
    "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal", "Delhi", "Jammu and Kashmir", "Ladakh",
    "Chandigarh", "Puducherry",
}
# City/district names that pin a state when the state itself is not written.
DISTRICT_STATE = {
    "Patna": "Bihar", "Gaya": "Bihar", "Muzaffarpur": "Bihar", "Lucknow": "Uttar Pradesh", "Kanpur": "Uttar Pradesh",
    "Agra": "Uttar Pradesh", "Varanasi": "Uttar Pradesh", "Prayagraj": "Uttar Pradesh", "Meerut": "Uttar Pradesh",
    "Ghaziabad": "Uttar Pradesh", "Noida": "Uttar Pradesh", "Gurugram": "Haryana", "Faridabad": "Haryana",
    "Jaipur": "Rajasthan", "Bhopal": "Madhya Pradesh", "Indore": "Madhya Pradesh", "Ranchi": "Jharkhand",
    "Dehradun": "Uttarakhand", "Kolkata": "West Bengal", "Mumbai": "Maharashtra",
}
DELHI_DISTRICTS = ["North East", "North West", "South East", "South West", "New Delhi", "Central", "East",
                   "North", "South", "West", "Shahdara", "Outer", "Dwarka", "Rohini", "Outer North"]
# Seed police stations -> {state: district}. One entry = unique name; several = never trust the name alone.
POLICE_STATIONS: dict[str, dict[str, str]] = {
    "Sangam Vihar": {"Delhi": "South"}, "Ambedkar Nagar": {"Delhi": "South"}, "Tigri": {"Delhi": "South"},
    "Hauz Khas": {"Delhi": "South"}, "Saket": {"Delhi": "South"}, "Govindpuri": {"Delhi": "South East"},
    "Sarai Kale Khan": {"Delhi": "South East"},
    "Kotwali": {"Delhi": "North", "Bihar": "Patna", "Uttar Pradesh": "Lucknow"},
    "Civil Lines": {"Delhi": "North", "Uttar Pradesh": "Prayagraj"}, "Sadar Bazar": {"Delhi": "North"},
}
EMPLOYERS = {
    "DTC": "DTC", "Delhi Transport Corporation": "DTC", "CESL": "CESL", "Convergence Energy": "CESL",
    "DIMTS": "DIMTS", "Intact Transport": "Intact Transport", "PMI": "PMI", "JBM": "JBM Ecolife",
    "State Transport Authority": "STA", "DSSSB": "DSSSB",
}
# Bidirectional IPC <-> BNS (BNS in force from 1 July 2024).
ALIAS_PAIRS = [("IPC 279", "BNS 281"), ("IPC 337", "BNS 125(a)"), ("IPC 338", "BNS 125(b)"),
               ("IPC 304A", "BNS 106"), ("IPC 304", "BNS 105")]
ALIASES: dict[str, set[str]] = {}
for _a, _b in ALIAS_PAIRS:
    ALIASES.setdefault(_a, set()).add(_b)
    ALIASES.setdefault(_b, set()).add(_a)
ALIASES.setdefault("BNS 125", set()).update({"IPC 337", "IPC 338"})

_CODE = r"(IPC|BNS|Indian Penal Code|Bharatiya Nyaya Sanhita)"
_SEC = r"\d{2,3}[A-Z]?(?:\s?\([a-z0-9]\))?"
_LIST = rf"{_SEC}(?:\s*(?:/|,|and|&)\s*{_SEC})*"
_STAT_FWD = re.compile(rf"\b{_CODE}\s*(?:sections?|secs?\.?|s\.|u/s)?\s*({_LIST})", re.I)
# Reverse form tolerates press-style glosses: "Sections 105 (culpable homicide...), 281 (...) and 324 (...) of the BNS".
_GLOSS = r"(?:\s*\([^()]{3,80}\))?"
_STAT_REV = re.compile(
    rf"\b(?:sections?|secs?\.?|u/s)\s*({_SEC}{_GLOSS}(?:\s*(?:/|,|and|&)\s*{_SEC}{_GLOSS})*)\s*(?:of\s+(?:the\s+)?)?{_CODE}",
    re.I)
_YEAR = re.compile(r"\b(19[89]\d|20[0-3]\d)\b")
_PS_CTX = re.compile(r"\b([A-Z][a-z]+(?:\s[A-Z][a-z]+)?)\s+(?:police station|PS|thana)\b"
                     r"|\b(?:police station|PS|thana)\s+([A-Z][a-z]+(?:\s[A-Z][a-z]+)?)")
_NAME = re.compile(r"\b([A-Z][a-z]{2,})\s([A-Z][a-z]{2,})\b")
_NOT_NAMES = {w.lower() for w in (
    "Find Delhi High Court Transport Corporation Police Station State Supreme Judicial Magistrate "
    "Chief Minister Joint Commissioner Bharatiya Nyaya Sanhita Indian Penal Code Concession Agreement "
    "Sangam Vihar Ambedkar Nagar Civil Lines Sadar Bazar Hauz Khas North South East West Central New "
    "Volume Electric Bus The This That For And With From Kotwali Tribune Herald Express Times News"
).split()}


def norm_code(code: str) -> str:
    return "IPC" if code.lower().startswith(("ipc", "indian")) else "BNS"


def norm_section(s: str) -> str:
    return re.sub(r"\s+", "", s).upper().replace("(A)", "(a)").replace("(B)", "(b)")


@dataclass(frozen=True)
class Anchors:
    states: frozenset[str] = field(default_factory=frozenset)
    districts: frozenset[str] = field(default_factory=frozenset)
    police_stations: frozenset[str] = field(default_factory=frozenset)
    years: frozenset[int] = field(default_factory=frozenset)
    statutes: frozenset[str] = field(default_factory=frozenset)
    persons: frozenset[str] = field(default_factory=frozenset)
    employers: frozenset[str] = field(default_factory=frozenset)

    def __or__(self, other: "Anchors") -> "Anchors":
        return Anchors(**{f.name: getattr(self, f.name) | getattr(other, f.name) for f in fields(self)})

    def to_json(self) -> dict:
        return {f.name: sorted(getattr(self, f.name)) for f in fields(self)}

    @classmethod
    def from_json(cls, d: dict) -> "Anchors":
        return cls(**{k: frozenset(v) for k, v in d.items()})


def _statutes(text: str) -> set[str]:
    out = set()
    for m in _STAT_FWD.finditer(text):
        code = norm_code(m.group(1))
        out |= {f"{code} {norm_section(s)}" for s in re.findall(_SEC, m.group(2))}
    for m in _STAT_REV.finditer(text):
        code = norm_code(m.group(2))
        out |= {f"{code} {norm_section(s)}" for s in re.findall(_SEC, re.sub(r"\([^()]{3,80}\)", "", m.group(1)))}
    return out


def expand_statutes(statutes) -> frozenset[str]:
    out = set(statutes)
    for s in statutes:
        out |= ALIASES.get(s, set())
        out |= ALIASES.get(s.split("(")[0], set())  # BNS 125(a) also aliases via BNS 125
    return frozenset(out)


def query_persons(text: str) -> set[str]:
    """Capitalised two-word names in a query that are not gazetteer terms."""
    return {f"{a} {b}" for a, b in _NAME.findall(text)
            if a.lower() not in _NOT_NAMES and b.lower() not in _NOT_NAMES and f"{a} {b}" not in POLICE_STATIONS
            and f"{a} {b}" not in STATES and a not in EMPLOYERS and b not in EMPLOYERS}


def extract(text: str, persons: frozenset[str] | set[str] = frozenset(), *, is_query: bool = False) -> Anchors:
    states = {s for s in STATES if re.search(rf"\b{re.escape(s)}\b", text)}
    districts: set[str] = set()
    for d, st in DISTRICT_STATE.items():
        if re.search(rf"\b{d}\b", text):
            districts.add(d)
            states.add(st)
    for d in DELHI_DISTRICTS:
        if re.search(rf"\b{d}\s+(?:Delhi|district)\b", text, re.I) or (is_query and re.search(rf"\b{d}\b(?!\s+(?:East|West))", text)):
            districts.add(d.title() if d.isupper() else d)
    pss = {p for p in POLICE_STATIONS if re.search(rf"\b{re.escape(p)}\b", text, re.I)}
    for m in _PS_CTX.finditer(text):
        name = (m.group(1) or m.group(2) or "").strip()
        if name and name.lower() not in {"the", "local", "delhi", "police", "said", "nearest", "concerned", "case", "case no", "under", "in", "on"}:
            pss.add(name)
    for p in pss:
        where = POLICE_STATIONS.get(p, {})
        if len(where) == 1 and not states - set(where):
            states |= set(where)
        hits = [where[st] for st in states if st in where]
        if len(hits) == 1 and not districts:
            districts.add(hits[0])
    if is_query and districts & set(DELHI_DISTRICTS) and not states:
        states.add("Delhi")
    employers = {v for k, v in EMPLOYERS.items() if re.search(rf"\b{re.escape(k)}\b", text)}
    # Full name, or given name alone (press often writes "identified as <given name>"); the gate demands corroboration anyway.
    found_persons = {p for p in persons
                     if re.search(rf"\b{re.escape(p)}\b", text, re.I) or re.search(rf"\b{re.escape(p.split()[0])}\b", text)}
    if is_query:
        found_persons |= query_persons(text)
    return Anchors(
        states=frozenset(states), districts=frozenset(districts), police_stations=frozenset(pss),
        years=frozenset(int(y) for y in _YEAR.findall(text)), statutes=frozenset(_statutes(text)),
        persons=frozenset(found_persons), employers=frozenset(employers),
    )
