"""What Yahoo Finance will and will not give the computer this runs on.

Before Yahoo serves company profiles, its screener or option prices it hands out an access token. It refuses
that token to many cloud hosting services while still answering searches and price history, so a hosted
scanner can find a company and then be told nothing about it. ``run()`` asks for each kind of data once and
says in plain words which of them the scanner can use here. ``GET /api/yahoo-check`` shows the result, and a
hosted copy writes it to its log when it starts.
"""

from __future__ import annotations

import logging
import platform
import threading
import time
from typing import Any, Callable, Optional

log = logging.getLogger("nrscanner.yahoo")

SYMBOL = "AAPL"                     # a company Yahoo always has
KEEP_SECONDS = 120.0                # a repeated request inside two minutes gets the same answer
REFUSED_HELP = ("Yahoo does this to many cloud hosting services, and it is decided by the host's network "
                "address, not by anything in the scanner. The scanner on your own computer is not affected.")

# name, what it is in plain words, whether Yahoo wants its access token for it
CHECKS: tuple[tuple[str, str, bool], ...] = (
    ("search", "Finding a company by name or ticker", False),
    ("prices", "Price history (charts, technicals, swings)", False),
    ("statements", "Financial statements", False),
    ("token", "Yahoo's access token", False),
    ("profile", "Company profile and live quote (every scan starts here)", True),
    ("screener", "The screener and competitor lists", True),
    ("options", "Option prices", True),
)

_lock = threading.Lock()
_last: dict[str, Any] = {"at": 0.0, "result": None}


def _short(value: Any, limit: int = 160) -> str:
    return " ".join(str(value).split())[:limit]


def _probe_search() -> str:
    import yfinance as yf
    quotes = yf.Search("apple", max_results=5, news_count=0).quotes or []
    if not quotes:
        raise RuntimeError("no results")
    return f"{len(quotes)} results"


def _probe_prices() -> str:
    import yfinance as yf
    frame = yf.Ticker(SYMBOL).history(period="5d", interval="1d")
    if frame is None or frame.empty:
        raise RuntimeError("no price bars came back")
    return f"{len(frame)} daily bars"


def _probe_statements() -> str:
    import yfinance as yf
    frame = yf.Ticker(SYMBOL).income_stmt
    if frame is None or frame.empty:
        raise RuntimeError("no statement came back")
    return f"{frame.shape[1]} years of income statements"


def _probe_token() -> str:
    """Ask both of Yahoo's addresses for the token directly, to see its own answer."""
    from yfinance.data import YfData
    session = YfData()._session
    try:
        session.get("https://fc.yahoo.com", timeout=20, allow_redirects=True)
    except Exception as exc:  # noqa: BLE001 - the cookie address is often unreachable; the token request decides
        log.debug("cookie request failed: %s", exc)
    answers, good = [], False
    for host in ("query1", "query2"):
        response = session.get(f"https://{host}.finance.yahoo.com/v1/test/getcrumb", timeout=20, allow_redirects=True)
        text = response.text or ""
        ok = response.status_code == 200 and 0 < len(text) < 40 and "<" not in text
        good = good or ok
        answers.append(f"{host}: HTTP {response.status_code}" + ("" if ok else f" “{_short(text, 60)}”"))
    if not good:
        raise RuntimeError("refused — " + "; ".join(answers))
    return "; ".join(answers)


def _probe_profile() -> str:
    import yfinance as yf
    info = yf.Ticker(SYMBOL).info
    if not isinstance(info, dict) or not info.get("quoteType") or info.get("regularMarketPrice") is None:
        raise RuntimeError(f"an empty profile came back ({len(info) if isinstance(info, dict) else 0} fields)")
    return f"{len(info)} fields"


def _probe_screener() -> str:
    import yfinance as yf
    query = yf.EquityQuery("and", [yf.EquityQuery("eq", ["region", "us"]),
                                   yf.EquityQuery("gt", ["intradaymarketcap", 500e9])])
    result = yf.screen(query, size=5)
    quotes = (result or {}).get("quotes") or []
    if not quotes:
        raise RuntimeError("no companies came back")
    return f"{len(quotes)} companies"


def _probe_options() -> str:
    import yfinance as yf
    dates = yf.Ticker(SYMBOL).options
    if not dates:
        raise RuntimeError("no expiry dates came back")
    return f"{len(dates)} expiry dates"


PROBES: dict[str, Callable[[], str]] = {
    "search": _probe_search, "prices": _probe_prices, "statements": _probe_statements, "token": _probe_token,
    "profile": _probe_profile, "screener": _probe_screener, "options": _probe_options,
}


def verdict(ok: dict[str, bool]) -> tuple[str, str]:
    """(state, one plain sentence) from which checks passed. state: ok | refused | partial | unreachable."""
    open_data = [ok.get(name, False) for name, _, needs_token in CHECKS if not needs_token and name != "token"]
    gated = [ok.get(name, False) for name, _, needs_token in CHECKS if needs_token]
    if all(open_data) and all(gated):
        return "ok", "Yahoo Finance gives this computer everything the scanner needs."
    if not any(open_data) and not any(gated):
        return "unreachable", "Yahoo Finance did not answer anything from this computer. Check its internet connection."
    if any(open_data) and not ok.get("profile", False):
        return "refused", ("Yahoo Finance answers searches and prices here but refuses company details, so scans, "
                           "the screener, watchlists and the portfolio cannot work on this computer. " + REFUSED_HELP)
    return "partial", "Yahoo Finance answered some requests and not others. It may be limiting this computer for a while."


def run(*, fresh: bool = False, probes: Optional[dict[str, Callable[[], str]]] = None) -> dict[str, Any]:
    """Ask Yahoo for each kind of data once. Never raises."""
    with _lock:
        if probes is None and not fresh and _last["result"] is not None and time.time() - _last["at"] < KEEP_SECONDS:
            return _last["result"]
        table = probes or PROBES
        checks, passed = [], {}
        for name, label, needs_token in CHECKS:
            started = time.time()
            try:
                detail, good = table[name](), True
            except Exception as exc:  # noqa: BLE001 - a failed check is the finding
                detail, good = f"{type(exc).__name__}: {_short(exc)}", False
            passed[name] = good
            checks.append({"check": name, "what": label, "needs_token": needs_token, "ok": good, "detail": detail,
                           "seconds": round(time.time() - started, 1)})
        state, sentence = verdict(passed)
        result = {"state": state, "summary": sentence, "checks": checks, "library": _library(),
                  "checked_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())}
        if probes is None:
            _last.update(at=time.time(), result=result)
        return result


def _library() -> dict[str, str]:
    out = {"python": platform.python_version()}
    try:
        import yfinance
        from yfinance.data import YfData
        out["yfinance"] = yfinance.__version__
        out["session"] = type(YfData()._session).__module__.split(".")[0]
    except Exception as exc:  # noqa: BLE001
        out["error"] = _short(exc)
    return out


def report_to_log_soon(delay: float = 5.0) -> None:
    """Run the check in the background shortly after start, so it never holds up the server."""
    timer = threading.Timer(delay, lambda: log_report(run()))
    timer.daemon = True
    timer.start()


def log_report(result: dict[str, Any]) -> None:
    """Write the result where a host's log shows it."""
    log.warning("Yahoo check: %s", result["summary"])
    for check in result["checks"]:
        log.warning("Yahoo check:   %-10s %-7s %s", check["check"], "ok" if check["ok"] else "FAILED", check["detail"])
