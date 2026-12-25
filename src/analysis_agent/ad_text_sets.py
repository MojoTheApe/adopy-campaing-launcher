"""Saved text sets for Type mode (ACL-3115).

A set is what a buyer typed for one ad in Type mode — up to five primary texts,
headlines and descriptions — saved under one name. It lives in the team library
as its own kind, ``ad_text_sets`` (file ``ad_text_sets.json``), next to the ad
text library but separate from it: its own file, validation and lock, so a
broken set never touches ad texts, targets or forms.

Built like ``ad_text_registry``: with a library token every change goes to the
team library at once and this machine keeps a read copy; without a token the
file on this machine is the library, and Connect uploads it.

Unlike the ad text registry, records are kept as they are: unknown fields of a
record or of the file are never dropped (a later build may add tags), so an
older build writing next to a newer one loses nothing.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from config import paths
from src.analysis_agent import team_library
from src.analysis_agent.ad_text_registry import normalise_one, tidy
from src.fb_api.write_policy import ASSET_FEED_TEXT_MAX

KIND = "ad_text_sets"
KEY = "sets"
MAX_ITEMS = 5
MAX_NAME = 100

#: field → (label in messages, limit key in write_policy, plural for the count message)
_LISTS = {
    "bodies": ("Primary text", "bodies", "primary texts"),
    "headlines": ("Headline", "titles", "headlines"),
    "descriptions": ("Description", "descriptions", "descriptions"),
}


class TextSetError(RuntimeError):
    """Something the person can fix: a name, a limit, a duplicate, the connection."""


def _store() -> Path:
    return Path(paths.get_local_config_dir()) / "ad_text_sets.json"


def fingerprint(bodies, headlines, descriptions) -> str:
    """Same texts in the same order, ignoring letter case and extra spaces."""
    return json.dumps([[tidy(x).casefold() for x in lst] for lst in (bodies, headlines, descriptions)],
                      ensure_ascii=False)


def _mark(rec: dict) -> str:
    return fingerprint(rec.get("bodies") or [], rec.get("headlines") or [], rec.get("descriptions") or [])


_lock = threading.RLock()


@contextmanager
def _transaction():
    with _lock:
        with paths.machine_file_lock(_store().with_suffix(".lock")):
            yield


def _empty() -> dict:
    return {"version": 1, KEY: {}, "deleted": {}}


def _load_raw() -> dict:
    p = _store()
    if not p.exists():
        return _empty()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get(KEY), dict):
            raise ValueError("unsupported format")
        if not isinstance(data.setdefault("deleted", {}), dict):
            raise ValueError("invalid deleted section")
        team_library.validate(KIND, data)
        return data
    except Exception as exc:
        raise TextSetError(
            "The text set library on this machine could not be read. The file was left as it is; "
            "restore it from a backup."
        ) from exc


def _save_raw(data: dict) -> None:
    p = _store()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=p.parent,
                                         prefix=p.name, suffix=".tmp", delete=False) as f:
            tmp = Path(f.name)
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        paths._replace_when_free(tmp, p)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _clean_lists(bodies, headlines, descriptions) -> dict:
    out = {}
    for field, raw in (("bodies", bodies), ("headlines", headlines), ("descriptions", descriptions)):
        if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
            raise TextSetError("Primary texts, headlines and descriptions must be lists of text.")
        label, limit_key, plural = _LISTS[field]
        if any(ord(c) < 32 and c != "\n" for x in raw for c in x):
            raise TextSetError("Remove control characters from the text fields.")
        items = [t for t in (tidy(x) for x in raw) if t]
        if len(items) > MAX_ITEMS:
            raise TextSetError(f"A set can hold at most {MAX_ITEMS} {plural}.")
        limit = ASSET_FEED_TEXT_MAX[limit_key]
        for i, t in enumerate(items, 1):
            if len(t) > limit:
                raise TextSetError(f"{label} {i} is longer than {limit} characters.")
        out[field] = items
    if not out["bodies"] and not out["headlines"]:
        raise TextSetError("Type a primary text or a headline first — an empty set cannot be saved.")
    return out


def _clean_name(name) -> str:
    if not isinstance(name, str):
        raise TextSetError("The set needs a name.")
    if any(ord(c) < 32 and c != "\n" for c in name):
        raise TextSetError("Remove control characters from the text fields.")
    if "\n" in name.strip():
        raise TextSetError("The set name must be a single line.")
    clean = tidy(name)
    if not clean:
        raise TextSetError("The set needs a name. Fill in the Text name.")
    if len(clean) > MAX_NAME:
        raise TextSetError(f"The set name can be at most {MAX_NAME} characters.")
    return clean


def _find(data: dict, name: str):
    key = normalise_one(name)
    return next((k for k in data[KEY] if normalise_one(k) == key), None)


def _conflict(data: dict, name: str, lists: dict) -> str | None:
    """Raise for a clash; return the existing key when the very same set is already there (D1)."""
    mark = fingerprint(lists["bodies"], lists["headlines"], lists["descriptions"])
    same_name = _find(data, name)
    if same_name is not None:
        if _mark(data[KEY][same_name]) == mark:
            return same_name
        raise TextSetError(f"The name “{same_name}” is already taken by another set. Change the Text name.")
    for key, rec in data[KEY].items():
        if _mark(rec) == mark:
            raise TextSetError(f"This set already exists as “{key}”.")
    return None


def _forget_deleted(data: dict, name: str) -> None:
    for key in [k for k in data["deleted"] if normalise_one(k) == normalise_one(name)]:
        del data["deleted"][key]


def _public(rec: dict) -> dict:
    return {k: copy.deepcopy(rec.get(k, [] if k in _LISTS else ""))
            for k in ("name", *_LISTS, "added_by", "added_at")}


def _keep_damaged(path: Path) -> None:
    """An unreadable local file is copied aside before the team copy replaces it (never lost silently)."""
    try:
        _load_raw()
        return
    except TextSetError:
        pass
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target, n = path.with_name(f"{path.stem}.damaged-{stamp}.json"), 1
    while target.exists():
        n += 1
        target = path.with_name(f"{path.stem}.damaged-{stamp}-{n}.json")
    shutil.copyfile(path, target)


def _apply_library(lib: dict) -> None:
    """A fresh team library version becomes this machine's read copy, unknown fields included."""
    with _transaction():
        path = _store()
        if path.exists():
            _keep_damaged(path)
        team_library.preserve_local_copy(path)
        _save_raw(lib)


