"""Team Library of the Web server. The operator picks the source in `team-library.enabled` (ACL-3503):

* `local-v1` - a database of this gateway only (ACL-3448);
* `github-v1` - the same shared library the Desktop app reads and writes.
"""
from __future__ import annotations

import json
import os
import sqlite3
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
    """`github-v1` without a usable key: every read and write fails. Edits never turn workspace-local silently."""

    def _fail(self, *_args):
        raise tl.LibraryError("The Team Library key on the Web server is missing or unreadable. "
                              "Ask the administrator to check it.")

    get = put = _fail


def _github(shared: Path):
    # The key comes from the server's shared file only: a workspace's own settings cannot replace it.
    from dotenv import dotenv_values
    from config.token_vault import VaultError, decode_env_value
    try:
        with open(shared, encoding="utf-8-sig") as stream:
            values = dotenv_values(stream=stream, interpolate=False)
        token = decode_env_value((values.get("ACL_LIBRARY_TOKEN") or "").strip())
    except (OSError, UnicodeError, ValueError, VaultError):
        return UnavailableLibrary()
    if not token:
        return UnavailableLibrary()
    return tl.GitHubBackend((values.get("ACL_LIBRARY_REPO") or "").strip() or tl.DEFAULT_REPO, token,
                            (values.get("ACL_LIBRARY_BRANCH") or "").strip() or tl.DEFAULT_BRANCH)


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
