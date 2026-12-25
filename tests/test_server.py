"""Web app: trust boundaries, uploads, lookups, investigation lifecycle. No network, no models, no research corpus."""

import time

import httpx
import numpy as np
import pytest
from starlette.testclient import TestClient

from khojnet import gate, hitl, router, server, store, synth
from khojnet.anchors import Anchors, extract

H = {"X-KhojNet": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KHOJNET_DATA", str(tmp_path))
    monkeypatch.setenv("KHOJNET_DB", str(tmp_path / "t.db"))
    monkeypatch.setattr(store, "embed", lambda texts: np.ones((len(texts), 4), dtype=np.float32))
    for d in ("hitl", "drop/official", "drop/court", "drop/news"):
        (tmp_path / d).mkdir(parents=True)
    server.ACTIVITY.clear()
    with TestClient(server.create_app(watch=False), base_url="http://127.0.0.1") as c:
        yield c


def test_other_sites_cannot_drive_the_app(client):
    assert client.post("/api/investigations", json={"query": "x"}).status_code == 403
    assert client.get("/api/status", headers={"host": "evil.example"}).status_code == 400
    assert "default-src 'self'" in client.get("/").headers["content-security-policy"]


@pytest.mark.parametrize("url", ["http://127.0.0.1:22/", "http://169.254.169.254/latest", "file:///etc/passwd", "nonsense"])
def test_fetch_refuses_private_and_non_web_addresses(client, url):
    assert client.post("/api/fetch", json={"url": url}, headers=H).status_code == 400


def test_upload_stays_in_drop_folder_and_resolves_card(client, tmp_path):
    card = hitl.card("https://services.ecourts.gov.in/", extract("Kotwali PS Delhi 2019", is_query=True), "x").stem
    page = b"<html><title>Order sheet | eCourts</title><body><h1>Order</h1><p>" + b"The accused was admonished by the court. " * 20 + b"</p></body></html>"
    r = client.post(f"/api/upload?folder=court&card={card}&name=../../../evil order.html", content=page, headers=H)
    assert r.status_code == 202 and [p.name for p in (tmp_path / "drop/court").iterdir()] == [f"{card}__evil order.html"]
    done = hitl.scan_drop(store.connect())
    assert done[0]["doc_id"] and client.get("/api/cards").json()[0]["open"] is False
    doc = client.get("/api/documents").json()[0]
    assert doc["title"] == "Order sheet"
    # archived pages are untrusted and must not run in this origin
    assert client.get(f"/api/documents/{doc['id']}/file").headers["content-security-policy"].startswith("sandbox")


def test_saving_an_already_archived_file_still_resolves_the_card(client, tmp_path):
    body = "<p>" + "Same page saved twice by hand. " * 30 + "</p>"
    (tmp_path / "drop/news/a.html").write_text(body)
    hitl.scan_drop(store.connect())
    card = hitl.card("https://example.com/a", Anchors(), "blocked").stem
    (tmp_path / f"drop/news/{card}__a.html").write_text(body)
    hitl.scan_drop(store.connect())
    assert not hitl.open_cards()


def test_same_lookup_asked_twice_makes_one_card(client):
    a = hitl.card("https://delhipolice.gov.in/", extract("Kotwali PS Delhi 2019 IPC 279", is_query=True), "x")
    b = hitl.card("https://delhipolice.gov.in/", extract("Kotwali PS Delhi 2019 IPC 304A", is_query=True), "x")
    assert a == b and a != hitl.card("https://delhipolice.gov.in/", extract("Kotwali PS Delhi 2020", is_query=True), "x")


def test_evidence_carries_the_whole_page(client):
    db = store.connect()
    with db:
        db.execute("INSERT INTO documents (id, sha256, url, label, local_path, tier, anchors_json) VALUES (1,'s','u','a.pdf','/x/a.pdf','IN_OFFICIAL','{}')")
        for i, t in enumerate(("Annex I. Penalty per incident. Fatal accident", "Fatal accident 10,000 and change the driver"), 1):
            db.execute("INSERT INTO chunks (id, doc_id, page, section, text, source_tier, anchors_json) VALUES (?,1,159,'page 159',?,'IN_OFFICIAL','{}')", (i, t))
    pages = store.whole_pages(db, [store._hit(db, 2), store._hit(db, 1)])
    assert [p["text"] for p in pages] == ["Annex I. Penalty per incident. Fatal accident 10,000 and change the driver"]


def test_one_empty_pdf_does_not_end_an_investigation(client):
    from khojnet import acquire
    c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
        200, headers={"content-type": "application/pdf"}, content=b"" if "empty" in str(r.url) else b"not a pdf")))
    for u in ("https://example.org/empty.pdf", "https://example.org/broken.pdf"):
        assert acquire.fetch(store.connect(), u, client=c)["state"] == "unreadable"


