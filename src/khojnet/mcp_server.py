"""KhojNet MCP server (stdio). The client (e.g. Claude Code) can synthesize from the returned evidence pack itself."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from . import config, hitl, router, store

server = MCPServer("khojnet", instructions=(
    "Indian-first public-record research over a local archive. Every finding carries a citation and an epistemic tag; "
    "excluded_false_positives are homonyms that must NOT be merged. Gated portals return HITL cards, never bypasses."))


def _db():
    return store.connect()


def _slim(h: dict) -> dict:
    return {"id": h["id"], "cite": h["cite"], "tier": h["tier"], "doc_type": h["doc_type"], "score": round(h["score"], 4),
            "text": h["text"][:1200]}


@server.tool()
def search(query: str, jurisdiction_state: str | None = None, source_tier: str | None = None,
           doc_type: str | None = None, year: int | None = None, k: int = 10) -> str:
    """Hybrid BM25 + dense + rerank search over the archive, with optional hard metadata filters. Not gated."""
    filters = {k_: v for k_, v in {"jurisdiction_state": jurisdiction_state, "source_tier": source_tier,
                                   "doc_type": doc_type, "year": year}.items() if v is not None}
    return json.dumps([_slim(h) for h in store.search(_db(), query, filters=filters or None, k=k)], ensure_ascii=False)


@server.tool()
def ask(query: str, state: str | None = None, online: bool = False, use_llm: bool = True) -> str:
    """Investigate: split into sub-queries, retrieve, apply the disambiguation gate, synthesize cited claims,
    and return evidence, excluded_false_positives, HITL cards and RTI questions per sub-query."""
    return json.dumps(router.investigate(_db(), query, state=state, online=online, use_llm=use_llm),
                      default=str, ensure_ascii=False)


@server.tool()
def fetch(url: str) -> str:
    """Fetch, archive (SHA-256) and index one public URL. CAPTCHA/403 portals produce a HITL card instead."""
    from . import acquire
    return json.dumps(acquire.fetch(_db(), url), default=str)


@server.tool()
def hitl_cards() -> str:
    """List open human-in-the-loop lookup cards (markdown file paths and contents)."""
    return json.dumps({str(p): p.read_text(encoding="utf-8") for p in hitl.open_cards()}, ensure_ascii=False)


@server.tool()
def ingest_drop() -> str:
    """Index files the human saved into data/drop/<court|official|news>/ and resolve their cards."""
    return json.dumps(hitl.scan_drop(_db()), default=str)


def main() -> None:
    config.setup()
    server.run("stdio")
