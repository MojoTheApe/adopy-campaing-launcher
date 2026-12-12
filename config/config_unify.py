"""One ACL settings folder for every launch path (ACL-1680).

A process started inside Claude Desktop's MSIX package sees a virtualised
%LOCALAPPDATA%, so it used to read and write a private copy of ``ACL`` while
Explorer, the installer and the buyer's shortcut used the real one. The two
``.env`` files and the state files (notes, registries, draft status, goals)
drifted apart.

``prepare_config_dir`` is called first by every launcher. It

1. pins ACL_CONFIG_DIR to the real folder (``config.paths``),
2. merges any package copy into it - never overwriting newer data, backing up
   everything it replaces,
3. logs which folder is used and warns when a different ``ACL\\.env`` is left.

It never raises: a convenience merge must not stop anyone from launching.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath

from config import paths

log = logging.getLogger("acl.config_dir")

# Disposable or machine-specific trees: never merged between folders.
SKIP_DIRS = frozenset({"runtimes", "logs", "updates", "diagnostics", "backups", "protected-backup", "__pycache__"})
SKIP_SUFFIXES = (".lock", ".tmp", ".pid")
ENV_NAME = ".env"
# Same-instant writes on different filesystems differ by rounding.
_MTIME_TOLERANCE = 2.0


@dataclass
class UnifyResult:
    config_dir: str
    copied: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)  # shadow was newer, old copy backed up
    kept: list[str] = field(default_factory=list)  # real was newer, shadow copy saved to backup
    env_merged: list[str] = field(default_factory=list)
    backup_dir: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.copied or self.replaced or self.env_merged)


def _same(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def _parse_env(text: str) -> tuple[list[str], dict[str, str]]:
    lines = text.splitlines()
    values: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value
    return lines, values


#: Code defaults of settings seen overwriting a real value (ACL-2334): a package copy that merely carries
#: the default must not replace an explicit machine setting.
_DEFAULT_VALUES = {
    "ACL_MAX_PARALLEL_PROFILES": "2",
    "ACL_PROFILE_MEMORY_GB": "3.5",
    "ACL_PROFILE_MEMORY_FLOOR_GB": "3.5",
    "ACL_MEMORY_RESERVE_GB": "3.0",
    "ACL_MEMORY_MAX_USED_PCT": "92",
}
#: Older code defaults of the same settings: a package copy of an older release must not bring them back.
_OLD_DEFAULT_VALUES = {
    "ACL_MEMORY_MAX_USED_PCT": ("75", "90"),
}


def _is_absolute(value: str) -> bool:
    v = value.strip().strip("\"'")
    return bool(v) and (os.path.isabs(v) or PureWindowsPath(v).is_absolute() or PurePosixPath(v).is_absolute())


def _same_number(a: str, b: str) -> bool:
    try:
        return float(a) == float(b)
    except ValueError:
        return False


def _shadow_may_replace(key: str, real_value: str, shadow_value: str) -> bool:
    """ACL-2334: a newer package value still never turns an absolute path into a relative one
    or an explicit setting into the code default."""
    if _is_absolute(real_value) and shadow_value.strip() and not _is_absolute(shadow_value):
        return False
    default = _DEFAULT_VALUES.get(key)
    if default is not None and (shadow_value.strip() == default or _same_number(shadow_value.strip(), default)):
        return False
    for old in _OLD_DEFAULT_VALUES.get(key, ()):
        if shadow_value.strip() == old or _same_number(shadow_value.strip(), old):
            return False
    return True


def merge_env_text_keys(real_text: str, shadow_text: str, *, shadow_newer: bool) -> tuple[str, list[str]]:
    """Union of keys. On conflict the newer file wins; empty values never win.

    Returns the merged text and the names (never values) of the keys that were added or changed.
    """
    lines, real = _parse_env(real_text)
    _, shadow = _parse_env(shadow_text)
    out = list(lines)
    changed: list[str] = []

    def replace(key: str, value: str) -> None:
        nonlocal out
        out = [
            f"{key}={value}" if ln.strip().partition("=")[0].strip() == key and not ln.strip().startswith("#") else ln
            for ln in out
        ]
        changed.append(key)

    for key, value in shadow.items():
        if key not in real:
            out.append(f"{key}={value}")
            changed.append(key)
        elif real[key] != value and shadow_newer and value.strip() and _shadow_may_replace(key, real[key], value):
            replace(key, value)
        elif real[key] != value and not real[key].strip() and value.strip():
            replace(key, value)
    return "\n".join(out) + "\n", changed


def merge_env_text(real_text: str, shadow_text: str, *, shadow_newer: bool) -> str:
    return merge_env_text_keys(real_text, shadow_text, shadow_newer=shadow_newer)[0]


def _backup(target: Path, backup_root: Path, rel: Path) -> None:
    dest = backup_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target, dest)


def _atomic_write(dest: Path, data: bytes, mtime: float | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".unify.tmp")
    tmp.write_bytes(data)
    if mtime is not None:
        os.utime(tmp, (mtime, mtime))
    os.replace(tmp, dest)


def merge_shadow_into(real_dir: Path, shadow_dir: Path, *, now: float | None = None) -> UnifyResult:
    """Merge one package copy into the real folder. The shadow copy is left untouched."""
    result = UnifyResult(config_dir=str(real_dir))
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))
    backup_root = real_dir / "backups" / f"config-unify-{stamp}"
    if not shadow_dir.is_dir():
        return result
    real_dir.mkdir(parents=True, exist_ok=True)

    def note_backup() -> None:
        result.backup_dir = str(backup_root)

    for src in sorted(shadow_dir.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(shadow_dir)
        if rel.parts[0] in SKIP_DIRS or any(p in SKIP_DIRS for p in rel.parts) or src.name.endswith(SKIP_SUFFIXES):
            continue
        dest = real_dir / rel
        try:
            src_mtime = src.stat().st_mtime
            if not dest.exists():
                _atomic_write(dest, src.read_bytes(), src_mtime)
                result.copied.append(rel.as_posix())
                continue
            if _same(src, dest):
                continue
            shadow_newer = src_mtime > dest.stat().st_mtime + _MTIME_TOLERANCE
            if rel.as_posix() == ENV_NAME:
                merged, keys = merge_env_text_keys(
                    dest.read_text(encoding="utf-8", errors="replace"),
                    src.read_text(encoding="utf-8", errors="replace"),
                    shadow_newer=shadow_newer,
                )
                if merged != dest.read_text(encoding="utf-8", errors="replace").rstrip("\n") + "\n":
                    _backup(dest, backup_root, rel)
                    note_backup()
                    _atomic_write(dest, merged.encode("utf-8"))
                    result.env_merged.append(rel.as_posix())
                    # Key names only, never values (ACL-2334).
                    log.info("merged %s from the package copy; keys: %s", rel.as_posix(),
                             ", ".join(keys) or "(none)")
                continue
            if shadow_newer:
                _backup(dest, backup_root, rel)
                note_backup()
                _atomic_write(dest, src.read_bytes(), src_mtime)
                result.replaced.append(rel.as_posix())
            else:
                # The real file is newer: keep it, but never lose the other copy.
                _backup(src, backup_root, Path("shadow") / rel)
                note_backup()
                result.kept.append(rel.as_posix())
        except OSError as exc:
            result.warnings.append(f"{rel.as_posix()}: {type(exc).__name__}: {exc}")
    return result


def _env_values(path: Path) -> dict[str, str]:
    try:
        return _parse_env(path.read_text(encoding="utf-8", errors="replace"))[1]
    except OSError:
        return {}


#: ACL-2400: one-time update migration of the memory threshold (done-marker so a later Settings value is kept).
MEMORY_PCT_KEY = "ACL_MEMORY_MAX_USED_PCT"
MEMORY_PCT_NEW = "92"
MIGRATIONS_FILE = "migrations.json"
MEMORY_PCT_MIGRATION_ID = "acl-2400-memory-92"

#: One assignment of the key in every form python-dotenv reads (`export`, quotes, an inline comment), matched on
#: bytes like `_STALE_GRAPH_PIN` (ACL-2123): only the value changes; BOM, encoding, line endings and other lines stay.
_MEMORY_PCT_LINE = re.compile(
    rb"^(?P<bom>\xef\xbb\xbf)?(?P<head>[ \t]*(?:export[ \t]+)?" + MEMORY_PCT_KEY.encode() + rb"[ \t]*=[ \t]*)"
    rb"(?P<q>[\"']?)(?P<val>[^\s\"'#]*)(?P=q)(?P<tail>(?:[ \t]+#[^\r\n]*)?[ \t]*)(?P<eol>\r\n|\n|\r|)$"
)


def _migration_state(real_dir: Path, migration_id: str) -> str:
    """`todo` (no marker file), `done`, or `broken` (the marker file cannot be read: treated as done, never
    rewritten, so a value the owner set later in Settings can not be overwritten by a repeated run)."""
    path = real_dir / MIGRATIONS_FILE
    if not path.exists():
        return "todo"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "broken"
    if not isinstance(data, dict):
        return "broken"
    return "done" if migration_id in data else "todo"


def _mark_migration_done(real_dir: Path, migration_id: str, note: str, *, now: float | None = None) -> None:
    path = real_dir / MIGRATIONS_FILE
    data: dict = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))   # a state check just proved it readable
    data[migration_id] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now or time.time())), "note": note}
    paths._atomic_write(path, json.dumps(data, indent=2, sort_keys=True).encode("utf-8"))


def migrate_memory_threshold(real_dir: Path, *, now: float | None = None) -> str | None:
    """ACL-2400: an explicit ACL_MEMORY_MAX_USED_PCT below 92 in the machine ``.env`` (75/85 from earlier
    releases or set by hand) becomes 92 - once. The old ``.env`` stays in the backup folder.

    Read, edit and replace happen under the same ``.env.lock`` as every other writer of the machine ``.env``, on
    bytes (CRLF, BOM, non-UTF-8 comments survive; only the value of the matched lines changes).
    The migration is recorded in ``migrations.json`` whether or not it changed anything, so a value the owner sets
    later in Settings (even 75) is never overwritten, and a machine without the key is left alone. An unreadable
    ``migrations.json`` counts as done (warning in the log), never as "run again". Values above 92 and values that
    are not numbers are kept. A failed lock or write leaves ``.env`` as it was, leaves no temp file and no backup
    folder, and is tried again at the next launch. Returns a one-line note, or None.
    """
    state = _migration_state(real_dir, MEMORY_PCT_MIGRATION_ID)
    if state == "broken":
        log.warning("%s is unreadable; the memory threshold migration is treated as done", MIGRATIONS_FILE)
    if state != "todo":
        return None
    env_path = real_dir / ENV_NAME
    note: str | None = None
    backup_root: Path | None = None
    try:
        with paths.machine_file_lock(env_path.with_name(".env.lock")):
            if _migration_state(real_dir, MEMORY_PCT_MIGRATION_ID) != "todo":   # another process was first
                return None
            lines = env_path.read_bytes().splitlines(keepends=True) if env_path.is_file() else []
            old_values: list[str] = []
            for n, line in enumerate(lines):
                m = _MEMORY_PCT_LINE.match(line)
                if not m:
                    continue
                try:
                    below = float(m.group("val").decode("ascii")) < float(MEMORY_PCT_NEW)
                except (ValueError, UnicodeDecodeError):
                    below = False
                if below:
                    old_values.append(m.group("val").decode("ascii"))
                    lines[n] = (m.group("bom") or b"") + m.group("head") + m.group("q") + MEMORY_PCT_NEW.encode() \
                        + m.group("q") + m.group("tail") + m.group("eol")
            if old_values:
                stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))
                backup_root = real_dir / "backups" / f"memory-92-{stamp}"
                _backup(env_path, backup_root, Path(ENV_NAME))
                paths._atomic_write(env_path, b"".join(lines))
                note = (f"memory threshold {MEMORY_PCT_KEY} {old_values[-1]} -> {MEMORY_PCT_NEW} (ACL-2400); "
                        f"the old .env is in {backup_root}")
                log.info(note)
            _mark_migration_done(real_dir, MEMORY_PCT_MIGRATION_ID, note or "nothing to change")
    except (OSError, ValueError) as exc:  # not marked done: tried again at the next launch
        log.warning("memory threshold migration failed: %s", exc)
        if backup_root is not None and note is None:
            shutil.rmtree(backup_root, ignore_errors=True)   # no new backup folder per failing launch
        return None
    return note


def _migrate_bi_cm_map() -> None:
    """ACL-3162: one-time copy of the BI manager map into the real folder; never fatal."""
    try:
        note = paths.migrate_legacy_bi_cm_map()
    except Exception as exc:  # noqa: BLE001 - the migration itself never raises; belt and braces
        log.warning("BI manager map migration failed: %s", type(exc).__name__)
        return
    if note:
        log.info("%s", note)
        print(f"[acl] {note}")


def prepare_config_dir() -> UnifyResult:
    """Pin the real folder, merge package copies into it, log and warn."""
    real = Path(paths.pin_config_dir_env())
    result = UnifyResult(config_dir=str(real))
    try:
        log.info("ACL settings folder: %s", real)
        print(f"[acl] settings folder: {real}")
        explicit = paths.is_config_dir_explicit()
        if explicit:
            # ACL-2334: the operator pointed the app at one directory; a package copy (dev machines: app code
            # run inside a Claude session writes there) must not rewrite it.
            log.info("ACL_CONFIG_DIR is set explicitly; package copies are not merged")
            print("[acl] ACL_CONFIG_DIR is set explicitly: package copies are not merged")
        for shadow in ([] if explicit else paths.get_shadow_config_dirs()):
            merged = merge_shadow_into(real, Path(shadow))
            result.copied += merged.copied
            result.replaced += merged.replaced
            result.kept += merged.kept
            result.env_merged += merged.env_merged
            result.warnings += merged.warnings
            result.backup_dir = merged.backup_dir or result.backup_dir
            if merged.changed:
                print(
                    f"[acl] merged settings from the package copy {shadow}: "
                    f"{len(merged.copied)} new, {len(merged.replaced)} updated, "
                    f"{len(merged.env_merged)} .env merged; backups in {merged.backup_dir or 'n/a'}"
                )
            other_env = Path(shadow) / ENV_NAME
            if other_env.is_file() and _env_values(other_env) != _env_values(real / ENV_NAME):
                msg = (
                    f"a different {other_env} exists next to the real settings "
                    f"({real / ENV_NAME}); the real folder is used. Edit settings there only."
                )
                result.warnings.append(msg)
                log.warning(msg)
                print(f"[acl] WARNING: {msg}")
        mem_note = migrate_memory_threshold(real)
        if mem_note:
            result.env_merged.append(f"{ENV_NAME} (memory threshold)")
            print(f"[acl] {mem_note}")
        _migrate_bi_cm_map()
        if paths.is_virtualized_environment():
            note = (
                "this process runs inside an MSIX package (virtual %LOCALAPPDATA%); "
                "ACL_CONFIG_DIR is pinned to the real folder"
            )
            log.warning(note)
            print(f"[acl] note: {note}")
    except Exception as exc:  # never block a launch
        result.warnings.append(f"{type(exc).__name__}: {exc}")
        log.warning("config unify failed: %s", exc)
    return result