team_library.on_update(KIND, _apply_library, lambda: _load_raw().get("library_synced_at", ""))


def _mutate(change, message: str, what: str = "saved", nothing: str = "Nothing was saved."):
    """Apply `change`; a failure says what did not happen (`what`, `nothing`), never a bare 500."""
    if team_library.configured():
        try:
            return team_library.transact(KIND, change, message)[1]
        except TextSetError:
            raise
        except team_library.WriteUncertain as exc:
            raise TextSetError(str(exc)) from exc
        except team_library.LibraryError as exc:
            raise TextSetError(f"{exc} {nothing}") from exc
        except ValueError as exc:  # validate() after the change: never a bare 500
            raise TextSetError(f"The text set could not be {what}: {exc}. {nothing}") from exc
    with _transaction():
        data = _load_raw()
        result = change(data)
        try:
            team_library.validate(KIND, data)
        except ValueError as exc:
            raise TextSetError(f"The text set could not be {what}: {exc}. {nothing}") from exc
        _save_raw(data)
        return result


def scope() -> str:
    return "team" if team_library.configured() else "local"


def list_sets() -> list[dict]:
    with _transaction():
        data = _load_raw()
    return sorted((_public(r) for r in data[KEY].values()), key=lambda r: normalise_one(r["name"]))


def add(name, bodies, headlines, descriptions) -> tuple[dict, bool]:
    """Save a set. The same name with the same texts is already saved: ``(set, True)``."""
    clean = _clean_name(name)
    lists = _clean_lists(bodies, headlines, descriptions)

    def change(data):
        existing = _conflict(data, clean, lists)
        if existing is not None:
            return _public(data[KEY][existing]), True
        rec = {"name": clean, **lists, "added_at": team_library.now(), "added_by": team_library.author(),
               "updated_at": "", "updated_by": ""}
        _forget_deleted(data, clean)
        data[KEY][clean] = rec
        return _public(rec), False

    return _mutate(change, f"Add text set {clean}")


def remove(name: str) -> None:
    def change(data):
        key = name if name in data[KEY] else _find(data, name or "")
        if key is None:
            raise TextSetError(f"There is no text set “{name}” in the library. "
                               "It may have been removed on another machine.")
        _forget_deleted(data, key)
        data["deleted"][key] = {"data": data[KEY].pop(key), "deleted_by": team_library.author(),
                                "deleted_at": team_library.now()}
    _mutate(change, f"Remove text set {name}", "removed", "Nothing was removed.")


def restore(name: str) -> dict:
    def change(data):
        rec = data["deleted"].get(name)
        if rec is None:
            raise TextSetError(f"“{name}” is not in Recently deleted. It may have been restored on another machine.")
        was = dict(rec.get("data") or {})
        lists = {k: was.get(k) or [] for k in _LISTS}
        if _conflict(data, name, lists) is not None:
            raise TextSetError(f"The name “{name}” is already taken by another set. Change the Text name.")
        del data["deleted"][name]
        was.update(name=name, updated_at=team_library.now(), updated_by=team_library.author())
        data[KEY][name] = was
        return _public(was)
    return _mutate(change, f"Restore text set {name}", "restored", "The set is still removed.")


def snapshot() -> dict:
    """This machine's sets in the library format — for the first upload on Connect."""
    with _transaction():
        data = _load_raw()
    return {"version": 1, KEY: data[KEY], "deleted": data["deleted"]}


def pull(*, force: bool = False) -> dict:
    return team_library.pull(KIND, force=force)
