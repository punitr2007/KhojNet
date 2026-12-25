"""Grounded synthesis: cited claims, epistemic tags, gap -> RTI questions, structured tender extraction."""

from __future__ import annotations

import json
import logging
import os
import re

from pydantic import BaseModel, field_validator

from . import config

log = logging.getLogger("khojnet.synth")
TAG_RANK = {"allegation": 0, "press_report": 1, "foreign_reference": 2, "official_record": 3}
_ALLEGATION = re.compile(r"\balleg\w*|\bclaim(?:ed|s)?\b(?!\s+(?:[\w-]+\s+){0,3}(?:lives|life)\b)|according to the union|\bunion (?:president|leader)|"
                         r"\bAAP leader|\bBJP leader|\bCongress leader|\bpolitical", re.I)


def tag(hit: dict) -> str:
    if hit["tier"] == "IN_OFFICIAL":
        return "official_record"
    if hit["tier"] == "GLOBAL_FALLBACK":
        return "foreign_reference"
    return "allegation" if _ALLEGATION.search(hit.get("match", hit["text"])) else "press_report"


def pack(hits: list[dict], limit: int = 1200) -> list[dict]:
    return [{"id": h["id"], "cite": h["cite"], "tag": tag(h), "text": h["text"][:limit], "doc_id": h["doc_id"],
             "title": h["title"], "page": h["page"], "url": h["url"], "match": h.get("match", h["text"])} for h in hits]


# --- grounding -------------------------------------------------------------

_WORDS = {w: str(n) for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}
_WORDS |= {w: str(n) for n, w in enumerate("first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth".split(), 1)}
_WORDS |= {"fifteen": "15", "twenty": "20", "twenty four": "24", "twenty-four": "24", "thirty": "30", "sixty": "60", "ninety": "90"}
_WORD = re.compile(r"\b(" + "|".join(sorted(_WORDS, key=len, reverse=True)) + r")\b", re.I)
_UNIT = re.compile(r"\b(\d+(?:\.\d+)?)[\s-]+(minute|hour|day|week|month|year|crore|lakh)", re.I)


def _figures(text: str) -> tuple[set[str], set[tuple[str, str]]]:
    t = re.sub(r"(?<=[A-Za-z])(?=\d)", " ", " ".join(text.split()))  # OCR joins words: "minimum of01 month"
    t = _WORD.sub(lambda m: _WORDS[m.group().lower()], t)
    t = re.sub(r"(?<=\d),(?=\d)", "", re.sub(r"\(\s*\d+\s*\)", "", t))  # "1 (one) hour" -> "1 hour"; "10,000" -> "10000"
    t = re.sub(r"\b0+(?=\d)", "", t)
    return set(re.findall(r"\d+(?:\.\d+)?", t)), {(n, u.lower()) for n, u in _UNIT.findall(t)}


def unverified_figures(claim: str, sources: str) -> list[str]:
    """Numbers and time limits in a claim that its cited pages do not contain. Citations prove the page, not the
    figure: a model once turned "1 (one) hour" into "one minute" with a correct citation."""
    (nums, units), (have, have_units) = _figures(claim), _figures(sources)
    bad = {f"{n} {u}" for n, u in units - have_units}
    return sorted(bad | {n for n in nums - have if len(n) > 1 and not any(b.startswith(n + " ") for b in bad)})


def ground(claims: list[dict], evidence: list[dict]) -> list[dict]:
    """Keep only claims whose every citation is in the pack; tag = weakest tag among cited evidence."""
    by_id = {e["id"]: e for e in evidence}
    out = []
    for c in claims:
        ids = list(dict.fromkeys(i for i in c.get("citation_ids") or [] if isinstance(i, str)))
        if not ids or any(i not in by_id for i in ids) or not str(c.get("text", "")).strip():
            continue
        weakest = min((by_id[i]["tag"] for i in ids), key=TAG_RANK.__getitem__)
        out.append({"text": c["text"].strip(), "citation_ids": ids, "cites": [by_id[i]["cite"] for i in ids],
                    "tag": weakest,
                    "unverified": unverified_figures(c["text"], " ".join(by_id[i]["text"] + " " + by_id[i]["cite"] for i in ids))})
    return out


def extractive(evidence: list[dict], per_tag: int = 4) -> list[dict]:
    claims = []
    for t in TAG_RANK:
        for e in [e for e in evidence if e["tag"] == t][:per_tag]:
            sents = re.split(r"(?<=[.!?])\s+", " ".join(e.get("match", e["text"]).split()))
            # chunks may open mid-sentence (window overlap): prefer the first sentence that starts cleanly
            first = next((x for x in sents if re.match(r"[A-Z0-9(\u0900-\u097F]", x) and len(x) > 30), sents[0])[:300]
            claims.append({"text": first, "citation_ids": [e["id"]], "cites": [e["cite"]], "tag": t})
    return sorted(claims, key=lambda c: -TAG_RANK[c["tag"]])


# --- LLM -------------------------------------------------------------------

