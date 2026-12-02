"""Hosting: the passcode guard and the GitHub backup (offline: a fake GitHub stands in)."""

from __future__ import annotations

import base64
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from nrscanner import access, api, cloudsync
from nrscanner.timing.calls import TimingLedger
from nrscanner.watchlist import WatchStore
from nrscanner.portfolio import PortfolioStore


# ------------------------------------------------------------------------------------------ passcode
class _Provider:
    def __init__(self):
        from nrscanner.data.cache import DiskCache
        self.cache = DiskCache(enabled=False)


def _client(tmp_path, code="12345678"):
    app = api.create_app(provider=_Provider(), timing_ledger=TimingLedger(tmp_path / "t.db"),
                         watch=WatchStore(tmp_path / "w.json"), portfolio=PortfolioStore(tmp_path / "p.json"),
                         access_code=code)
    return TestClient(app, follow_redirects=False)            # TestClient counts as another device


def test_other_devices_need_the_passcode(tmp_path):
    client = _client(tmp_path)
    assert client.get("/api/health").status_code == 200                       # the host's health check stays open
    assert client.get("/api/lists").status_code == 401
    page = client.get("/")
    assert page.status_code == 303 and page.headers["location"].startswith("/login")
    assert "passcode" in client.get("/login").text.lower()
    wrong = client.post("/login", content="passcode=11111111&next=/", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert wrong.status_code == 401 and "9 tries left" in wrong.text
    right = client.post("/login", content="passcode=1234+5678&next=//evil.example", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert right.status_code == 303 and right.headers["location"] == "/"           # no redirect off the site
    assert access.COOKIE in right.cookies
    assert client.get("/api/lists").status_code == 200                             # the cookie now opens it


def test_health_names_the_running_build_on_a_host(tmp_path, monkeypatch):
    assert "build" not in _client(tmp_path).get("/api/health").json()         # on your own computer there is none
    monkeypatch.setenv("RENDER_GIT_COMMIT", "91a551a0c0ffee1234567890")
    assert _client(tmp_path).get("/api/health").json() == {"status": "ok", "version": api.__version__, "build": "91a551a"}


def test_lockout_after_ten_wrong_tries(tmp_path):
    client = _client(tmp_path)
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    for _ in range(access.MAX_FAILS):
        client.post("/login", content="passcode=0&next=/", headers=form)
    locked = client.post("/login", content="passcode=12345678&next=/", headers=form)
    assert locked.status_code == 429 and access.COOKIE not in locked.cookies


def test_proxied_requests_are_not_local():
    class R:
        def __init__(self, host, headers):
            self.client = type("C", (), {"host": host})()
            self.headers = headers
    assert access.is_local(R("127.0.0.1", {}))
    assert not access.is_local(R("127.0.0.1", {"x-forwarded-for": "8.8.8.8"}))   # a tunnel or proxy
    assert not access.is_local(R("192.168.1.20", {}))


def test_passcode_file(tmp_path):
    code = access.load_passcode(tmp_path)
    assert len(code) == 8 and code.isdigit() and access.load_passcode(tmp_path) == code
    replaced = access.load_passcode(tmp_path, new=True)
    assert access.load_passcode(tmp_path) == replaced and len(replaced) == 8
    assert oct(access.passcode_path(tmp_path).stat().st_mode)[-3:] == "600"


def test_without_a_passcode_nothing_changes(tmp_path):
    app = api.create_app(provider=_Provider(), timing_ledger=TimingLedger(tmp_path / "t.db"),
                         watch=WatchStore(tmp_path / "w.json"), portfolio=PortfolioStore(tmp_path / "p.json"))
    assert TestClient(app).get("/api/lists").status_code == 200


# ------------------------------------------------------------------------------------------ GitHub backup
class FakeGitHub:
    """Just enough of the GitHub REST API: refs, repo, contents (get/put with sha checks)."""

    def __init__(self, branch_exists=False, private=True):
        self.private = private
        self.files: dict[str, tuple[bytes, str]] = {}          # path -> (bytes, sha)
        self.branches = {"main": "c0ffee"}
        if branch_exists:
            self.branches["nrscanner-data"] = "c0ffee"
        self.puts = 0
        self.seen_auth = set()

    def __call__(self, method, url, headers, body):
        self.seen_auth.add(headers.get("Authorization"))
        path = url.split("/repos/me/scanner/", 1)[1]
        if path.startswith("git/ref/heads/"):
            name = path.rsplit("/", 1)[1]
            return (200, json.dumps({"object": {"sha": self.branches[name]}}).encode()) if name in self.branches else (404, b"")
        if path == "":
            return 200, json.dumps({"default_branch": "main", "private": self.private}).encode()
        if path == "git/refs" and method == "POST":
            ref = json.loads(body)["ref"].rsplit("/", 1)[1]
            self.branches[ref] = json.loads(body)["sha"]
            return 201, b"{}"
        if path.startswith("contents/"):
            key = path.split("?")[0][len("contents/"):]
            if method == "GET":
                if key not in self.files:
                    return 404, b""
                data, sha = self.files[key]
                if headers["Accept"].endswith("raw+json"):
                    return 200, data
                return 200, json.dumps({"sha": sha, "encoding": "base64", "content": base64.b64encode(data).decode()}).encode()
            if method == "PUT":
                payload = json.loads(body)
                assert payload["branch"] == "nrscanner-data"
                if key in self.files and payload.get("sha") != self.files[key][1]:
                    return 409, b""
                data = base64.b64decode(payload["content"])
                sha = f"s{len(self.files)}{self.puts}"
                self.files[key] = (data, sha)
                self.puts += 1
                return 200, json.dumps({"content": {"sha": sha}}).encode()
        return 404, b""


def test_backup_saves_changed_files_and_restores_them(tmp_path):
    github = FakeGitHub()
    home = tmp_path / "home"
    home.mkdir()
    (home / "portfolio.json").write_text('{"base": "CAD", "trades": []}')
    with sqlite3.connect(home / "ledger.db") as db:
        db.execute("create table calls (symbol text)")
        db.execute("insert into calls values ('AMD')")
    backup = cloudsync.GitHubBackup("me/scanner", "secret-token", home=home, transport=github)
    assert backup.restore() == [] and "nrscanner-data" in github.branches         # branch made from main
    assert backup.sync_once() == 2 and set(github.files) == {"data/portfolio.json", "data/ledger.db"}
    assert backup.sync_once() == 0                                                 # nothing changed
    (home / "portfolio.json").write_text('{"base": "USD", "trades": []}')
    assert backup.sync_once() == 1 and github.files["data/portfolio.json"][0].endswith(b'"trades": []}')
    assert github.seen_auth == {"Bearer secret-token"}

    fresh = tmp_path / "fresh"                                                     # the host woke up with an empty disk
    again = cloudsync.GitHubBackup("me/scanner", "secret-token", home=fresh, transport=github)
    assert sorted(again.restore()) == ["ledger.db", "portfolio.json"]
    assert '"USD"' in (fresh / "portfolio.json").read_text()
    with sqlite3.connect(fresh / "ledger.db") as db:
        assert db.execute("select symbol from calls").fetchall() == [("AMD",)]
    assert again.sync_once() == 0                                                  # restored files are not re-sent


def test_stale_file_id_is_refreshed(tmp_path):
    github = FakeGitHub(branch_exists=True)
    github.files["data/watchlists.json"] = (b"old", "remote-sha")
    home = tmp_path / "home"
    home.mkdir()
    backup = cloudsync.GitHubBackup("me/scanner", "t", home=home, transport=github)
    assert backup.restore() == ["watchlists.json"]
    github.files["data/watchlists.json"] = (b"old", "changed-behind-our-back")
    (home / "watchlists.json").write_text("new")
    assert backup.sync_once() == 1 and github.files["data/watchlists.json"][0] == b"new"
    assert backup.status()["error"] is None and backup.status()["last_saved"]


def test_nothing_is_saved_until_the_backup_has_been_read(tmp_path):
    github = FakeGitHub(branch_exists=True)
    github.files["data/portfolio.json"] = (b'{"base": "CAD", "trades": [1, 2, 3]}', "remote-sha")     # months of history
    up = {"ok": False}

    def flaky(method, url, headers, body):
        return github(method, url, headers, body) if up["ok"] else (503, b"")

    home = tmp_path / "home"
    home.mkdir()
    backup = cloudsync.GitHubBackup("me/scanner", "t", home=home, transport=flaky)
    assert backup.restore() == [] and "Restore failed" in backup.status()["error"]     # GitHub was down when the host woke
    (home / "portfolio.json").write_text('{"base": "CAD", "trades": []}')               # so the app starts empty
    assert backup.sync_once() == 0 and github.puts == 0                                 # and must not replace the history
    up["ok"] = True
    assert backup.sync_once() == 0 and "[1, 2, 3]" in (home / "portfolio.json").read_text()   # read first
    assert backup.status()["error"] is None and backup.status()["restored"] == ["portfolio.json"]
    (home / "portfolio.json").write_text('{"base": "CAD", "trades": [1, 2, 3, 4]}')
    assert backup.sync_once() == 1 and github.files["data/portfolio.json"][0].endswith(b"4]}")


def test_backup_starts_working_once_the_token_is_given_access(tmp_path):
    github = FakeGitHub()                                      # the repository exists; its data branch does not yet
    allowed = {"ok": False}

    def gate(method, url, headers, body):
        return github(method, url, headers, body) if allowed["ok"] else (404, b"")

    home = tmp_path / "home"
    home.mkdir()
    (home / "watchlists.json").write_text("{}")
    backup = cloudsync.GitHubBackup("me/scanner", "t", home=home, transport=gate)
    assert backup.restore() == [] and "HTTP 404" in backup.status()["error"]
    assert backup.sync_once() == 0 and github.puts == 0
    allowed["ok"] = True                                       # fixed on GitHub; the app is not restarted
    assert backup.sync_once() == 1 and "nrscanner-data" in github.branches and "data/watchlists.json" in github.files
    assert backup.status()["error"] is None


def test_a_public_repository_is_never_written_to(tmp_path):
    github = FakeGitHub(private=False)
    home = tmp_path / "home"
    home.mkdir()
    (home / "portfolio.json").write_text('{"base": "CAD", "trades": []}')
    backup = cloudsync.GitHubBackup("me/scanner", "t", home=home, transport=github)
    assert backup.restore() == [] and "nrscanner-data" not in github.branches     # not even the branch
    assert backup.sync_once() == 0 and github.files == {} and github.puts == 0
    assert "public repository" in backup.status()["error"]


def test_backup_errors_are_reported_not_raised(tmp_path):
    def down(method, url, headers, body):
        return 401, b""
    backup = cloudsync.GitHubBackup("me/scanner", "bad", home=tmp_path, transport=down)
    assert backup.restore() == [] and "Restore failed" in backup.status()["error"]


def test_backup_settings_from_environment(monkeypatch):
    monkeypatch.delenv("NRSCANNER_BACKUP_REPO", raising=False)
    assert cloudsync.from_env() is None
    monkeypatch.setenv("NRSCANNER_BACKUP_REPO", "not a repo")
    monkeypatch.setenv("NRSCANNER_BACKUP_TOKEN", "t")
    assert cloudsync.from_env() is None
    monkeypatch.setenv("NRSCANNER_BACKUP_REPO", "me/scanner")
    found = cloudsync.from_env()
    assert found.repo == "me/scanner" and found.branch == "nrscanner-data"


def test_hosted_start_with_backup_saves_once_more_when_stopped(tmp_path, monkeypatch, capsys):
    """The path a cloud host takes: passcode and backup set, then the host stops the app."""
    from nrscanner import cli

    home = tmp_path / "home"
    home.mkdir()
    github = FakeGitHub()
    monkeypatch.setenv("NRSCANNER_HOME", str(home))
    monkeypatch.setenv("NRSCANNER_PASSCODE", "12345678")
    monkeypatch.setattr(cloudsync, "from_env",
                        lambda: cloudsync.GitHubBackup("me/scanner", "t", home=home, transport=github))
    seen = {}

    def run(app, **settings):                                  # stands in for uvicorn: start, one request, stop
        seen.update(settings)
        with TestClient(app) as client:
            assert client.get("/api/health").status_code == 200
            assert client.get("/api/backup").status_code == 401            # still behind the passcode
            (home / "portfolio.json").write_text('{"base": "CAD", "trades": []}')

    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.setattr("nrscanner.data.yahoocheck.report_to_log_soon", lambda: seen.update(yahoo_check=True))
    assert cli._serve("0.0.0.0", 10000, False) == 0
    assert seen["yahoo_check"]                                              # a host's log says what Yahoo allows there
    assert seen["host"] == "0.0.0.0" and seen["port"] == 10000 and seen["proxy_headers"] is True
    assert "data/portfolio.json" in github.files                            # saved on the way down
    assert "passcode 12345678" not in capsys.readouterr().out               # a host's log is not the place for it


# ------------------------------------------------------------------------------------------ Yahoo refusing a cloud host
def test_yahoo_check_says_in_plain_words_what_is_refused():
    from nrscanner.data import yahoocheck

    def fail():
        raise RuntimeError("HTTP 429 Too Many Requests")

    open_only = {name: (lambda: "fine") if name in ("search", "prices", "statements") else fail
                 for name in yahoocheck.PROBES}
    result = yahoocheck.run(probes=open_only)
    assert result["state"] == "refused" and "refuses company details" in result["summary"]
    assert [c["check"] for c in result["checks"] if not c["ok"]] == ["token", "profile", "screener", "options"]
    assert "429" in next(c["detail"] for c in result["checks"] if c["check"] == "token")

    assert yahoocheck.run(probes={name: (lambda: "fine") for name in yahoocheck.PROBES})["state"] == "ok"
    assert yahoocheck.run(probes={name: fail for name in yahoocheck.PROBES})["state"] == "unreachable"


def test_yahoo_check_is_behind_the_passcode(tmp_path, monkeypatch):
    from nrscanner.data import yahoocheck
    monkeypatch.setattr(yahoocheck, "run", lambda fresh=False: {"state": "ok", "summary": "fine", "checks": []})
    client = _client(tmp_path)
    assert client.get("/api/yahoo-check").status_code == 401
    assert client.post("/login", data={"passcode": "12345678"}).status_code == 303
    assert client.get("/api/yahoo-check").json()["state"] == "ok"


class _RefusedYahoo:
    """Yahoo as a refused cloud host sees it: searches answer, no company profile ever does."""

    def __init__(self, refused=True):
        self.refused = refused

    def infos(self, symbols):
        return {symbol: None for symbol in symbols}

    def try_info(self, symbol):
        return None

    def search(self, text, limit=10):
        return [{"symbol": "AMD", "exchange": "NMS", "quote_type": "EQUITY", "name": "Advanced Micro Devices, Inc.",
                 "short_name": "Advanced Micro Devices, Inc.", "score": 1.0}]

    def company_data_refused(self):
        return self.refused

    def screen_query(self, *args, **kwargs):
        raise RuntimeError("HTTP Error 401")


def test_a_refused_host_is_not_blamed_on_the_ticker():
    from nrscanner.errors import ScanFailure
    from nrscanner.peers.resolve import resolve_query

    with pytest.raises(ScanFailure) as refused:
        resolve_query("AMD", _RefusedYahoo())
    assert refused.value.code == "data_unavailable" and "refusing" in refused.value.message
    assert "not listed" not in refused.value.message and refused.value.suggestions[0].symbol == "AMD"

    with pytest.raises(ScanFailure) as unknown:                # Yahoo is fine: the old, specific answer stands
        resolve_query("AMD", _RefusedYahoo(refused=False))
    assert unknown.value.code == "unsupported_market"


def test_a_refused_host_says_so_on_the_screener():
    from nrscanner import screener
    assert "refusing" in screener.run_screen(_RefusedYahoo(), {}).error
    assert "Try again shortly" in screener.run_screen(_RefusedYahoo(refused=False), {}).error