def test_discovery_drops_junk_and_mirrored_links(monkeypatch):
    batches = [[{"href": "/go/v1/abc"}],
               [{"href": "https://cag.gov.in/a/121774"}, {"href": "https://cag.gov.in/b/121774"},
                {"href": "https://elsewhere.com/x"}, {"href": "https://cag.gov.in/report.pdf"}]]

    class Fake:
        def text(self, *a, **k):
            return batches.pop(0)
    monkeypatch.setattr("ddgs.DDGS", Fake)
    assert router.discover("q", ["cag.gov.in"]) == ["https://cag.gov.in/report.pdf", "https://cag.gov.in/a/121774"]


def test_unreadable_file_is_set_aside_once(client, tmp_path):
    (tmp_path / "drop/official/broken.pdf").write_bytes(b"not a pdf")
    db = store.connect()
    assert "error" in hitl.scan_drop(db)[0]
    assert (tmp_path / "drop/failed/broken.pdf").exists() and hitl.scan_drop(db) == []


@pytest.mark.parametrize("q", ["folder=../..&name=a.pdf", "folder=court&name=a.exe", "folder=court&name=a.pdf&card=../x"])
def test_bad_uploads_rejected(client, q):
    assert client.post(f"/api/upload?{q}", content=b"x", headers=H).status_code == 400


def _wait(client, i):
    for _ in range(100):
        d = client.get(f"/api/investigations/{i}").json()
        if d["status"] != "running":
            return d
        time.sleep(0.02)


def test_investigation_lifecycle(client, monkeypatch):
    monkeypatch.setattr(router, "investigate", lambda db, q, **k: {"query": q, "sections": [{"hitl_cards": ["/x/abc.md"]}]})
    i = client.post("/api/investigations", json={"query": " hello "}, headers=H).json()["id"]
    d = _wait(client, i)
    assert d["status"] == "done" and d["query"] == "hello" and d["result"]["sections"][0]["hitl_cards"] == ["abc"]

    def boom(*a, **k):
        raise RuntimeError("no disk")
    monkeypatch.setattr(router, "investigate", boom)
    i2 = client.post("/api/investigations", json={"query": "x"}, headers=H).json()["id"]
    assert "no disk" in _wait(client, i2)["error"]
    assert client.post("/api/investigations", json={"query": "  "}, headers=H).status_code == 400
    assert client.delete(f"/api/investigations/{i}", headers=H).status_code == 204
    assert client.get(f"/api/investigations/{i}").status_code == 404


def test_a_crash_claiming_lives_is_not_an_allegation():
    hit = lambda t: {"tier": "IN_NEWS", "text": t}
    assert synth.tag(hit("The crash claimed eight lives, police said.")) == "press_report"
    assert synth.tag(hit("The union claimed recruitment was hurried.")) == "allegation"


def test_checks_agree_with_the_gate():
    q = extract("Amit Kumar Kotwali PS North Delhi 2019 IPC 279", is_query=True)
    text = "A case was registered against Amit Kumar at PS Kotwali, Delhi in 2019 under Section 279 IPC. The bus later crashed at Sangam Vihar."
    h = {"text": text, "anchors": extract(text), "doc_anchors": Anchors()}
    assert gate.check(q, h) is None
    assert not [c for c in gate.compare(q, h) if c["match"] is False]


def test_news_about_a_court_is_still_news(client, tmp_path):
    (tmp_path / "drop/news/court-sends-driver-to-custody.html").write_text("<p>" + "A Delhi court sent him to custody. " * 20 + "</p>")
    hitl.scan_drop(store.connect())
    assert client.get("/api/documents").json()[0]["doc_type"] == "news"
