"""Team Library of the Web server. The operator picks the source in `team-library.enabled` (ACL-3503):

* `local-v1` - a database of this gateway only (ACL-3448);
* `github-v1` - the same shared library the Desktop app reads and writes. The key comes from ACL Hub, as in the app.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from contextlib import closing, contextmanager
from pathlib import Path

from src.analysis_agent import team_library as tl


def _selected() -> tuple[str, Path]:
    """Only the protected Web root selects the library. No caller-supplied path or Desktop fallback."""
    shared = Path(os.environ.get("ACL_SHARED_ENV", ""))
    if not shared.is_absolute() or not shared.is_file():
        return "", shared
    try:
        return shared.with_name("team-library.enabled").read_text(encoding="utf-8-sig").strip(), shared
    except (OSError, UnicodeError):
        return "", shared


def storage_path() -> Path | None:
    mode, shared = _selected()
    return shared.with_name("team-library.sqlite3") if mode == "local-v1" else None


class UnavailableLibrary:
    """`github-v1` with an unreadable server key: every read and write fails. Edits never turn workspace-local silently."""

    def _fail(self, *_args):
        raise tl.LibraryError("The Team Library key on the Web server is unreadable. "
                              "Ask the administrator to check it.")

    get = put = _fail


_TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_\-]{20,255}")
_REPO_SHAPE = re.compile(r"[A-Za-z0-9_.\-]{1,100}/[A-Za-z0-9_.\-]{1,100}")
_REJECTED = (401, 403, 404)  # GitHub: the key is revoked, limited, or cannot see the repository
_lock = threading.Lock()
_access: dict[tuple[str, str], tuple[str, str]] = {}  # (hub, user) -> (repo, token); memory of this process only


def _ask_hub(hub: str) -> tuple[str, str]:
    """(repo, token) for the signed-in employee. Errors never carry the answer or a key."""
    from src.web import user_accounts as ua
    key = ua.load_key()
    if not key:
        raise tl.LibraryError("ACL Hub did not confirm your sign-in for the Team Library. Reload the page.")
    try:
        status, _headers, data = ua._urllib_http("GET", hub + "/v1/library-access", {
            "Authorization": f"Bearer {key}", "User-Agent": "acl-web"}, None)
    except Exception:  # noqa: BLE001 - network, TLS or a broken answer
        raise tl.LibraryError("ACL Hub is unreachable, so the Team Library cannot be opened. Try again.") from None
    if status == 401:
        raise tl.LibraryError("ACL Hub did not confirm your sign-in for the Team Library. Reload the page.")
    if status == 403:
        raise tl.LibraryError("ACL Hub does not allow this user to open the Team Library. Ask the administrator.")
    if status == 503:
        raise tl.LibraryError("The Team Library key is not set in ACL Hub. Ask the administrator to add it.")
    repo, token = (data.get("repo"), data.get("token")) if status == 200 and isinstance(data, dict) else (None, None)
    if not (isinstance(repo, str) and isinstance(token, str)
            and _REPO_SHAPE.fullmatch(repo) and _TOKEN_SHAPE.fullmatch(token)):
        raise tl.LibraryError("ACL Hub returned an unusable Team Library key. Ask the administrator to check it.")
    return repo, token


class HubLibrary:
    """Shared library with the key of ACL Hub. The Hub is asked on first use and again only when GitHub refuses the key."""

    def __init__(self, hub: str, user: str, branch: str):
        self.hub, self.user, self.branch = hub, user, branch

    def _access(self, refused: tuple[str, str] | None = None) -> tuple[str, str]:
        with _lock:
            known = _access.get((self.hub, self.user))
            if known is None or known == refused:
                known = _access[self.hub, self.user] = _ask_hub(self.hub)
            return known

    def _call(self, method: str, *args):
        access = self._access()
        try:
            return getattr(tl.GitHubBackend(*access, self.branch), method)(*args)
        except tl.LibraryError as exc:
            if getattr(exc, "status", None) not in _REJECTED:
                raise
            try:
                fresh = self._access(refused=access)
            except tl.LibraryError:
                raise exc from None
            if fresh == access:
                raise
        return getattr(tl.GitHubBackend(*fresh, self.branch), method)(*args)  # a refused call changed nothing

    def get(self, path: str) -> tl.Remote:
        return self._call("get", path)

    def put(self, path: str, text: str, sha: str | None, message: str) -> str:
        return self._call("put", path, text, sha, message)


def _github(shared: Path):
    # Server settings only: a workspace's own settings cannot replace the key, the repository or the branch.
    from dotenv import dotenv_values
    from config.token_vault import VaultError, decode_env_value
    from src.web.user_accounts import hub_url
    try:
        with open(shared, encoding="utf-8-sig") as stream:
            values = dotenv_values(stream=stream, interpolate=False)
        token = decode_env_value((values.get("ACL_LIBRARY_TOKEN") or "").strip())
    except (OSError, UnicodeError, ValueError, VaultError):
        return UnavailableLibrary()
    branch = (values.get("ACL_LIBRARY_BRANCH") or "").strip() or tl.DEFAULT_BRANCH
    if token:  # a key in the server file wins over the Hub
        return tl.GitHubBackend((values.get("ACL_LIBRARY_REPO") or "").strip() or tl.DEFAULT_REPO, token, branch)
    return HubLibrary(hub_url(), os.environ.get("ACL_WEB_USER", "").strip().lower(), branch)


def web_backend():
    mode, shared = _selected()
    if mode == "local-v1":
        return WebLibrary(shared.with_name("team-library.sqlite3"))
    return _github(shared) if mode == "github-v1" else None


class WebLibrary:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _database(self):
        try:
            if self.path.is_symlink() or self.path != storage_path():
                raise tl.LibraryError("Check the server Team Library configuration.")
            with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS documents (
                    name TEXT PRIMARY KEY, content TEXT NOT NULL, revision INTEGER NOT NULL,
                    updated_by TEXT NOT NULL, updated_at TEXT NOT NULL)""")
                yield db
        except (sqlite3.Error, OSError):
            raise tl.LibraryError("Server Team Library unavailable. Ask the administrator to check storage.") from None

    def get(self, path: str) -> tl.Remote:
        kind = next(key for key, value in tl.FILES.items() if value[0] == path)
        with self._database() as db:
            row = db.execute("SELECT content, revision FROM documents WHERE name=?", (path,)).fetchone()
        if row is None:
            return tl.Remote(json.dumps(tl.empty(kind)), None)
        return tl.Remote(row[0], str(row[1]))

    def put(self, path: str, text: str, sha: str | None, message: str) -> str:
        user = os.environ.get("ACL_WEB_USER", "").strip()
        if not user:
            raise tl.LibraryError("A named Web workspace is required.")
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM documents WHERE name=?", (path,)).fetchone()
            if (str(row[0]) if row else None) != sha:
                raise tl.Conflict()
            revision = row[0] + 1 if row else 1
            db.execute("INSERT OR REPLACE INTO documents VALUES (?, ?, ?, ?, ?)",
                       (path, text, revision, user, tl.now()))
        return str(revision)
