"""ACL-3517: creatives from further folders, next to the main one.

`FB_CREATIVES_ROOT` stays the main folder and works as before. `FB_CREATIVES_EXTRA` names further ones, separated by
`;`. A file from a further folder is always chosen, saved, previewed and published by its reference
`shared:<folder id>/<path inside the folder>`. The reference names one file: it is never looked up by name, and a main
folder name is never looked up here. So another file with the same name cannot take its place.

A folder from "Shared with me" has no path of its own. Google Drive for desktop shows a shortcut to it as a `.lnk` file
and serves the target as `.shortcut-targets-by-id/<id>/<name>`. That directory lists a target only after something has
opened it, so the shortcuts are read instead: every Drive shortcut inside a configured folder is one more folder, with no
setting and no restart.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as NotYet
from pathlib import Path
from typing import NamedTuple

from config.paths import get_creatives_root

log = logging.getLogger(__name__)

EXTRA_ENV = "FB_CREATIVES_EXTRA"
SHORTCUTS = ".shortcut-targets-by-id"
_TARGET = re.compile(re.escape(SHORTCUTS).encode() + rb"[\\/]([\w-]+)[\\/]")
PREFIX = "shared:"
WAIT_S = 8.0        # a slow Drive must not hold the main folder's files
KNOWN_S = 5.0       # previews ask for many files in a row

_lock = threading.Lock()
_scan: "tuple[tuple, Future] | None" = None
_last: "tuple[tuple, list[File]] | None" = None
_known: "tuple[tuple, float, list[Folder]] | None" = None


class Folder(NamedTuple):
    id: str         # from the Drive folder id or the path; does not depend on other folders
    name: str       # shown to people, never used to find a file
    path: Path


class File(NamedTuple):
    folder: str     # name shown, with the subfolders
    selection: str  # the reference
    path: Path
    stat: os.stat_result | None


def _norm(path) -> str:
    return os.path.normcase(os.path.realpath(path)).rstrip(os.sep)


def _inside(root: str, target: str) -> bool:
    return target == root or target.startswith(root + os.sep)


def _children(folder: Path) -> list[Path]:
    with os.scandir(folder) as entries:
        return sorted(Path(e.path) for e in entries if e.is_dir())


def _shortcuts(folder: Path) -> list[Path]:
    with os.scandir(folder) as entries:
        return sorted(Path(e.path) for e in entries if e.name.lower().endswith(".lnk"))


def _targets(shortcut: Path) -> list[tuple[str, Path]]:
    """The folder a Drive shortcut leads to. Other shortcuts, and those to a file, lead nowhere."""
    with open(shortcut, "rb", buffering=0) as handle:       # Drive refuses to read past the end of the shortcut
        # A path with other letters may be written in UTF-16 only: without the zero bytes both forms read the same.
        target = _TARGET.search(handle.read(4096).replace(b"\0", b""))
    if target is None:
        return []
    holder_id = target.group(1).decode("ascii")
    # Only the id is taken from the shortcut, and only the same Drive is searched.
    root = next((p / SHORTCUTS for p in shortcut.parents if (p / SHORTCUTS).is_dir()), None)
    if root is None:
        return []
    children = _children(root / holder_id)
    if len(children) > 1:       # never guess which one the reference means
        raise OSError("more than one folder for one Drive id")
    return [(f"drive/{holder_id}", path) for path in children]


def folders() -> tuple[list[Folder], list[str]]:
    """The further folders, and what is configured but cannot be used."""
    settings = [s.strip().strip('"').strip() for s in os.environ.get(EXTRA_ENV, "").split(";")]
    settings = [s for s in settings if s]
    if not settings:
        return [], []
    found: list[tuple[str, Path]] = []      # (what the id is made of, folder)
    problems: list[str] = []
    for path in map(Path, settings):
        shown = path.name or str(path)
        try:
            shortcuts = _shortcuts(path)
            found.append((os.path.normcase(os.path.abspath(path)), path))
        except OSError:
            problems.append(f"Folder not available: {shown}")
            continue
        for shortcut in shortcuts:
            try:
                found += _targets(shortcut)
            except OSError:
                problems.append(f"Shared folder not available: {shortcut.stem}")
    used = [_norm(get_creatives_root())]
    names: set[str] = set()
    result = []
    for source, path in found:
        try:
            real = _norm(path)
        except OSError:
            problems.append(f"Folder not available: {path.name or path}")
            continue
        if any(_inside(u, real) or _inside(real, u) for u in used):
            if real not in used:        # exactly the same folder needs no message
                problems.append(f"Folder is inside another creatives folder: {path.name or path}")
            continue
        used.append(real)
        name = (path.name or "Drive").replace("/", "_").replace("\\", "_")
        shown, count = name, 1
        while shown.casefold() in names:
            count += 1
            shown = f"{name} ({count})"
        names.add(shown.casefold())
        result.append(Folder(hashlib.sha256(source.encode()).hexdigest()[:12], shown, path))
    return result, problems


def find(selection: str) -> Path | None:
    """The file of a reference, or None. Nothing similar is ever returned."""
    global _known
    key, _, inside = selection.removeprefix(PREFIX).partition("/")
    parts = inside.split("/")
    if not selection.startswith(PREFIX) or not all(map(_plain, parts)):
        return None

    def look(among: list[Folder]) -> Path | None:
        folder = next((f for f in among if f.id == key), None)
        if folder is None:
            return None
        path = folder.path.joinpath(*parts)
        try:
            return path if path.is_file() and _inside(_norm(folder.path), _norm(path)) else None
        except (OSError, ValueError):
            return None

    known, now = _known, time.monotonic()
    if known is not None and known[0] == _settings() and now - known[1] < KNOWN_S:
        path = look(known[2])       # an id means one folder, so a remembered list cannot name another one
        if path is not None:
            return path
    settings, current = _settings(), folders()[0]
    _known = (settings, now, current)
    return look(current)


def _plain(part: str) -> bool:
    return bool(part) and part not in (".", "..") and not any(c in part for c in ":\\\0")


def _settings() -> tuple:
    return os.environ.get(EXTRA_ENV, ""), get_creatives_root()


def shown(filename: str | None) -> str:
    """A saved value for people: without the reference's folder id."""
    text = filename or ""
    return text.partition("/")[2] if text.startswith((PREFIX, "gdrive:")) else text


