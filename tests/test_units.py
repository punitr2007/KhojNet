"""Fast tests: no corpus, no network."""

import os
from pathlib import Path

import httpx
import pytest

from khojnet import acquire, config, gate, router, synth
from khojnet.anchors import Anchors, expand_statutes, extract

TRIALS = config.RESEARCH / "scraped_trials"


def test_env_expand(tmp_path, monkeypatch):
    monkeypatch.delenv("KN_A", raising=False)
    monkeypatch.delenv("KN_B", raising=False)
    monkeypatch.delenv("KN_MISSING", raising=False)
    env = tmp_path / ".env"
    env.write_text("KN_A=secret-1\nKN_B=${KN_A}\n")
    config.load_env(env)
    assert os.environ["KN_B"] == "secret-1"
    env.write_text("KN_C=${KN_MISSING}\n")
    with pytest.raises(ValueError, match="KN_C"):
        config.load_env(env)


def _hit(text, **doc):
    a = extract(text)
    return {"text": text, "anchors": a, "doc_anchors": Anchors(**{k: frozenset(v) for k, v in doc.items()}) | a}


def test_kotwali_state_collision():
    q = extract("Amit Kumar Kotwali PS North Delhi 2019 IPC 279", is_query=True)
    assert q.states == {"Delhi"} and q.districts == {"North"}
    # synthetic metadata only: the corpus holds no Patna record
    patna = {"text": "accident case at Kotwali police station", "anchors": Anchors(
        states=frozenset({"Bihar"}), districts=frozenset({"Patna"}), police_stations=frozenset({"Kotwali"}),
        years=frozenset({2019})), "doc_anchors": Anchors()}
    reason = gate.check(q, patna)
    assert reason and "state mismatch" in reason


def test_article_covering_two_incidents_not_a_collision():
    q = extract("Amit Kumar Kotwali PS North Delhi 2019 IPC 279", is_query=True)
    h = _hit("A case was registered against Amit Kumar at PS Kotwali, Delhi (FIR No. 427/2019) under Sections 279 "
             "and 337 IPC. The DTC bus crashed at Sangam Vihar in 2026.")
    assert gate.check(q, h) is None


def test_name_only_match_quarantined():
    q = extract("Amit Kumar DTC driver Sangam Vihar 2026", is_query=True)
    h = _hit("Amit Kumar was promoted.")  # no corroborating anchor at all
    assert "name-only" in gate.check(q, h)


def test_statute_alias():
    assert {"BNS 281"} <= expand_statutes({"IPC 279"})
    assert {"IPC 337", "IPC 338"} <= expand_statutes({"BNS 125"})
    a = extract("Sections 105 (culpable homicide), 281 (rash driving) and 324 (mischief) of the BNS")
    assert a.statutes == {"BNS 105", "BNS 281", "BNS 324"}


def test_rti_filter():
    ok, ex, rewrite = synth.rti_check("What is the driver's DL number?")
    assert not ok and ex == "8(1)(j)" and "verified" in rewrite
    ok, ex, _ = synth.rti_check("Please give a copy of the case diary.")
    assert not ok and ex == "8(1)(h)"
    for q in synth.rti_questions({"police_stations": ["Kotwali"], "years": [2019], "districts": ["North"]}):
        assert synth.rti_check(q["question"])[0], q


def test_grounding():
    ev = [{"id": "C1", "cite": "[a.pdf#p1]", "tag": "official_record", "text": "x"},
          {"id": "C2", "cite": "[news]", "tag": "allegation", "text": "y"}]
    claims = synth.ground([{"text": "ok", "citation_ids": ["C1"]},
                           {"text": "invented", "citation_ids": ["C99"]},
                           {"text": "uncited", "citation_ids": []},
                           {"text": "mixed", "citation_ids": ["C1", "C2"]}], ev)
    assert [c["text"] for c in claims] == ["ok", "mixed"]
    assert claims[1]["tag"] == "allegation"  # weakest cited source wins


def test_figures_missing_from_the_cited_page_are_flagged():
    page = "verbally, within 1 (one) hour of its occurrence ... within 5 (five) minutes. Penalty 10,000. Licence for 03 years."
    assert synth.unverified_figures("must notify within one minute", page) == ["1 minute"]
    assert synth.unverified_figures("within one hour, or 5 minutes if fatal; Rs. 10,000; three years", page) == []
    assert synth.unverified_figures("10th pass and 1 month", "minimum tenth standard; minimum of01 month training") == []
    assert synth.unverified_figures("a penalty of Rs 25,000", page) == ["25000"]


