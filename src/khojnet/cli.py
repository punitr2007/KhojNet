"""khojnet serve | ingest | ask | fetch | watch | hitl | extract-tender | mcp | doctor"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config


def _db():
    from . import store
    return store.connect()


def render(result: dict) -> str:
    out = [f"# {result['query']}\n"]
    for i, s in enumerate(result["sections"], 1):
        sq = s["sub_query"]
        a = {k: v for k, v in sq["anchors"].items() if v}
        out.append(f"## {i}. {sq['kind'].title()} sub-query\n`{json.dumps(a, ensure_ascii=False)}`  "
                   f"stages={','.join(s['stages'])} coverage={s['coverage']} mode={s['mode']}\n")
        out.append("### Findings" if s["claims"] else "### Findings\n_No kept evidence for this sub-query._")
        for c in s["claims"]:
            check = f" (CHECK: {', '.join(c['unverified'])} not found on the cited page)" if c.get("unverified") else ""
            out.append(f"- **[{c['tag']}]** {c['text']} {' '.join(c['cites'])}{check}")
        if s["gaps"]:
            out.append("\n### Gaps\n" + "\n".join(f"- {g}" for g in s["gaps"]))
        if s["excluded_false_positives"]:
            out.append("\n### excluded_false_positives")
            out += [f"- {x['cite']} — {x['reason']}" for x in s["excluded_false_positives"]]
        if s["hitl_cards"]:
            out.append("\n### HITL lookup cards\n" + "\n".join(f"- {c}" for c in s["hitl_cards"]))
        if s["rti"]:
            out.append("\n### RTI questions (Section 6(1))")
            out += [f"{n}. ({q['to']}) {q['question']}" for n, q in enumerate(s["rti"], 1)]
        out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    config.setup()
    p = argparse.ArgumentParser(prog="khojnet", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("ingest", help="archive + index files/folders")
    i.add_argument("paths", nargs="+", type=Path)
    i.add_argument("--tier", choices=["IN_OFFICIAL", "IN_NEWS", "GLOBAL_FALLBACK"])
    a = sub.add_parser("ask", help="investigate a query (offline unless --online)")
    a.add_argument("query")
    a.add_argument("--state")
    a.add_argument("--online", action="store_true", help="allow Stage B-D web discovery")
    a.add_argument("--no-llm", action="store_true", help="extractive brief, no LLM call")
    a.add_argument("--json", action="store_true")
    a.add_argument("--filter", action="append", default=[], metavar="COL=VAL",
                   help="hard filter: jurisdiction_state|source_tier|doc_type|year (repeatable)")
    f = sub.add_parser("fetch", help="fetch + archive one URL (gated portals -> HITL card)")
    f.add_argument("url")
    w = sub.add_parser("watch", help="poll data/drop/ and ingest new files")
    w.add_argument("--once", action="store_true")
    sub.add_parser("hitl", help="list open HITL cards")
    t = sub.add_parser("extract-tender", help="structured tender record from an indexed document label")
    t.add_argument("label")
    t.add_argument("--extractor", choices=["llm", "sgai"], default="llm")
    sv = sub.add_parser("serve", help="open the web app on this machine")
    sv.add_argument("--port", type=int, default=8790)
    sub.add_parser("mcp", help="run the MCP server on stdio")
    sub.add_parser("doctor", help="check OCR / browser prerequisites")
    args = p.parse_args(argv)

    if args.cmd == "doctor":
        problems = config.check_startup()
        print("\n".join(problems) or "ok: tesseract eng+hin, chromium")
        return 1 if problems else 0
    if args.cmd == "mcp":
        from .mcp_server import main as mcp_main
        mcp_main()
        return 0
    if args.cmd == "serve":
        from .server import main as serve_main
        serve_main(args.port)
        return 0
    if args.cmd == "hitl":
        from . import hitl
        print("\n".join(map(str, hitl.open_cards())) or "no open cards")
        return 0

    db = _db()
    if args.cmd == "ingest":
        from . import store
        if problems := config.check_startup():
            print("warning: " + "; ".join(problems), file=sys.stderr)
        print(json.dumps(store.ingest_paths(db, args.paths, args.tier)))
    elif args.cmd == "ask":
        from . import router
        filters = {}
        for kv in args.filter:
            k, v = kv.split("=", 1)
            filters[k] = int(v) if k == "year" else v
        r = router.investigate(db, args.query, state=args.state, online=args.online, use_llm=not args.no_llm,
                               filters=filters or None)
        print(json.dumps(r, default=str, ensure_ascii=False, indent=1) if args.json else render(r))
    elif args.cmd == "fetch":
        from . import acquire
        print(json.dumps(acquire.fetch(db, args.url), default=str, indent=1))
    elif args.cmd == "watch":
        from . import hitl
        hitl.watch(db, once=args.once)
    elif args.cmd == "extract-tender":
        from . import synth
        rows = db.execute("SELECT c.text FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE d.label LIKE ? "
                          "ORDER BY c.page, c.id", (f"%{args.label}%",)).fetchall()
        if not rows:
            print(f"no indexed document matches {args.label!r}", file=sys.stderr)
            return 2
        rec = synth.extract_tender("\n".join(r[0] for r in rows), args.label, extractor=args.extractor)
        print(rec.model_dump_json(indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
