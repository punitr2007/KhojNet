# KhojNet

**Indian-first search + RAG for public-record investigations.**

*Khoj* (खोज) means "search". KhojNet answers questions about Indian public records — court and FIR status, tenders and
concession agreements, corporate ownership, hiring and licensing rules — and every sentence it gives you points back to
an archived source file. It never merges two people because they share a common name, it never bypasses a CAPTCHA, and
when the record you need sits behind one, it tells you exactly what to type into the portal and picks up the file the
moment you save it.

![KhojNet web app: five cited findings about a bus concession agreement, with the exact clause highlighted beside them](docs/screenshot.webp)

**[See the demo](https://punitr2007.github.io/KhojNet/)**: the real interface with recorded answers from official records.
To ask your own questions, run it on your computer:

```bash
uv run khojnet serve      # then open http://127.0.0.1:8790
```

---

## Contents

- [Why KhojNet exists](#why-khojnet-exists)
- [What it does](#what-it-does)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Using KhojNet](#using-khojnet)
- [Configuration](#configuration)
- [Project layout](#project-layout)
- [Testing](#testing)
- [Design decisions](#design-decisions)
- [Compliance and privacy](#compliance-and-privacy)
- [Limitations](#limitations)
- [Roadmap](#roadmap)
- [Credits](#credits)
- [License](#license)

---

## Why KhojNet exists

Researching an Indian public-interest story — a bus crash, a contract, a hiring scandal — runs into the same five walls
every time:

| Problem | What goes wrong with ordinary search / RAG | What KhojNet does |
| --- | --- | --- |
| **Common names** | "Rahul Sharma" or "Amit Kumar" returns dozens of unrelated court cases. A RAG system happily merges them into one person. | An **Entity Disambiguation Gate** demands corroborating anchors (state, district, police station, year, employer, statute) and moves mismatches into an explicit `excluded_false_positives` list — with the reason. |
| **Duplicate police-station names** | Almost every North Indian city has a "Kotwali" PS. A Patna case looks identical to a Delhi one. | Police stations are always resolved together with state and district. An ambiguous name never counts on its own. |
| **IPC → BNS transition** | A 2019 case is filed under IPC 279; a 2026 case under BNS 281. Keyword search finds one and misses the other. | Bidirectional statute aliases are expanded on every query (IPC 279 ⇄ BNS 281, IPC 337/338 ⇄ BNS 125(a)/(b), IPC 304A ⇄ BNS 106, IPC 304 ⇄ BNS 105). |
| **Scanned government PDFs** | Many DTC circulars and notices are image-only scans. Text extractors return nothing, or garbage like `Illl,,,`. | Every PDF page is quality-checked (length **and** real-word ratio); bad pages are OCR'd with Tesseract `eng+hin`, and the result is cached. |
| **CAPTCHA-gated portals** | eCourts, Delhi Police View FIR, GeM, Sarathi/Vahan block automation. Tools that "solve" CAPTCHAs are fragile and break the portals' terms. | KhojNet **stops** and writes a **Human-in-the-Loop lookup card** with exact form values, then auto-ingests whatever you save into a drop folder. |

On top of that, evidence must survive link rot and be checkable later. KhojNet archives every fetched file locally with
its SHA-256 hash and fetch time, and every claim it makes carries a `[file#page]` or `[URL]` citation plus an
**epistemic tag** so official records are never confused with press reports or allegations.

---

## What it does

- **Indian-first tiered search.** Looks in the local archive first, then Indian official and statutory portals (Tier 1),
  then Indian press and trade media (Tier 2), and only reaches foreign or global sources (Tier 3: Wayback Machine,
  OpenCorporates, World Bank/ADB/UITP) when Indian evidence is too thin or a link is dead.
- **Archival acquisition.** Fetches public pages and PDFs, classifies every response (`ok`, `not_found`, `blocked`,
  `captcha`, `js_shell`), renders JavaScript-only pages through Crawl4AI + Chromium (Jina Reader as a fallback), and
  recovers 404s from the Wayback Machine.
- **OCR for scanned PDFs.** Tesseract with English and Hindi, triggered per page, cached per file hash and page.
- **Hybrid retrieval.** SQLite FTS5 BM25 for exact identifiers (FIR numbers, tender IDs, section numbers) + multilingual
  dense embeddings for meaning + hard metadata filters (`jurisdiction_state`, `source_tier`, `doc_type`, `year`) +
  a cross-encoder that votes on the order. Matches are found on small passages, then the **whole page** is read.
- **Amended rules.** When a cited official record says it amends an earlier rule ("in partial modification", "shall be
  read as under"), that passage travels with it, so an old rule is reported as superseded and not as current.
- **Disambiguation gate.** Quarantines homonyms and same-name police stations, with a human-readable reason for each.
- **Grounded synthesis.** An LLM writes claims **only** from the retrieved evidence; any claim citing evidence that was
  not supplied is dropped, and any number or time limit that is not on its cited page is flagged. Without an LLM it produces a deterministic extractive brief.
- **Epistemic tags.** `official_record`, `press_report`, `allegation`, `foreign_reference`, `excluded_false_positive`.
  A claim is tagged with the *weakest* source it cites.
- **RTI drafts.** Ready-to-file process questions under Section 6(1) of the RTI Act, filtered so they do not ask for
  personal information (Section 8(1)(j)) or live investigation records (Section 8(1)(h)) — the two most common grounds
  for refusal.
- **Structured tender extraction.** Pulls tender ID, authority, operator, bus count, driver clauses and dates into JSON,
  using the LLM by default or ScrapeGraphAI on request (with a credit budget).
- **Web app.** Ask, read each finding beside its source, see why a record was set aside, do the lookups and copy an RTI
  application, all in the browser and all on your own machine.
- **CLI and MCP server.** Use it from the terminal, or give Claude Code (or any MCP client) five tools: `search`, `ask`,
  `fetch`, `hitl_cards`, `ingest_drop`.

---

## Quick start

### 1. Prerequisites

| Need | Why | Check |
| --- | --- | --- |
| [uv](https://docs.astral.sh/uv/) | installs Python 3.14 and dependencies | `uv --version` |
| Tesseract with `eng` and `hin` | OCR for scanned PDFs | `tesseract --list-langs` |
| Chromium | rendering JavaScript-only pages (optional) | `which chromium` |

On Arch / CachyOS: `sudo pacman -S tesseract tesseract-data-eng tesseract-data-hin chromium`.
On Debian / Ubuntu: `sudo apt install tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin chromium`.

### 2. Install

```bash
git clone https://github.com/punitr2007/KhojNet.git
cd KhojNet
uv sync
uv run khojnet doctor          # -> ok: tesseract eng+hin, chromium
```

### 3. Configure an LLM (optional but recommended)

```bash
cp .env.example .env && chmod 600 .env
# set GEMINI_API_KEY (or any OpenAI-compatible provider) — see Configuration
```

Without a key, KhojNet still works and returns an extractive brief (`--no-llm`).

### 4. Ingest a corpus and ask

```bash
# point it at any folders of PDFs / HTML / Markdown (sub-folders named official/, court/, news/ set the source tier)
uv run khojnet ingest ~/research/sources ~/research/pdfs
# {"new": 30, "skipped": 1, "documents": 30, "chunks": 1343, "ocr_pages": 79}   <- reference corpus

uv run khojnet serve                    # web app at http://127.0.0.1:8790
uv run khojnet ask "What licence experience must a DTC contract driver have?" --state Delhi   # or the terminal
```

The first ingest downloads about 300 MB of embedding and reranker models into `data/models/` and OCRs every scanned
page, so it takes a while (about 15 minutes for the reference corpus, almost all of it OCR). Every later run reuses the
OCR cache: re-indexing the same corpus takes about 30 seconds, and re-ingesting unchanged files is a no-op.

---

## How it works

```mermaid
flowchart TD
    Q[Question or case brief] --> S[Split into sub-queries<br/>incident · rules/procurement]
    S --> A[Stage A · local archive<br/>BM25 + dense + filters + rerank]
    A --> G{Disambiguation gate}
    G -->|kept| C{Enough Indian<br/>official evidence?}
    G -->|quarantined| X[excluded_false_positives<br/>with reasons]
    C -->|yes| Y[Grounded synthesis<br/>citations + epistemic tags]
    C -->|no, and --online| B[Stage B · Tier 1 India official<br/>Stage C · Tier 2 India press<br/>Stage D · Tier 3 global / Wayback]
    B --> F[Fetch · classify · archive · OCR · index]
    F --> A
    F -->|CAPTCHA / 403 / login| H[HITL lookup card]
    H -.->|human saves file| D[data/drop/] -.->|khojnet watch| F
    Y --> R[Gaps + RTI questions]
```

### 1. Query planning (`router.py`)

A brief such as *"2019 Kotwali accident records for the driver, plus e-bus contractor hiring and tender status"* holds
two different questions. Gating them together would be wrong: the year 2019 would knock out every 2026 tender
document. KhojNet first **splits** the brief:

- **Incident sub-queries** — one per police station, carrying the person, state, district, year and statutes. If no
  sections are given for an accident, it adds the road-accident sections of the code in force that year (IPC before
  1 July 2024, BNS after), then expands their aliases.
- **Rules / procurement sub-query** — employer and topic terms, with no person or incident year, so the gate lets
  rulebooks and tenders through. Hiring and tender topics get domain vocabulary added for recall.

### 2. Anchors (`anchors.py`)

One deterministic extractor runs on **both** queries and documents, so both sides normalise names the same way. It
recognises Indian states, Delhi districts, a seed list of police stations (with every state each name exists in),
employers (DTC, CESL, DIMTS, Intact Transport, PMI, JBM Ecolife, STA, DSSSB), years, and statutes in both
"IPC 279" and press style ("Sections 105 (culpable homicide…), 281 (…) and 324 (…) of the BNS").

### 3. Acquisition (`acquire.py`)

```text
URL ─► registry says gated? ──yes──► HITL card (no request is sent)
        │ no
        ▼
     httpx GET ─► classify
        ├─ ok          ─► archive (SHA-256) ─► index
        ├─ js_shell    ─► Crawl4AI + headless Chromium ─► Jina Reader ─► else HITL card
        ├─ not_found   ─► Wayback availability API ─► CDX API fallback ─► fetch snapshot as Tier 3
        └─ captcha / blocked ─► NOT_RETRIEVED row + HITL card
```

The Tier 1 registry comes from the 179 verified portals in
[`india-osint`](https://github.com/Ghongha007/india-osint) plus a hand-kept list in `tiers.toml`; any portal marked
captcha, login or unreachable is never fetched automatically.

### 4. Extraction and OCR (`extract.py`)

- **PDFs** are read page by page with PyMuPDF. A page is OCR'd when it has fewer than 200 characters **or** fewer than
  half its tokens are real words — the second test catches scans whose text layer is junk. Whichever version has more
  real words wins, and the page is flagged `ocr=1`.
- **HTML** is converted to Markdown offline with Crawl4AI's pruning filter (strips navigation and ads), and headings stay
  with their text so a judgment's title ("X vs Y") is searchable.
- **Chunking** ends windows at clause, then sentence, then line boundaries. Documents with numbered clauses (rules,
  permits, tenders) get ~600-character chunks so a single condition is never drowned by its neighbours; prose gets
  ~1,200.

### 5. Storage and retrieval (`store.py`)

Everything lives in one SQLite file:

| Table | Holds |
| --- | --- |
| `documents` | URL, SHA-256, fetch time, HTTP status, tier, doc type, primary state and year, anchors |
| `chunks` | text, page, section, OCR flag, metadata columns used as hard filters |
| `chunks_fts` | FTS5 index (BM25) |
| `embeddings` | float32 vectors (`paraphrase-multilingual-MiniLM-L12-v2`, local) |
| `ocr_cache` | OCR text per file hash, page and DPI |
| `not_retrieved` | URLs that need a human, with the reason and card path |

A search runs your own wording *and* the expanded wording through BM25 and dense search, fuses the four rankings
(reciprocal-rank fusion) and weights by tier (official 1.0, Indian press 0.85, global 0.7). The cross-encoder then casts
one more vote. It does not get the last word, because it scores contract tables and clause fragments close to zero.

Each match is then widened to its **whole page**. A fragment such as "accident 10,000 & (Operator should change the
driver…)" means nothing without the "Penalty" heading above it. On a set of 14 known facts from the reference corpus,
this took the evidence pack from 9 found to 12.

### 6. The disambiguation gate (`gate.py`)

The gate only looks at hits that name a query person or police station — in the chunk itself, or anywhere in the same
document. Each such hit is checked in this order:

1. **State mismatch** — the hit is about a different state.
2. **PS mismatch** — it names a different police station.
3. **PS name collision** — the same ambiguous PS name (e.g. Kotwali) in a different district.
4. **Incident year** — none of its years match the query's.
5. **Corroboration** — a name match with no conflict still needs **two** independent anchors (state + district, PS,
   year, employer, statute). Otherwise: "name-only match".

Excluded hits are never silently dropped: they are reported with their reason, so nobody re-investigates a dead end.
For incident sub-queries, hits that pass the gate but never mention the person or PS are treated as off-topic, not as
evidence.

### 7. Grounded synthesis (`synth.py`)

The LLM receives only the kept evidence, each item with an ID. Its JSON answer is validated: a claim survives only if
**every** citation it uses is in the pack, and it inherits the weakest tag among them (an official fact cited together
with an allegation is reported as an allegation). If the LLM fails for any reason — network, quota, bad JSON — KhojNet
falls back to an extractive brief rather than producing an uncited one.

### 8. Human-in-the-loop (`hitl.py`)

A lookup card is a small Markdown file in `data/hitl/`:

```markdown
# HITL lookup card `106a424147`
**Portal:** Delhi Police → Citizen Services → View FIR
| Field | Enter / select |
| --- | --- |
| District | North |
| Police Station | Kotwali |
| Year | 2019 |
| Sections to look for | IPC 279, IPC 337, IPC 338, IPC 304A, BNS 281, BNS 125(a), BNS 125(b), BNS 106 |
**Then:** save the result as data/drop/court/106a424147__<name>.pdf
Status: open
```

Save the file with the card ID as its prefix, and `khojnet watch` indexes it and marks the card
`Status: resolved by <sha256>`.

---

## Using KhojNet

### Command line

| Command | What it does |
| --- | --- |
| `khojnet doctor` | Checks Tesseract `eng`/`hin` and Chromium. |
| `khojnet ingest PATH… [--tier IN_OFFICIAL\|IN_NEWS\|GLOBAL_FALLBACK]` | Archives and indexes files or folders (`.pdf`, `.html`, `.htm`, `.md`). Tier comes from the folder name (`official`, `court`, `news`) or the source URL when not given. |
| `khojnet ask "QUESTION" [--state Delhi] [--online] [--no-llm] [--json] [--filter COL=VAL]` | Investigates. Offline by default; `--online` allows Stages B–D. Filters: `jurisdiction_state`, `source_tier`, `doc_type`, `year` (repeatable). |
| `khojnet fetch URL` | Fetches, classifies, archives and indexes one URL — or writes a HITL card. |
| `khojnet watch [--once]` | Polls `data/drop/{court,official,news}/` every 5 s and ingests new files. |
| `khojnet hitl` | Lists open lookup cards. |
| `khojnet extract-tender LABEL [--extractor llm\|sgai]` | Structured tender record from an indexed document (matched by label). |
| `khojnet serve [--port 8790]` | Runs the web app on this machine only. Also watches the drop folder. |
| `khojnet mcp` | Runs the MCP server on stdio. |

Examples:

```bash
# Only official Delhi records
uv run khojnet ask "PSV badge requirements for bus drivers" --filter source_tier=IN_OFFICIAL --filter jurisdiction_state=Delhi

# Let it go to the web when the archive is thin (discovers, fetches and indexes new sources)
uv run khojnet ask "DTC e-bus concession agreement driver training clauses" --state Delhi --online

# Machine-readable output for another tool
uv run khojnet ask "..." --json > brief.json

# Tender JSON
uv run khojnet extract-tender volume_ii_dca_e_bus
```

### MCP server (Claude Code and other agents)

```bash
claude mcp add khojnet -- uv --directory /path/to/KhojNet run khojnet mcp
```

| Tool | Purpose |
| --- | --- |
| `search(query, jurisdiction_state?, source_tier?, doc_type?, year?, k?)` | Hybrid search with hard filters. |
| `ask(query, state?, online?, use_llm?)` | Full investigation: cited claims, evidence pack, `excluded_false_positives`, HITL cards, RTI questions. |
| `fetch(url)` | Archive one public URL (gated portals return a card). |
| `hitl_cards()` | Open lookup cards with their contents. |
| `ingest_drop()` | Index files saved into the drop folder and resolve their cards. |

`ask` returns the raw evidence pack as well as the brief, so the agent can write its own synthesis from cited material.

---

## Configuration

All settings live in `.env` (owner-only, gitignored). `${VAR}` references expand from keys defined earlier in the file,
and any unresolved reference is an error rather than a silent literal.

| Variable | Default | Meaning |
| --- | --- | --- |
| `LLM_BASE_URL` | — | Any OpenAI-compatible endpoint. Gemini: `https://generativelanguage.googleapis.com/v1beta/openai/` |
| `LLM_API_KEY` | — | e.g. `${GEMINI_API_KEY}` |
| `LLM_MODEL` | `gemini-3.5-flash-lite` | Model name at that endpoint |
| `SGAI_API_KEY` | — | ScrapeGraphAI key (only for `--extractor sgai`) |
| `SGAI_CREDIT_CAP` | `50` | Maximum ScrapeGraphAI credits KhojNet may spend (tracked in `data/sgai_budget.json`; results cached) |
| `OCR_DPI` | `200` | OCR render resolution |
| `KHOJNET_DATA` | `./data` | Archive, index, cards, drop folder, models |
| `KHOJNET_DB` | `$KHOJNET_DATA/khojnet.db` | Index file |
| `KHOJNET_RESEARCH` | `../dtc-driver-hiring` | Research folder: reference corpus + india-osint registry |
| `KHOJNET_LOG` | `WARNING` | Log level (logs pass through an Aadhaar / PAN / DL / API-key redactor) |

Switching providers needs no code change. For Groq, for example:

```bash
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_API_KEY=${GROQ_API_KEY}
LLM_MODEL=openai/gpt-oss-120b
```

Set `LLM_FALLBACK_BASE_URL`, `LLM_FALLBACK_API_KEY` and `LLM_FALLBACK_MODEL` to have a second provider tried once when
the main one fails (quota, overload). If both fail, findings are quoted key passages.

`tiers.toml` controls the source tiers: extra Tier 1 domains, portals that must never be automated (`gated`), Tier 2
press domains, Tier 3 fallback domains, and when the web stages run (`min_official_hits` official hits whose rerank
score exceeds `score_floor`).

---

## Project layout

```text
KhojNet/
├── README.md
├── pyproject.toml          # uv project · console script `khojnet`
├── tiers.toml              # source tiers, gated portals, web-stage thresholds
├── .env.example            # configuration template (copy to .env)
├── src/khojnet/
│   ├── config.py           # paths, .env loader, tier registry, startup checks, log redaction
│   ├── anchors.py          # gazetteer + regex anchor extractor, IPC ⇄ BNS aliases
│   ├── acquire.py          # fetch → classify → archive; Crawl4AI, Jina, Wayback
│   ├── extract.py          # PDF/HTML → text units, OCR fallback, clause-aware chunking
│   ├── store.py            # SQLite schema, ingest, hybrid search, rerank, diversity
│   ├── gate.py             # entity disambiguation gate
│   ├── router.py           # query split, Stage A–D, investigate()
│   ├── hitl.py             # lookup cards, drop-folder watcher
│   ├── synth.py            # epistemic tags, grounding, LLM, RTI drafts, tender extraction
│   ├── cli.py              # command line
│   ├── server.py           # web app: local API, background jobs, drop-folder watcher
│   ├── web/                # the web app itself (HTML, CSS, JavaScript, Geist font)
│   └── mcp_server.py       # MCP server (stdio)
├── demo/                   # recorded answers for the demo site (official records only)
├── scripts/build_demo.py   # records them
├── tests/                  # unit + benchmark + privacy tests
└── data/                   # gitignored — archive/, drop/, hitl/, models/, khojnet.db
```

The reference corpus and the research behind the design (architecture, source catalogue, tool evaluation, scraping
trials) are kept outside this repository, because the archived news pages name private individuals. KhojNet reads
them from `$KHOJNET_RESEARCH` (default `../dtc-driver-hiring/`): the corpus for the benchmark tests and
`tools/repos/india-osint/research/entries.json` for the Tier 1 portal registry. Without that folder, KhojNet uses the
Tier 1 list in `tiers.toml` and the corpus-based tests are skipped.

---

## Testing

```bash
uv run pytest -q
# 42 passed in ~55 s (with the reference corpus; without it the corpus tests are skipped)
```

| Suite | Covers |
| --- | --- |
| `test_units.py` (no corpus, no network) | `.env` expansion, Kotwali state collision, name-only quarantine, statute aliases, RTI exemption filter, grounding, LLM-failure fallback, query split, response classification, 404 → Wayback, gated portal → card with zero network calls |
| `test_benchmark.py` (real corpus, offline) | Same-name court case quarantined while the real crash report is kept · IPC 279 query reaches a BNS 281 chunk · both licence rules (3-year and 5-year) in the top 5 · OCR recovers text from four scanned PDFs · duplicate PDF stored once · re-ingest adds nothing · full Kotwali brief: no false evidence, 2026 coverage excluded, two cards, RTI drafts |
| `test_server.py` (no corpus, no network) | Other websites cannot drive the app · private addresses refused · uploads stay in the drop folder · archived pages are sandboxed · lookups resolve · unreadable files are set aside once · investigation lifecycle · whole-page evidence |
| `test_privacy.py` | [saarthi](https://github.com/SelfOverflow/saarthi) privacy gate over `src/` (no secret or PII log leaks; `.gitignore` covers secrets) · log redactor |

The two homonym tests also need the real case identity, which is deliberately kept out of the repository: set
`KHOJNET_BENCH_PERSON` (the reported name) and `KHOJNET_BENCH_HOMONYM_DOC` (file name of the older same-name
judgment) in your local `.env`, or they are skipped.

The benchmark builds a fresh index in a temporary directory every run, seeded from a persistent OCR cache
(`data/test_ocr_cache.db`), so only the very first run pays for OCR.

---

## Design decisions

| Decision | Why |
| --- | --- |
| **One SQLite file instead of a vector database** | FTS5 gives BM25 for free, metadata filters are plain SQL, and brute-force cosine over a few thousand chunks takes milliseconds. Move to `sqlite-vec` when search gets slower than about 200 ms. |
| **Deterministic anchors, not an LLM** | Query and document anchors must normalise identically, run offline at ingest time, and be explainable in an exclusion reason. |
| **Split before gating** | One brief can mix a 2019 incident with 2026 tenders; gating them together would exclude everything. |
| **Document-level person check** | A judgment titled "X vs Y" may not repeat the name in every paragraph; every chunk of a document that names the person is gated. |
| **Local embeddings** | Files you drop in (FIRs, court orders) are indexed without leaving the machine. Only the evidence chosen for an answer is sent to the LLM, and `--no-llm` sends nothing. |
| **Search small, read big** | Small passages match precisely; whole pages carry the headings and table rows that give them meaning. |
| **The reranker votes, it does not decide** | A small prose-trained model buried penalty tables that both search methods had found. |
| **Plain HTML, CSS and JavaScript for the web app** | No build step, no Node, nothing to update. Archived text is inserted as text, never as HTML. |
| **Weakest-tag rule** | A claim is only as strong as its weakest cited source. |
| **HITL instead of CAPTCHA solving** | Solvers break, violate portal terms, and remove human accountability for sensitive criminal records. |
| **ScrapeGraphAI opt-in with a budget** | The free tier is small; the LLM extractor does the same job at no credit cost, so ScrapeGraphAI is a second opinion. |

---

## Compliance and privacy

- **No CAPTCHA solving, WAF evasion or credentialed scraping.** Gated portals get a card, not a request.
- **Archive stays local.** `data/`, `.env` and `secrets/` are gitignored; archived pages may name accused or private
  persons and must not be published.
- **Accused is not guilty.** The synthesis prompt forbids stating guilt; press items are reports, union or political
  statements are allegations.
- **RTI questions ask about process**, not people: they avoid personal identifiers (8(1)(j)) and live investigation
  records (8(1)(h)), and ask for copies "with personal details removed" where relevant.
- **The web app is local.** It listens on 127.0.0.1 only, rejects requests that come from other sites, refuses to fetch
  private network addresses, and opens archived pages in a sandbox with scripts off. It has no login: do not expose it.
- **Private people stay unnamed.** Findings describe victims, witnesses and complainants by role.
- **Logs are redacted** for Aadhaar, PAN, driving-licence numbers and API keys.
- **Respect the sources.** KhojNet identifies itself with a research user-agent and fetches single pages on demand; it is
  not a crawler.

---

## Limitations

- **Clauses filed under an unrelated heading can be missed.** Two of the 14 benchmark facts still are, for example a
  retraining duty that sits inside a driving-simulator specification. Search the archive for the exact words too.
- **The reranker is English-only** (`ms-marco-MiniLM-L-6-v2`); Hindi OCR text ranks poorly. Swap in
  `jinaai/jina-reranker-v2-base-multilingual` when Hindi sources matter.
- **The gazetteer is a seed.** Police stations and districts outside the list are recognised only from context
  ("… police station"); unknown names are never treated as corroboration.
- **OCR is slow and imperfect** on tables (route charts, candidate lists).
- **Web discovery depends on DuckDuckGo** (`ddgs`) and may be rate-limited.
- **Model availability changes.** Gemini 2.5 models returned 404 for the key used in development; check `LLM_MODEL` if
  answers fall back to extractive mode.

---

## Roadmap

- Multilingual reranker and Hindi query support.
- Larger police-station and court-complex gazetteer (from Delhi Police and eCourts lists).
- Scheduled diffs on DTC, CESL and Delhi e-procurement pages for new circulars and Volume II amendments.
- Corporate-ownership chains (MCA master data, OpenCorporates) as a fourth sub-query type.
- Optional Lightpanda backend for high-volume news monitoring.

---

## Credits

Built on [Crawl4AI](https://github.com/unclecode/crawl4ai), [PyMuPDF](https://github.com/pymupdf/PyMuPDF),
[Tesseract](https://github.com/tesseract-ocr/tesseract), [fastembed](https://github.com/qdrant/fastembed),
[ddgs](https://github.com/deedy5/ddgs), [Jina Reader](https://github.com/jina-ai/reader),
[ScrapeGraphAI](https://github.com/ScrapeGraphAI/Scrapegraph-ai), the
[MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk), the Indian public-record registry
[india-osint](https://github.com/Ghongha007/india-osint), and the Internet Archive's
[Wayback Machine](https://web.archive.org). The web app is set in [Geist](https://github.com/vercel/geist-font)
(SIL Open Font License, included).

---

## License

[MIT](LICENSE) © 2026 Punit Ranjan.

KhojNet is a research aid. It does not give legal advice, and its output is a starting point for verification, not a
finding of fact about any person.
