"""Back up your saved data to a branch of your own private GitHub repository, and restore it on start.

Free hosts wipe their disk whenever the app sleeps or restarts. With these set on the host (never in code):

    NRSCANNER_BACKUP_REPO     owner/name of your private repository
    NRSCANNER_BACKUP_TOKEN    a fine-grained GitHub token with "Contents: Read and write" on that repository only
    NRSCANNER_BACKUP_BRANCH   optional, default "nrscanner-data"

the app restores the track record, timing calls, paper swing trades, watchlists and portfolio when it starts, saves whichever
changed every 30 seconds, and saves once more when the host stops it. The files live in data/ on that branch,
which is kept apart from the code. Nothing is saved until the restore has succeeded (it is tried again every
30 seconds), so a failed restore can never replace your saved history with an empty one. The repository must be private: the files include your portfolio, so a
repository anyone can read is refused and nothing is saved there.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from nrscanner.trust.ledger import default_home

log = logging.getLogger("nrscanner.backup")

API = "https://api.github.com"
FILES = ("ledger.db", "timing.db", "swings.db", "watchlists.json", "portfolio.json")
FOLDER = "data"
INTERVAL = 30.0
DEFAULT_BRANCH = "nrscanner-data"
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

# transport(method, url, headers, body) -> (status, response bytes); swapped out in tests
Transport = Callable[[str, str, dict[str, str], Optional[bytes]], tuple[int, bytes]]


def _urllib(method: str, url: str, headers: dict[str, str], body: Optional[bytes]) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() if exc.fp else b""


def from_env() -> Optional["GitHubBackup"]:
    repo = os.environ.get("NRSCANNER_BACKUP_REPO", "").strip()
    token = os.environ.get("NRSCANNER_BACKUP_TOKEN", "").strip()
    if not repo or not token:
        return None
    if not _REPO_RE.match(repo):
        log.error("NRSCANNER_BACKUP_REPO must look like owner/name; backup is off")
        return None
    return GitHubBackup(repo, token, os.environ.get("NRSCANNER_BACKUP_BRANCH", "").strip() or DEFAULT_BRANCH)


def snapshot(path: Path) -> Optional[bytes]:
    """The file's bytes; a SQLite database is copied through SQLite so a write in progress is not torn."""
    if not path.exists():
        return None
    if path.suffix == ".db":
        source = sqlite3.connect(path)
        try:
            with tempfile.TemporaryDirectory() as folder:
                copy = sqlite3.connect(Path(folder) / "copy.db")
                source.backup(copy)
                copy.close()
                return (Path(folder) / "copy.db").read_bytes()
        finally:
            source.close()
    return path.read_bytes()


