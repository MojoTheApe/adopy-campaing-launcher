"""ACL-3517: creatives from several folders.

`FB_CREATIVES_ROOT` stays the main folder and its paths do not change. `FB_CREATIVES_EXTRA` names further ones,
separated by `;`. A file from a further folder has the path `<folder name>/<path inside it>` everywhere: in the picker,
in a draft and when it is published.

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

from config.paths import get_creatives_root

log = logging.getLogger(__name__)

EXTRA_ENV = "FB_CREATIVES_EXTRA"
SHORTCUTS = ".shortcut-targets-by-id"


def _same(one, other) -> bool:
    return os.path.normcase(os.path.abspath(one)) == os.path.normcase(os.path.abspath(other))


def _configured() -> list[Path]:
    main = get_creatives_root()
    found: list[Path] = []
    for raw in os.environ.get(EXTRA_ENV, "").split(";"):
        text = raw.strip().strip('"').strip()
        if text and not _same(text, main) and not any(_same(text, p) for p in found):
            found.append(Path(text))
    return found


def _children(folder: Path) -> list[Path]:
    try:
        with os.scandir(folder) as entries:
            return sorted(Path(e.path) for e in entries if e.is_dir())
    except OSError:
        return []


def extra_folders() -> list[tuple[str, Path]]:
    """[(name shown, folder)]. The name depends on the folder alone, so a saved path never moves to another folder."""
    folders: list[Path] = []
    for path in _configured():
        folders += [target for holder in _children(path) for target in _children(holder)] if path.name == SHORTCUTS else [path]
    if not folders:
        return []
    names = [(p.name or p.drive or "Creatives").replace("/", "_").replace("\\", "_") for p in folders]
    taken = [n.casefold() for n in names] + [p.name.casefold() for p in _children(Path(get_creatives_root()))]
    return [(name if taken.count(name.casefold()) == 1
             else f"{name} ({hashlib.sha256(os.path.normcase(str(path)).encode()).hexdigest()[:6]})", path)
            for name, path in zip(names, folders)]


def split(filename: str, extras: list[tuple[str, Path]]) -> tuple[Path, str] | None:
    """(folder, path inside it) when the path starts with the name of a further folder."""
    head, slash, rest = filename.replace("\\", "/").partition("/")
    if slash and rest:
        for name, path in extras:
            if name.casefold() == head.casefold():
                return path, rest
    return None


def shown_path(path: str | Path) -> str:
    """The path of a file as the picker shows it; never a path of this computer."""
    for name, folder in [("", Path(get_creatives_root())), *extra_folders()]:
        try:
            rel = Path(path).relative_to(folder).as_posix()
        except ValueError:
            continue
        return f"{name}/{rel}" if name else rel
    return Path(path).name


def _files(folder: Path) -> list[tuple[str, Path, os.stat_result | None]]:
    """[(path inside the folder, file, stat)]. A directory listing already has the sizes: no request per file on Drive."""
    root = os.path.realpath(folder)
    found: list[tuple[str, Path, os.stat_result | None]] = []
    stack = [(str(folder), "")]
    while stack:
        here, rel_dir = stack.pop()
        try:
            with os.scandir(here) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            try:
                linked = entry.is_symlink() or entry.is_junction() if hasattr(entry, "is_junction") else entry.is_symlink()
                if linked and not _inside(root, os.path.realpath(entry.path)):
                    continue        # publishing refuses it, so it is not offered
                if entry.is_dir(follow_symlinks=False):
                    if not linked:
                        stack.append((entry.path, rel))
                    continue
            except OSError:
                continue
            try:
                stat = entry.stat()
            except OSError:
                stat = None
            found.append((rel, Path(entry.path), stat))
    return found


def _inside(root: str, target: str) -> bool:
    root, target = os.path.normcase(root).rstrip(os.sep), os.path.normcase(target)
    return target.startswith(root + os.sep)


def listing() -> tuple[list[tuple[str, Path, os.stat_result | None]], list[str]]:
    """All files of the further folders as (shown path, file, stat), and the names of configured folders not available."""
    missing = [p.name for p in _configured() if not p.is_dir()]
    if missing:
        log.warning("ACL-3517: creative folders not available: %s", ", ".join(missing))
    extras = extra_folders()
    if not extras:
        return [], missing
    with ThreadPoolExecutor(max_workers=min(4, len(extras)), thread_name_prefix="acl-folders") as pool:
        parts = list(pool.map(_files, [path for _, path in extras]))
    return [(f"{name}/{rel}", file, stat) for (name, _), files in zip(extras, parts) for rel, file, stat in files], missing
