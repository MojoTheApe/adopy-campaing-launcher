"""Opt-in transactional Team Library for named children on a single Web gateway."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from src.analysis_agent import team_library as tl


def storage_path() -> Path | None:
    """Only the protected Web root selects storage. No caller-supplied path or Desktop fallback."""
    shared = Path(os.environ.get("ACL_SHARED_ENV", ""))
    if not shared.is_absolute() or not shared.is_file():
        return None
    marker = shared.with_name("team-library.enabled")
    try:
        if marker.read_text(encoding="utf-8-sig").strip() != "local-v1":
            return None
    except (OSError, UnicodeError):
        return None
    return shared.with_name("team-library.sqlite3")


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