SYSTEM = """You are KhojNet's grounded synthesizer for Indian public-record investigations.
Use ONLY the evidence items given. Every claim must cite one or more evidence ids (e.g. "C12").
Never state guilt; an accused person is accused. Press items are reports, not facts; union/political claims are allegations.
Do not name victims, witnesses, complainants or junior staff, and never give a home address: describe them by role.
"source" names the document each item comes from. Say who a rule binds (e.g. the operator's drivers, not DTC's own).
If an item amends or replaces an earlier rule, give the amended rule as current and call the older one superseded.
If two official sources conflict and neither replaces the other, state both with citations.
Return JSON: {"claims":[{"text":..., "citation_ids":["C1"]}], "gaps":["what is still unknown, one line each"]}"""


def llm_client(prefix: str = "LLM"):
    from openai import OpenAI
    return OpenAI(base_url=os.environ[f"{prefix}_BASE_URL"], api_key=os.environ[f"{prefix}_API_KEY"], timeout=60)


def _chat(messages: list[dict], temperature: float, client=None) -> str:
    """One JSON completion. If the main provider fails and LLM_FALLBACK_* is set, ask that provider once."""
    call = lambda c, model: c.chat.completions.create(
        model=model, messages=messages, response_format={"type": "json_object"}, temperature=temperature)
    try:
        r = call(client or llm_client(), os.environ.get("LLM_MODEL", "gemini-3.5-flash-lite"))
    except Exception as e:
        if client or not os.environ.get("LLM_FALLBACK_API_KEY"):
            raise
        log.warning("LLM %s failed (%s); using fallback", os.environ.get("LLM_MODEL"), type(e).__name__)
        r = call(llm_client("LLM_FALLBACK"), os.environ["LLM_FALLBACK_MODEL"])
    return r.choices[0].message.content or "{}"


def _json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    return json.loads(text)


def llm_claims(question: str, evidence: list[dict], client=None) -> dict:
    msg = {"question": question, "evidence": [{"id": e["id"], "source": e["cite"].strip("[]"), "tag": e["tag"],
                                               "text": e["text"]} for e in evidence]}
    return _json(_chat([{"role": "system", "content": SYSTEM},
                        {"role": "user", "content": json.dumps(msg, ensure_ascii=False)}], 0.1, client))


def synthesize(question: str, evidence: list[dict], *, use_llm: bool = True, client=None) -> dict:
    if not evidence:
        return {"claims": [], "gaps": [], "mode": "empty"}
    if use_llm:
        try:
            raw = llm_claims(question, evidence, client)
            claims = ground(raw.get("claims", []), evidence)
            if claims:
                return {"claims": claims, "mode": "llm",
                        "gaps": [str(g.get("text", g) if isinstance(g, dict) else g) for g in raw.get("gaps", [])]}
        except Exception as e:  # network/quota/JSON: fall back, never fabricate
            return {"claims": extractive(evidence), "gaps": [], "mode": f"extractive (llm failed: {type(e).__name__})"}
    return {"claims": extractive(evidence), "gaps": [], "mode": "extractive"}


# --- RTI -------------------------------------------------------------------

_PERSONAL = re.compile(r"\baddress|residen|phone|mobile|aadhaar|\bpan\b|date of birth|\bdob\b|licen[cs]e (?:no|number)|"
                       r"\bdl (?:no|number)|father'?s name|caste|religion|bank account|medical (?:record|history)|"
                       r"salary slip|photograph", re.I)
_PROBE = re.compile(r"case diary|statement of (?:the )?(?:witness|accused)|investigation (?:file|report|papers)|"
                    r"post.?mortem|call detail|cdr\b|disclosure statement", re.I)


def rti_check(question: str) -> tuple[bool, str | None, str | None]:
    """(ok, exemption, process-question rewrite). Personal info -> 8(1)(j); live probe records -> 8(1)(h)."""
    if _PERSONAL.search(question):
        return False, "8(1)(j)", ("Was this detail verified by the authority before deployment? On what date and by "
                                  "which office? (Personal details may be severed under Section 10.)")
    if _PROBE.search(question):
        return False, "8(1)(h)", ("What is the current stage of the case (registered / under investigation / "
                                  "charge-sheeted), and on what date was a charge sheet filed, if any?")
    return True, None, None


def rti_questions(incident: dict | None, extra: list[str] = ()) -> list[dict]:
    """Process questions under Section 6(1); each passes rti_check()."""
    where = "the accident"
    if incident:
        a = incident
        ps = ", ".join(a.get("police_stations", [])) or "the concerned"
        yr = ", ".join(map(str, a.get("years", []))) or ""
        dist = ", ".join(a.get("districts", []))
        where = f"the accident registered at {ps} police station{f' ({dist})' if dist else ''}{f' in {yr}' if yr else ''}"
    if incident and not set(incident.get("employers", [])) & {"DTC", "DIMTS", "CESL", "STA"}:
        qs = [  # not a bus matter: ask about the case and the authority's own duties
            ("Police PIO", f"What is the current stage of the case arising from {where.replace('the accident', 'the matter')}, "
                           "and on what date did it reach that stage?"),
            ("Police PIO", "Which office is responsible for the case, and what is the prescribed time limit for each remaining step?"),
            ("Concerned department PIO", "What action has the department taken on this matter, on which dates, and under which rule or order?"),
        ]
    else:
        qs = _bus_questions(where)
    out = []
    for to, q in [*qs, *[("DTC PIO", e) for e in extra]]:
        ok, ex, rewrite = rti_check(q)
        out.append({"to": to, "question": q if ok else rewrite, "rewritten_from": None if ok else q, "exemption_avoided": ex})
    return out


