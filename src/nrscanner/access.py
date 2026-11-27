"""A passcode for every device except this computer.

The dashboard has no accounts. Opened to other devices (``nrscan serve --host 0.0.0.0``), every request
that does not come straight from this computer needs a cookie, set by typing the passcode once on that
device. Requests passed on by a proxy or tunnel (they carry forwarding headers) count as other devices.

The passcode is kept in ~/.nrscanner/passcode.txt (NRSCANNER_HOME overrides the folder).
`nrscan passcode` shows it; `nrscan passcode --new` replaces it, which signs every device out.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from html import escape
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from nrscanner.trust.ledger import default_home

COOKIE = "nrscan_access"
COOKIE_DAYS = 365
MAX_FAILS = 10                     # wrong tries from one address ...
LOCK_SECONDS = 600                 # ... lock it out for ten minutes
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
FORWARDED = ("x-forwarded-for", "forwarded", "x-real-ip", "cf-connecting-ip", "true-client-ip",
             "tailscale-user-login", "x-forwarded-host")


def passcode_path(home: Optional[Path] = None) -> Path:
    return (home or default_home()) / "passcode.txt"


def load_passcode(home: Optional[Path] = None, *, new: bool = False) -> str:
    """The passcode, created (8 random digits) the first time or when ``new``."""
    path = passcode_path(home)
    if not new:
        try:
            code = path.read_text(encoding="utf-8").strip()
            if code:
                return code
        except FileNotFoundError:
            pass
    code = f"{secrets.randbelow(10**8):08d}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return code


def token(passcode: str) -> str:
    return hashlib.sha256(f"nrscanner-access:{passcode}".encode()).hexdigest()


def is_local(request: Request) -> bool:
    """Straight from this computer: a loopback address and no sign of a proxy in between."""
    host = request.client.host if request.client else ""
    return host in LOOPBACK and not any(name in request.headers for name in FORWARDED)


def _safe_next(value: str) -> str:
    return value if value.startswith("/") and not value.startswith("//") and "\\" not in value else "/"


def _page(message: str = "", status: int = 200, next_path: str = "/") -> HTMLResponse:
    note = f'<p class="msg">{escape(message)}</p>' if message else ""
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>NR Stock Scanner — passcode</title>
<style>
:root {{ color-scheme: light dark; --bg: #f6f7f9; --card: #fff; --ink: #14171c; --muted: #5c6470; --line: #d5d9e0; --accent: #2f6fde; --bad: #c0392b; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg: #0d0e10; --card: #18191c; --ink: #eceef1; --muted: #9aa1ab; --line: #30333a; --accent: #4c8dff; --bad: #ff6b5e; }} }}
body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; background: var(--bg); color: var(--ink);
  font: 16px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; padding: 16px; box-sizing: border-box; }}
form {{ width: 100%; max-width: 360px; background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 24px; display: grid; gap: 12px; }}
h1 {{ font-size: 20px; margin: 0; }} p {{ margin: 0; color: var(--muted); font-size: 14px; }}
input {{ font: 22px/1 ui-monospace, Menlo, monospace; letter-spacing: 0.2em; padding: 12px; border-radius: 8px; border: 1px solid var(--line); background: var(--bg); color: var(--ink); }}
button {{ font: 600 16px/1 inherit; padding: 13px; border: 0; border-radius: 8px; background: var(--accent); color: #fff; cursor: pointer; }}
.msg {{ color: var(--bad); font-weight: 600; }}
</style></head><body>
<form method="post" action="/login">
<h1>NR Stock Scanner</h1>
<p>Enter the passcode to use the scanner on this device. You only need to do this once per device.</p>
{note}
<input name="passcode" type="password" inputmode="numeric" autocomplete="current-password" autofocus required aria-label="Passcode">
<input type="hidden" name="next" value="{escape(next_path)}">
<button type="submit">Open the scanner</button>
<p>The passcode is on the computer running the scanner: run <code>uv run nrscan passcode</code> there.</p>
</form>
<script>var n=document.querySelector('input[name=next]'); if (location.hash) n.value = (n.value || '/') + location.hash;</script>
</body></html>"""
    return HTMLResponse(html, status_code=status, headers={"Cache-Control": "no-store"})


def install(app: FastAPI, passcode: str) -> None:
    """Require ``passcode`` from every device but this one."""
    expected = token(passcode)
    fails: dict[str, list[float]] = {}
    lock = threading.Lock()

    def locked(address: str) -> bool:
        with lock:
            recent = [t for t in fails.get(address, []) if time.time() - t < LOCK_SECONDS]
            fails[address] = recent
            return len(recent) >= MAX_FAILS

    @app.middleware("http")
    async def guard(request: Request, call_next: Any) -> Response:
        path = request.url.path
        if is_local(request) or path in ("/login", "/favicon.ico", "/api/health"):   # the host's health check
            return await call_next(request)
        if hmac.compare_digest(request.cookies.get(COOKIE, ""), expected):
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse({"code": "locked", "query": "", "message": "Enter the scanner's passcode first: reload the page.",
                                 "suggestions": []}, status_code=401)
        return RedirectResponse(f"/login?next={quote(path)}", status_code=303)

    @app.get("/login")
    def login_page(next: str = "/") -> Response:  # noqa: A002 - the query parameter is called next
        return _page(next_path=_safe_next(next))

    @app.post("/login")
    async def login(request: Request) -> Response:
        address = request.client.host if request.client else "?"
        form = parse_qs((await request.body()).decode("utf-8", "replace"))
        next_path = _safe_next((form.get("next") or ["/"])[0])
        if locked(address):
            return _page("Too many wrong tries. Wait ten minutes and try again.", 429, next_path)
        given = (form.get("passcode") or [""])[0].strip().replace(" ", "")
        if not hmac.compare_digest(token(given), expected):
            with lock:
                fails.setdefault(address, []).append(time.time())
                left = MAX_FAILS - len(fails[address])
            return _page(f"That is not the passcode. {max(left, 0)} tries left.", 401, next_path)
        response = RedirectResponse(next_path, status_code=303)
        response.set_cookie(COOKIE, expected, max_age=COOKIE_DAYS * 86400, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https", path="/")
        return response
