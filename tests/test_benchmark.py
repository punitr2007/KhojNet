"""Benchmark against the real Sangam Vihar / Kotwali / DTC e-bus corpus (offline; first run OCRs + downloads models)."""

from conftest import STATS, doc_hits

from khojnet import gate, router, store
from khojnet.anchors import extract
from khojnet.extract import real_word_chars


def test_benchmark_disambiguation(db, bench):
    person, homonym_doc = bench
    q = f"{person} DTC bus driver Sangam Vihar 2026 BNS 281"
    a = extract(q, is_query=True)
    hits = store.search(db, q, anchors=a, k=40)
    kept, excluded = gate.gate(a, hits, store.docs_naming(db, a.persons))
    dhc = doc_hits(excluded, homonym_doc)
    assert dhc, "the 2014 same-name High Court judgment must be quarantined"
    assert "incident year" in dhc[0]["exclusion_reason"]
    assert not doc_hits(kept, homonym_doc)
    assert doc_hits(kept, "tribune-crash.html"), "Tribune 2026 crash report must be kept"


def test_statute_alias_retrieval(db):
    q = "IPC 279 rash driving case Sangam Vihar"
    hits = store.search(db, q, anchors=extract(q, is_query=True), k=15)
    tribune = doc_hits(hits, "tribune-crash.html")
    assert any("281" in h["text"] for h in tribune), "IPC 279 query must reach the BNS 281 chunk"


def test_hiring_rules(db):
    sub = [s for s in router.split("licence years required for DTC contract driver hiring") if s.kind == "rules"][0]
    hits = store.search(db, sub.text, anchors=sub.anchors, k=5)
    names = {h["label"].rsplit("/", 1)[-1] for h in hits}
    assert "dtc-short-term-contract-driver-notice.pdf" in names, names
    assert "transport-dept-permit-conditions.pdf" in names, names


def test_ocr(db):
    for name in ("dtc-female-driver-drive.pdf", "dtc-rr-amendment-drivers-male.pdf",
                 "6.pld-iii_cont._female_driver_2022_2740.pdf", "dtc_devi_circular.pdf"):
        rows = db.execute("SELECT c.text FROM chunks c JOIN documents d ON d.id=c.doc_id "
                          "WHERE d.label LIKE ? AND c.ocr=1", (f"%/{name}",)).fetchall()
        assert rows, f"{name}: no OCR'd chunk"
        assert real_word_chars(" ".join(r[0] for r in rows)) > 200, name


def test_dedupe(db):
    n = db.execute("SELECT count(*) FROM documents WHERE label LIKE '%AmendNo_131_tenderNo1919_1%'").fetchone()[0]
    assert n == 1
    assert STATS["skipped"] >= 1


def test_reingest_is_noop(db):
    from conftest import CORPUS
    assert store.ingest_paths(db, CORPUS)["new"] == 0


def test_kotwali_brief_offline(db, bench):
    r = router.investigate(db, f"Find 2019 Kotwali PS accident records for DTC driver {bench[0]}, "
                               "plus e-bus contractor hiring & tender status", state="Delhi", use_llm=False)
    inc, rules = r["sections"]
    assert not inc["evidence"], "corpus has no 2019 Kotwali record"
    assert len(inc["hitl_cards"]) == 2 and inc["rti"]
    # 2026 Sangam Vihar coverage must never merge into the 2019 Kotwali incident
    assert any("2026" in x["reason"] and "/news/" in x["cite"] for x in inc["excluded_false_positives"])
    assert rules["evidence"] and all(c["cites"] for c in rules["claims"])