def _bus_questions(where: str) -> list[tuple[str, str]]:
    return [
        ("DTC PIO", f"Which company operated the bus involved in {where}, and from which depot?"),
        ("DTC PIO", f"Was the driver of that bus engaged by DTC or by the operator, and on what date?"),
        ("DTC PIO", "Was the driver's licence verified with the issuing RTO before deployment? On what date, and by which office?"),
        ("DTC PIO", "Did the driver hold a valid PSV badge on the date of the incident?"),
        ("DTC PIO", "What training was given before deployment on electric buses, for how many days, and by whom?"),
        ("Transport Dept / STA PIO", "Was the STA informed of the driver's appointment under permit condition 12? Please give a copy with personal details removed."),
        ("DTC PIO", "Please give the concession-agreement clauses on driver qualification, verification, training and penalties."),
        ("DTC PIO", "How many operator-deployed drivers were found with invalid or fake licences in each of the last three years?"),
    ]


# --- structured extraction -------------------------------------------------

class TenderRecord(BaseModel):
    tender_id: str | None = None
    authority: str | None = None
    title: str | None = None
    operator: str | None = None
    bus_count: int | None = None
    driver_clauses: list[str] = []
    dates: dict[str, str | None] = {}
    source: str | None = None

    @field_validator("bus_count", mode="before")
    @classmethod
    def _count(cls, v):  # LLMs return "3,825" or "3825 buses"
        if isinstance(v, str):
            digits = re.sub(r"[^\d]", "", v.split()[0] if v.split() else "")
            return int(digits) if digits else None
        return v


MAX_EXTRACT_CHARS = 400_000  # ~100k tokens; flash-lite context is 1M
TENDER_PROMPT = ("Extract the tender/concession record. driver_clauses = verbatim or close paraphrase of any clause on "
                 "driver qualification, licence, PSV badge, training, duty hours, verification or penalties. "
                 "dates = named dates (issue, amendment, bid due). Use null when absent; do not guess.")


def extract_tender(text: str, source: str, *, extractor: str = "llm", client=None) -> TenderRecord:
    if extractor == "sgai":
        return _sgai_extract(text, source)
    data = _json(_chat([{"role": "system", "content": TENDER_PROMPT + " Return one JSON object with exactly these keys: "
                         + ", ".join(TenderRecord.model_fields) + "."},
                        {"role": "user", "content": text[:MAX_EXTRACT_CHARS]}], 0, client))
    if set(data) == {"properties"}:  # some models echo the JSON-schema wrapper
        data = data["properties"]
    data = {k: v for k, v in data.items() if v is not None}  # prompt allows null; let model defaults apply
    return TenderRecord.model_validate({**data, "source": source})


def _sgai_extract(text: str, source: str) -> TenderRecord:
    """ScrapeGraphAI cloud, budget-guarded: refuses once KhojNet's spend reaches SGAI_CREDIT_CAP; cached by text hash."""
    import hashlib

    from scrapegraph_py import ScrapeGraphAI

    budget_p = config.data_dir() / "sgai_budget.json"
    budget = json.loads(budget_p.read_text()) if budget_p.exists() else {"spent": 0, "cache": {}}
    key = hashlib.sha256(text.encode()).hexdigest()
    if key in budget["cache"]:
        return TenderRecord.model_validate(budget["cache"][key])
    cap = int(os.environ.get("SGAI_CREDIT_CAP", "50"))
    if budget["spent"] >= cap:
        raise RuntimeError(f"SGAI credit cap reached ({budget['spent']}/{cap}); raise SGAI_CREDIT_CAP to continue")
    c = ScrapeGraphAI()
    before = c.credits().data.remaining
    res = c.extract(TENDER_PROMPT, markdown=text[:MAX_EXTRACT_CHARS], schema=TenderRecord.model_json_schema())
    if res.status != "success":
        raise RuntimeError(f"SGAI extract failed: {res.error}")
    after = c.credits().data.remaining
    data = res.data.json_data if hasattr(res.data, "json_data") else res.data.model_dump().get("json", {})
    rec = TenderRecord.model_validate({**(data or {}), "source": source})
    budget["spent"] += max(before - after, 1)
    budget["cache"][key] = rec.model_dump()
    budget_p.write_text(json.dumps(budget, indent=1))
    return rec
