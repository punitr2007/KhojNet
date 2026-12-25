"""Record the answers shown on the GitHub Pages demo: `uv run python scripts/build_demo.py`.

Uses official rulebooks and contracts only. Press reports, court files and recruitment lists name private people and
must never be added to RECORDS. Phone numbers and e-mail addresses are removed. Review demo/ before committing it.
"""

import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

from khojnet import config, store

# label fragment -> public address, when the archived copy was added as a local file
RECORDS = {
    "volume_ii_dca_e_bus.pdf": None,
    "dtc-concession-agreements-tcmsl": "https://dtc.delhi.gov.in/sites/default/files/DTC/circulars-orders/tcmsl_concession_agreement_100_ac_e-bus_1_2_1.pdf",
    "permit_condition_for_stage_carriage": None,
    "transport-dept-permit-conditions.pdf": "",
    "AmendNo_131_tenderNo1919": "https://www.convergence.co.in/public/images/electric_bus/AmendNo_131_tenderNo1919_1.pdf",
}
QUESTIONS = [
    "What penalties and duties follow a fatal accident under the DTC e-bus concession agreement?",
    "What licence, badge and training must a bus driver have under the permit conditions and the concession agreement?",
    "2019 Kotwali PS accident case involving a DTC bus",
]
CONTACT = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?:\+?91[\s()-]*)?(?:\(\d{2,4}\)\s*)?\b\d{8,10}\b")
OUT = config.ROOT / "demo"


def main() -> None:
    config.setup()
    src = config.db_path()
    os.environ["FASTEMBED_CACHE_PATH"] = str(config.data_dir() / "models")
    work = Path(tempfile.mkdtemp())
    os.environ["KHOJNET_DATA"], os.environ["KHOJNET_DB"] = str(work), str(work / "demo.db")
    with sqlite3.connect(src) as a, sqlite3.connect(work / "demo.db") as b:
        a.backup(b)
    config.setup()
    db = store.connect()
    with db:
        keep = {}
        for frag, url in RECORDS.items():
            i, u = db.execute("SELECT id, url FROM documents WHERE label LIKE ? LIMIT 1", (f"%{frag}%",)).fetchone()
            keep[i] = u if url is None else url
        ids = ",".join(map(str, keep))
        db.execute(f"DELETE FROM embeddings WHERE chunk_id IN (SELECT id FROM chunks WHERE doc_id NOT IN ({ids}))")
        db.execute(f"DELETE FROM chunks WHERE doc_id NOT IN ({ids})")
        db.execute(f"DELETE FROM documents WHERE id NOT IN ({ids})")
        db.execute("DELETE FROM investigations")
        db.executemany("UPDATE documents SET url=? WHERE id=?", [(u, i) for i, u in keep.items()])
        for i, text in db.execute("SELECT id, text FROM chunks").fetchall():
            db.execute("UPDATE chunks SET text=? WHERE id=?", (CONTACT.sub("[contact removed]", text), i))
        db.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")

    from starlette.testclient import TestClient

    from khojnet import server

    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir()
    write = lambda name, data: (OUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8")
    cited: dict[int, set] = {i: set() for i in keep}
    with TestClient(server.create_app(watch=False), base_url="http://127.0.0.1", headers={"X-KhojNet": "1"}) as c:
        for q in QUESTIONS:
            i = c.post("/api/investigations", json={"query": q, "state": "Delhi"}).json()["id"]
            while (inv := c.get(f"/api/investigations/{i}").json())["status"] == "running":
                time.sleep(0.5)
            assert inv["status"] == "done", inv["error"]
            assert all(s["mode"] in ("llm", "empty") for s in inv["result"]["sections"]), "language model unavailable: run again"
            for s in inv["result"]["sections"]:
                used = {x for cl in s["claims"] for x in cl["citation_ids"]}
                s["evidence"] = [e for e in s["evidence"] if e["id"] in used]
                for e in s["evidence"]:
                    cited[e["doc_id"]].add(e["page"])
            write(f"investigations-{i}", inv)
        docs = c.get("/api/documents").json()
        for d in docs:
            pages = {p for p in cited[d["id"]] if p}
            if not pages:
                continue
            rows = db.execute(f"SELECT id, page, section, text, ocr FROM chunks WHERE doc_id=? AND page IN ({','.join('?' * len(pages))}) "
                              "ORDER BY id", (d["id"], *pages)).fetchall()
            write(f"documents-{d['id']}", {**d, "tender": "Volume ii" in d["title"], "passages": len(rows), "items": [dict(r) for r in rows]})
            d["passages"] = len(rows)
        contract = next(d["id"] for d in docs if "Volume ii" in d["title"])
        write(f"documents-{contract}-tender", c.post(f"/api/documents/{contract}/tender").json())
        write("documents", [d for d in docs if cited[d["id"]]])
        write("investigations", c.get("/api/investigations").json())
        write("cards", c.get("/api/cards").json())
        write("status", {**c.get("/api/status").json(), "problems": []})
    shutil.rmtree(work)
    print(*(f"{p.name} {p.stat().st_size // 1024} KB" for p in sorted(OUT.iterdir())), sep="\n")


if __name__ == "__main__":
    main()
