"""After-hours / pre-market price: read from Yahoo, shown, and checked against the trade plan."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from nrscanner.data.company import build_profile
from nrscanner.datatypes import CompanyData
from nrscanner.models import Target, TradePlan
from nrscanner.technicals.adapter import extended_hours_notes
from nrscanner.verdict import build_card
from nrscanner.fundamentals import build_facts


def make(info: dict) -> CompanyData:
    base = {"quoteType": "EQUITY", "exchange": "NMS", "currency": "USD", "longName": "Test Co", "currentPrice": 100.0,
            "regularMarketTime": 1_000_000}
    base.update(info)
    return CompanyData(symbol="TEST", as_of=datetime(2026, 11, 16, tzinfo=timezone.utc), profile=build_profile("TEST", base), info=base)


def plan(action="buy_limit_pullback", entry=98.0, stop=94.0, targets=(104.0, 110.0), has_entry=True) -> TradePlan:
    return TradePlan(action=action, action_label="x", setup="s", setup_label="s", has_entry=has_entry, currency="USD",
                     last_price=100.0, entry=entry if has_entry else None, stop=stop if has_entry else None,
                     targets=[Target(label=f"TP{i + 1}", price=p) for i, p in enumerate(targets)] if has_entry else [])


def test_extended_quote_from_recorded_data(company, market):
    amd = company("AMD")
    quote = amd.extended_quote
    assert quote is not None and quote.session == "post" and quote.label == "After hours"
    assert quote.price == pytest.approx(amd.info["postMarketPrice"])
    assert quote.change_pct == pytest.approx(quote.price / amd.price - 1.0) and quote.change_pct < 0
    assert amd.price == pytest.approx(amd.info["regularMarketPrice"]), "price stays the regular-session close"
    assert company("SHOP.TO").extended_quote is None, "Canadian listings have no extended session"
    card = build_card(amd, build_facts(amd, market), market, is_target=True)
    assert card.extended_price == quote.price and card.extended_session == "After hours"
    assert card.extended_change_pct == pytest.approx(quote.change_pct)
    assert card.extended_time and ("PM" in card.extended_time or "AM" in card.extended_time)
    assert build_card(company("SHOP.TO"), build_facts(company("SHOP.TO"), market), market).extended_price is None


def test_extended_quote_rules():
    assert make({}).extended_quote is None
    stale = make({"postMarketPrice": 98.0, "postMarketTime": 999_000})            # older than the regular close
    assert stale.extended_quote is None
    post = make({"postMarketPrice": 97.0, "postMarketTime": 1_010_000})
    assert (post.extended_quote.session, post.extended_quote.price) == ("post", 97.0)
    assert post.extended_quote.change_pct == pytest.approx(-0.03)
    both = make({"postMarketPrice": 97.0, "postMarketTime": 1_010_000, "preMarketPrice": 101.5, "preMarketTime": 1_050_000})
    assert (both.extended_quote.session, both.extended_quote.label) == ("pre", "Pre-market")      # the newest wins
    assert make({"postMarketPrice": 0.0, "postMarketTime": 1_010_000}).extended_quote is None
    assert make({"postMarketPrice": float("nan"), "postMarketTime": 1_010_000}).extended_quote is None


@pytest.mark.parametrize("extended,expected", [
    (93.5, "Do not place this order"),                    # through the stop
    (105.0, "already above the first target"),            # move happened without you
    (97.5, "could fill at the open"),                     # already at the buy price
    (99.6, None),                                         # small move, nothing crossed
    (102.5, "check where the stock opens"),               # +2.5%: called out
])
def test_plan_is_checked_against_the_extended_price(extended, expected):
    company = make({"postMarketPrice": extended, "postMarketTime": 1_010_000})
    notes = extended_hours_notes(company, plan())
    if expected is None:
        assert notes == []
    else:
        assert len(notes) == 1 and expected in notes[0] and "after hours" in notes[0]


def test_extended_notes_for_other_plans():
    moved = make({"preMarketPrice": 96.0, "preMarketTime": 1_010_000})
    wait = extended_hours_notes(moved, plan(has_entry=False))
    assert len(wait) == 1 and "pre-market" in wait[0] and "-4.0%" in wait[0]
    breakout = extended_hours_notes(make({"preMarketPrice": 103.0, "preMarketTime": 1_010_000}),
                                    plan(action="buy_stop_breakout", entry=102.0, stop=97.0, targets=(108.0,)))
    assert "do not chase" in breakout[0]
    assert extended_hours_notes(make({}), plan()) == []
