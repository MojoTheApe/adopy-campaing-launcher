"""ACL-3517: creatives from further folders, next to the main one.

`FB_CREATIVES_ROOT` stays the main folder and works as before. `FB_CREATIVES_EXTRA` names further ones, separated by
`;`. A file from a further folder is always chosen, saved, previewed and published by its reference
`shared:<folder id>/<path inside the folder>`. The reference names one file: it is never looked up by name, and a main
folder name is never looked up here. So another file with the same name cannot take its place.

Google Drive for desktop keeps the target of every folder shortcut in `.shortcut-targets-by-id/<id>/<name>`. When that
directory is configured, each target is a folder of its own, so a folder from "Shared with me" needs only a shortcut in
Drive: no setting and no restart.
"""
from __future__ import annotations

import hashlib
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from config.paths import get_creatives_root

log = logging.getLogger(__name__)

EXTRA_ENV = "FB_CREATIVES_EXTRA"
SHORTCUTS = ".shortcut-targets-by-id"
PREFIX = "shared:"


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
            if path.name != SHORTCUTS:
                _children(path)     # readable
                found.append((os.path.normcase(os.path.abspath(path)), path))
                continue
            for holder in _children(path):
                try:
                    targets = _children(holder)
                    found += [(f"drive/{holder.name}" + (f"/{t.name}" if len(targets) > 1 else ""), t) for t in targets]
                except OSError:
                    problems.append("A shared Drive folder cannot be read")
        except OSError:
            problems.append(f"Folder not available: {shown}")
    used = [_norm(get_creatives_root())]
    names: dict[str, int] = {}
    result = []
    for source, path in found:
        real = _norm(path)
        if any(_inside(u, real) or _inside(real, u) for u in used):
            if real not in used[1:]:        # the same folder twice needs no message
                problems.append(f"Folder is inside another creatives folder: {path.name or path}")
            continue
        used.append(real)
        name = (path.name or "Drive").replace("/", "_").replace("\\", "_")
        names[name.casefold()] = count = names.get(name.casefold(), 0) + 1
        result.append(Folder(hashlib.sha256(source.encode()).hexdigest()[:12], name if count == 1 else f"{name} ({count})", path))
    return result, problems


def find(selection: str) -> Path | None:
    """The file of a reference, or None. Nothing similar is ever returned."""
    key, _, inside = selection.removeprefix(PREFIX).partition("/")
    parts = inside.replace("\\", "/").split("/")
    if not selection.startswith(PREFIX) or not all(p and p not in (".", "..") and ":" not in p for p in parts):
        return None
    folder = next((f for f in folders()[0] if f.id == key), None)
    if folder is None:
        return None
    path = folder.path.joinpath(*parts)
    try:
        return path if path.is_file() and _inside(_norm(folder.path), _norm(path)) else None
    except (OSError, ValueError):
        return None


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


def listing() -> tuple[list[File], list[str]]:
    """All files of the further folders, and what could not be used."""
    ready, problems = folders()
    if problems:
        log.warning("ACL-3517: %s", "; ".join(problems))
    if not ready:
        return [], problems
    with ThreadPoolExecutor(max_workers=min(4, len(ready)), thread_name_prefix="acl-folders") as pool:
        parts = list(pool.map(_files, ready))
    return sorted((f for part in parts for f in part), key=lambda f: (f.folder, f.path.name)), problems
