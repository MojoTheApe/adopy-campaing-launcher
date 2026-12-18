"""Versioned BI mapping managed in the Web gateway's shared directory.

The owner supplies explicit, verified BI-code/Hub-email/label bindings. The
file is read-only to this application and is never distributed in a checkout.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from config import paths

FILE_NAME = "web_bi_mapping.json"


@dataclass(frozen=True)
class Mapping:
    revision: str
    names: dict[str, str]
    emails: dict[str, str]


def _path() -> Path | None:
    shared = os.environ.get("ACL_SHARED_ENV", "").strip()
    if not paths.is_web_child() or not shared:
        return None
    return Path(shared).parent / FILE_NAME


@dataclass(frozen=True)
class _Snapshot:
    data: bytes | None
    key: str | None
    error: OSError | None = None


_PINNED: ContextVar[_Snapshot | None] = ContextVar("web_bi_snapshot", default=None)


def _snapshot() -> _Snapshot:
    pinned = _PINNED.get()
    if pinned is not None:
        return pinned
    target = _path()
    if target is None:
        return _Snapshot(None, None)
    try:
        data = target.read_bytes()
    except FileNotFoundError:
        return _Snapshot(None, "missing")
    except OSError as exc:
        return _Snapshot(None, "unavailable", exc)
    return _Snapshot(data, hashlib.sha256(data).hexdigest())


@contextmanager
def pinned():
    """Bind a report's cache key and map consumers to the same file bytes."""
    token = _PINNED.set(_snapshot())
    try:
        yield
    finally:
        _PINNED.reset(token)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate BI mapping field")
        result[key] = value
    return result


def load() -> Mapping | None:
    """Read the whole current version; absent file means legacy compatibility.

    A configured but unusable file raises. In that case no caller may fall back
    to an old local assignment or publish guessed reporting relationships.
    """
    snapshot = _snapshot()
    if snapshot.error is not None:
        raise snapshot.error
    if snapshot.data is None:
        return None
    document = json.loads(snapshot.data.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    if (not isinstance(document, dict) or type(document.get("schema_version")) is not int
            or document["schema_version"] != 1):
        raise ValueError("Unsupported BI mapping schema")
    revision = document.get("revision")
    rows = document.get("mappings")
    if not isinstance(revision, str) or not revision.strip() or not isinstance(rows, list):
        raise ValueError("Invalid BI mapping version")
    names: dict[str, str] = {}
    emails: dict[str, str] = {}
    labels: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid BI mapping row")
        code, email, label = row.get("cm_id"), row.get("email"), row.get("name")
        if not all(isinstance(value, str) for value in (code, email, label)):
            raise ValueError("Invalid BI mapping fields")
        code, email, label = code.strip(), email.strip().lower(), label.strip()
        if not re.fullmatch(r"[0-9]{1,8}", code) or not re.fullmatch(r"[^\s@]+@[^\s@]+", email) or not label:
            raise ValueError("Invalid BI mapping binding")
        if code in names or email in emails or label.casefold() in labels:
            raise ValueError("Duplicate BI mapping binding")
        names[code] = label
        emails[email] = code
        labels.add(label.casefold())
    return Mapping(revision, names, emails)


def cache_key() -> str | None:
    """Invalidate Web report caches when file content changes, even same revision."""
    return _snapshot().key
