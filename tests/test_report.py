"""The beginner's report: plain-English content and the PDF download."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from nrscanner import api, engine
from nrscanner.models import EtfReport, PeerSelection, Resolution, ScanSettings
from nrscanner.report import build_plain_report, render_pdf
from nrscanner.report.pdf import safe
from tests.conftest import load_fixture

# A Python None / NaN printed into a sentence. ("None of the companies ..." is ordinary English.)
LEAKS = re.compile(r"\bNone\b(?! of the)|\bnan\b|\bNaN\b|\binf\b|\{|\}")


@pytest.fixture
def offline(monkeypatch, industries):
    """Run the real engine on recorded data: scan(target, peers, **settings) -> ScanResult."""
    class Provider:
        def screen_industry(self, key, region="us", size=60):
            return industries.get((key, region)) or industries.get((key, "us"))

    def scan(target, peers=(), **settings):
        monkeypatch.setenv("NRSCANNER_STRICT", "1")
        monkeypatch.setattr(engine.peers, "resolve_query", lambda q, p: Resolution(query=q, symbol=q.upper()))
        monkeypatch.setattr(engine.peers, "discover_peers", lambda c, p, n=3: (
            [PeerSelection(symbol=s, name=s, reason=f"{s} competes with {c.symbol}") for s in peers], None))
        monkeypatch.setattr(engine, "load_company", lambda s, p, **k: load_fixture(s))
        monkeypatch.setattr(engine, "load_market", lambda p, companies=(): load_fixture("_market"))
        return engine.run_scan(target, settings=ScanSettings(**settings), provider=Provider())
    return scan


def all_text(plain) -> str:
    parts = [plain.answer, plain.answer_reason, plain.score_text, plain.what_it_does or "", plain.price_check,
             plain.plan_title, plain.plan_intro, plain.best_pick, *plain.good, *plain.watch_out]
    parts += [f"{r.question} {r.rating} {r.explanation}" for r in plain.report_card]
    parts += [f"{s.title} {s.text}" for s in plain.plan_steps]
    parts += [f"{p.symbol} {p.name} {p.price_view} {p.one_liner}" for p in plain.peers]
    return "\n".join(parts)


@pytest.mark.parametrize("target,peers", [("MSFT", ["AAPL", "LLY", "COST"]), ("AMD", ["NVDA", "AVGO", "INTC"]),
                                          ("RIVN", ["GME", "WEED.TO"]), ("RY.TO", ["TD.TO", "MFC.TO", "JPM"]),
                                          ("O", ["ENB.TO"]), ("CNQ.TO", []), ("SHOP.TO", ["CSU.TO"]), ("TSM", ["NVDA"])])
def test_plain_report_is_complete_and_clean(offline, target, peers):
    result = offline(target, peers)
    plain = result.plain
    assert plain is not None and plain.symbol == target
    assert plain.answer and plain.answer_reason and plain.score_text and plain.plan_title and plain.plan_intro
    assert plain.answer_tone in ("positive", "neutral", "negative")
    assert len(plain.report_card) == 7 and all(r.question.endswith("?") and r.explanation for r in plain.report_card)
    assert len(plain.peers) == len(peers) + 1 and sum(p.is_target for p in plain.peers) == 1
    assert plain.glossary and plain.disclaimer
    text = all_text(plain)
    assert not LEAKS.search(text), f"raw value leaked into the plain report: {LEAKS.search(text).group(0)!r}"
    assert "  " not in plain.answer_reason
    payload = result.model_dump_json()
    assert "NaN" not in payload and json.loads(payload)["plain"]["symbol"] == target


def test_plain_report_matches_the_scan(offline):
    result = offline("MSFT", ["AAPL", "LLY", "COST"])
    plain, stock = result.plain, result.target
    plan = stock.technical.plan
    assert stock.fundamental.passed_gate and plan.has_entry
    assert plain.passed and plain.answer_tone == "positive" and plain.answer.startswith("Yes")
    steps = {s.title: s.text for s in plain.plan_steps}
    assert f"{plan.entry:,.2f}" in steps["1. Buy price"]
    assert f"{plan.stop:,.2f}" in steps["2. Safety exit (stop-loss)"]
    for target in plan.targets:
        assert f"{target.price:,.2f}" in steps["3. Take profit"]
    assert f"{plan.position.shares:,} shares" in steps["4. How much to buy"]
    assert f"{stock.fundamental.score:.0f} out of 100" in plain.score_text

    gated = offline("AMD", ["NVDA", "AVGO", "INTC"])
    assert not gated.target.fundamental.passed_gate
    assert not gated.plain.passed and "No trade plan" in gated.plain.plan_title
    assert not any(s.title.startswith("1. Buy") for s in gated.plain.plan_steps), "no buy price for a gated stock"
    assert gated.verdict.winner and gated.verdict.winner in gated.plain.best_pick

    weak = offline("RIVN", ["GME"])
    assert weak.plain.answer_tone == "negative" and weak.plain.answer.startswith("No")
    assert "None of the companies" in weak.plain.best_pick


@pytest.mark.parametrize("target,peers", [("MSFT", ["AAPL", "LLY"]), ("AMD", ["NVDA"]), ("RIVN", []), ("RY.TO", ["TD.TO"])])
def test_pdf_renders(offline, target, peers):
    result = offline(target, peers)
    pdf = render_pdf(result)
    assert pdf[:5] == b"%PDF-" and pdf.rstrip().endswith(b"%%EOF") and len(pdf) > 6000
    assert render_pdf(result, build_plain_report(result))[:5] == b"%PDF-"


def test_pdf_survives_a_sparse_result_and_hostile_text(offline):
    result = offline("CNQ.TO", [])
    result.target.chart = None                                       # no chart
    plain = build_plain_report(result)
    plain.name = 'Evil <script>alert(1)</script> & Co "™" 測試 →'
    plain.what_it_does = None
    plain.report_card, plain.plan_steps, plain.good, plain.watch_out, plain.glossary = [], [], [], [], []
    assert render_pdf(result, plain)[:5] == b"%PDF-"
    assert safe("a < b & c > d") == "a &lt; b &amp; c &gt; d"
    assert "?" in safe("測試") and safe(None) == "" and safe("A → B") == "A to B"


def test_pdf_endpoint(offline, monkeypatch, industries):
    offline("MSFT", ["AAPL"])                                        # installs the fixture-backed patches

    class Provider:
        def screen_industry(self, key, region="us", size=60):
            return industries.get((key, region)) or industries.get((key, "us"))

    monkeypatch.setattr(api.etf, "analyze_etf", lambda symbol, provider, query="", progress=None, mood=None:
                        EtfReport(query=query, symbol=symbol, name=symbol))
    client = TestClient(api.create_app(provider=Provider()))
    response = client.get("/api/report.pdf", params={"q": "MSFT"})
    assert response.status_code == 200 and response.headers["content-type"] == "application/pdf"
    assert re.fullmatch(r'attachment; filename="MSFT-stock-report-\d{4}-\d{2}-\d{2}\.pdf"', response.headers["content-disposition"])
    assert response.content[:5] == b"%PDF-"
    refused = client.get("/api/report.pdf", params={"q": "SPY"})
    assert refused.status_code == 422 and refused.json()["code"] == "not_equity"
    assert client.get("/api/report.pdf").status_code == 422