def test_llm_failure_falls_back_to_extractive():
    class Boom:
        class chat:
            class completions:
                @staticmethod
                def create(**_):
                    raise RuntimeError("quota")
    ev = [{"id": "C1", "cite": "[a]", "tag": "official_record", "text": "Licence must be 3 years old. More."}]
    out = synth.synthesize("q", ev, client=Boom)
    assert out["mode"].startswith("extractive") and out["claims"][0]["citation_ids"] == ["C1"]


def test_query_split():
    subs = router.split("Find 2019 Kotwali PS accident records for DTC driver Amit Kumar, "
                        "plus e-bus contractor hiring & tender status", state="Delhi")
    kinds = [s.kind for s in subs]
    assert kinds == ["incident", "rules"]
    inc, rules = subs
    assert inc.anchors.police_stations == {"Kotwali"} and inc.anchors.districts == {"North"}
    assert inc.anchors.years == {2019} and inc.anchors.persons == {"Amit Kumar"}
    assert {"IPC 279", "IPC 337", "IPC 338", "BNS 281", "BNS 125(a)", "BNS 125(b)"} <= inc.anchors.statutes
    assert not rules.anchors.years and not rules.anchors.persons and not rules.anchors.police_stations


def test_contract_question_beside_a_named_case_is_not_gated():
    subs = router.split("2019 Kotwali PS accident case of DTC driver Amit Kumar, plus what penalties follow a fatal "
                        "accident under the DTC e-bus concession agreement", state="Delhi")
    assert [s.kind for s in subs] == ["incident", "rules"] and not subs[1].anchors.persons


@pytest.mark.skipif(not TRIALS.exists(), reason="trial fixtures absent")
def test_classify():
    ecourts = (TRIALS / "courts/ecourts_services_httpx.html").read_text(errors="ignore")
    assert acquire.classify(200, ecourts, content_type="text/html") == "captcha"
    kanoon = (TRIALS / "jina_markdown/indiankanoon_dtc_driver.md").read_text(errors="ignore")
    assert acquire.classify(200, kanoon) == "blocked"
    assert acquire.classify(200, "<html><body><script>app()</script></body></html>", content_type="text/html") == "js_shell"
    assert acquire.classify(200, "", "https://gem.gov.in/x") == "captcha"
    article = "<html><body>" + "<p>Long news article text.</p>" * 60 + '<script>{"internationalCaptcha":"0"}</script></body></html>'
    assert acquire.classify(200, article, content_type="text/html") == "ok"  # JS config is not a CAPTCHA  # registry-gated, no network needed


def test_404_goes_to_wayback(tmp_path, monkeypatch):
    monkeypatch.setenv("KHOJNET_DATA", str(tmp_path))
    from khojnet import store

    seen = []

    def handler(req: httpx.Request):
        seen.append(str(req.url))
        if "wayback/available" in str(req.url):
            return httpx.Response(200, json={"archived_snapshots": {}})
        if "cdx/search" in str(req.url):
            return httpx.Response(200, json=[])
        return httpx.Response(404, text="not found")

    out = acquire.fetch(store.connect(tmp_path / "t.db"), "https://dtc.delhi.gov.in/dtc/tenders",
                        client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert out["state"] == "not_found" and out["wayback"] is None
    assert any("archive.org/wayback/available" in u for u in seen)


def test_gated_portal_makes_card_without_network(tmp_path, monkeypatch):
    monkeypatch.setenv("KHOJNET_DATA", str(tmp_path))
    from khojnet import store

    def handler(req):
        raise AssertionError("must not touch a gated portal")

    q = extract("Kotwali PS North Delhi 2019 Amit Kumar", is_query=True)
    out = acquire.fetch(store.connect(tmp_path / "t.db"), "https://services.ecourts.gov.in/ecourtindia_v6/",
                        anchors=q, client=httpx.Client(transport=httpx.MockTransport(handler)))
    card = Path(out["card"]).read_text()
    assert out["state"] == "captcha" and "Tis Hazari" in card and "Kotwali" in card and "Status: open" in card