class GitHubBackup:
    def __init__(self, repo: str, token: str, branch: str = DEFAULT_BRANCH, *, home: Optional[Path] = None,
                 transport: Optional[Transport] = None, files: tuple[str, ...] = FILES):
        self.repo, self.branch, self.files = repo, branch, files
        self._token = token
        self.home = Path(home) if home else default_home()
        self._send = transport or _urllib
        self.shas: dict[str, str] = {}          # GitHub's id of each saved file (needed to replace it)
        self.saved: dict[str, str] = {}         # sha256 of what was last saved, to skip unchanged files
        self.last_saved: Optional[str] = None
        self.last_error: Optional[str] = None
        self.restored: list[str] = []
        self.private: Optional[bool] = None     # None until GitHub has been asked
        self.ready = False                      # True once a restore has succeeded; nothing is saved before that
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---------------------------------------------------------------------------------------- plumbing
    def _call(self, method: str, path: str, body: Optional[dict[str, Any]] = None, raw: bool = False) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {self._token}", "User-Agent": "nrscanner-backup",
                   "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        status, payload = self._send(method, f"{API}/repos/{self.repo}/{path}", headers, data)
        if raw:
            return status, payload
        try:
            return status, json.loads(payload) if payload else None
        except ValueError:
            return status, None

    def _path(self, name: str) -> str:
        return f"contents/{FOLDER}/{name}"

    def require_private(self) -> None:
        """The saved files include your portfolio: refuse a repository that anyone can read."""
        if self.private is None:
            status, repo = self._call("GET", "")
            if status != 200 or not isinstance(repo, dict):
                raise RuntimeError(f"GitHub did not let the token read {self.repo} (HTTP {status}). Check the repository "
                                   "name and that the token has access to it.")
            self.private = repo.get("private") is True
        if not self.private:
            raise RuntimeError(f"{self.repo} is a public repository, so nothing is saved there: anyone could read your "
                               "portfolio and track record. Set NRSCANNER_BACKUP_REPO to a private repository.")

    def _failed(self, message: str) -> None:
        if message != self.last_error:          # logged once per problem, not every 30 seconds
            log.error("%s", message)
        self.last_error = message

    def ensure_branch(self) -> None:
        status, _ = self._call("GET", f"git/ref/heads/{self.branch}")
        if status == 200:
            return
        status, repo = self._call("GET", "")
        if status != 200 or not isinstance(repo, dict):
            raise RuntimeError(f"GitHub did not let the token read {self.repo} (HTTP {status}). Check the repository "
                               "name and that the token has access to it.")
        status, ref = self._call("GET", f"git/ref/heads/{repo.get('default_branch') or 'main'}")
        if status != 200 or not isinstance(ref, dict):
            raise RuntimeError(f"{self.repo} has no commits yet: push the code first (HTTP {status}).")
        status, _ = self._call("POST", "git/refs", {"ref": f"refs/heads/{self.branch}", "sha": ref["object"]["sha"]})
        if status not in (200, 201, 422):          # 422: created meanwhile
            raise RuntimeError(f"Could not create the {self.branch} branch (HTTP {status}). The token needs "
                               "Contents: Read and write.")

    # ---------------------------------------------------------------------------------------- restore
    def restore(self) -> list[str]:
        """Copy every saved file from GitHub into the data folder. Returns the names restored."""
        restored: list[str] = []
        try:
            self.require_private()
            self.ensure_branch()
            self.home.mkdir(parents=True, exist_ok=True)
            for name in self.files:
                status, meta = self._call("GET", f"{self._path(name)}?ref={self.branch}")
                if status == 404 or not isinstance(meta, dict):
                    continue
                if status != 200:
                    raise RuntimeError(f"GitHub answered HTTP {status} for {name}")
                content = meta.get("content") if meta.get("encoding") == "base64" else None
                data = base64.b64decode(content) if content else self._call("GET", f"{self._path(name)}?ref={self.branch}", raw=True)[1]
                target = self.home / name
                tmp = target.with_suffix(target.suffix + ".restore")
                tmp.write_bytes(data)
                os.replace(tmp, target)
                self.shas[name] = meta["sha"]
                self.saved[name] = hashlib.sha256(data).hexdigest()
                restored.append(name)
            self.restored, self.ready, self.last_error = restored, True, None
        except Exception as exc:  # noqa: BLE001 - the app still starts; status shows what went wrong
            self._failed(f"Restore failed: {exc}")
        return self.restored

    # ---------------------------------------------------------------------------------------- save
    def _put(self, name: str, data: bytes) -> bool:
        body = {"message": f"Back up {name}", "content": base64.b64encode(data).decode(), "branch": self.branch}
        if name in self.shas:
            body["sha"] = self.shas[name]
        status, out = self._call("PUT", self._path(name), body)
        if status in (409, 422):                   # our copy of its id is stale: fetch it and try once more
            st, meta = self._call("GET", f"{self._path(name)}?ref={self.branch}")
            if st == 200 and isinstance(meta, dict):
                body["sha"] = meta["sha"]
            else:
                body.pop("sha", None)
            status, out = self._call("PUT", self._path(name), body)
        if status in (200, 201) and isinstance(out, dict):
            self.shas[name] = out["content"]["sha"]
            return True
        raise RuntimeError(f"saving {name} failed (HTTP {status})")

    def sync_once(self) -> int:
        """Save every file that changed since it was last saved. Returns how many were saved."""
        count = 0
        with self._lock:
            if not self.ready:                     # the saved copy has not been read yet: read it before writing over it
                self.restore()
                if not self.ready:
                    return 0
            try:
                for name in self.files:
                    data = snapshot(self.home / name)
                    if data is None:
                        continue
                    digest = hashlib.sha256(data).hexdigest()
                    if self.saved.get(name) == digest:
                        continue
                    self._put(name, data)
                    self.saved[name] = digest
                    count += 1
                self.last_saved = datetime.now(timezone.utc).isoformat(timespec="seconds")
                self.last_error = None
            except Exception as exc:  # noqa: BLE001
                self._failed(f"Backup failed: {exc}")
        return count

    def start(self) -> None:
        def loop() -> None:
            while not self._stop.wait(INTERVAL) and self.private is not False:   # a public repository: stop trying
                self.sync_once()
        self._thread = threading.Thread(target=loop, name="github-backup", daemon=True)
        self._thread.start()

    def flush(self) -> None:
        """Final save when the host stops the app."""
        self._stop.set()
        self.sync_once()

    def status(self) -> dict[str, Any]:
        return {"enabled": True, "repo": self.repo, "branch": self.branch, "restored": self.restored,
                "last_saved": self.last_saved, "error": self.last_error,
                "files": {name: (self.home / name).exists() for name in self.files}}