def _files(folder: Folder) -> list[File]:
    """A directory listing already has the sizes, so there is no request per file on Drive."""
    root = _norm(folder.path)
    found: list[File] = []
    stack = [(str(folder.path), "")]
    while stack:
        here, inside = stack.pop()
        try:
            with os.scandir(here) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            if not _plain(entry.name):
                continue        # `find` refuses such a name (macOS, Linux)
            rel = f"{inside}/{entry.name}" if inside else entry.name
            try:
                linked = entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction())
                if entry.is_dir():
                    if not linked:
                        stack.append((entry.path, rel))
                    continue
                if linked and not _inside(root, _norm(entry.path)):
                    continue        # `find` refuses it, so it is not offered
                stat = entry.stat()
            except OSError:
                stat = None
            found.append(File(f"{folder.name}/{inside}" if inside else folder.name, f"{PREFIX}{folder.id}/{rel}",
                              Path(entry.path), stat))
    return found


def _walk(ready: list[Folder]) -> list[File]:
    with ThreadPoolExecutor(max_workers=min(4, len(ready)), thread_name_prefix="acl-folders") as pool:
        parts = list(pool.map(_files, ready))
    return sorted((f for part in parts for f in part), key=lambda f: (f.folder, f.path.name))


def _run(key: tuple, ready: list[Folder], done: Future) -> None:
    global _scan, _last
    try:
        files = _walk(ready)
    except BaseException as exc:  # noqa: BLE001 - handed to the caller that waits
        with _lock:
            if _scan is not None and _scan[1] is done:
                _scan = None
        done.set_exception(exc)
        return
    with _lock:
        if _scan is not None and _scan[1] is done:      # not when a newer set of folders is being read
            _last, _scan = (key, files), None
    done.set_result(files)


def _offline(problems: list[str]) -> bool:
    """A folder that does not open now is not a folder without files."""
    return any("not available" in problem for problem in problems)


def listing() -> tuple[list[File], list[str], bool]:
    """All files of the further folders, what could not be used, and whether the list is complete. A slow or failing
    Drive gives the last known files; without them the page keeps the ones it knows."""
    global _scan
    ready, problems = folders()
    if problems:
        log.warning("ACL-3517: %s", "; ".join(problems))
    if not ready:
        return [], problems, not _offline(problems)
    key = tuple(ready)
    with _lock:
        if _scan is None or _scan[0] != key:
            started = (key, Future())
            threading.Thread(target=_run, args=(key, ready, started[1]), name="acl-folders-scan", daemon=True).start()
            _scan = started     # `_run` needs the lock to finish, so it cannot be done before this line
        done = _scan[1]
    try:
        return done.result(WAIT_S), problems, not _offline(problems)
    except NotYet:
        why = "Shared folders are still loading. Open the list again in a minute."
    except Exception as exc:  # noqa: BLE001 - the main folder's files must still be listed
        log.warning("ACL-3517: the shared folders could not be read: %s", type(exc).__name__)
        why = "Shared folders cannot be read now. Open the list again in a minute."
    with _lock:
        last = _last
    if last is not None and last[0] == key:
        return last[1], problems, not _offline(problems)
    return [], [*problems, why], False
