"""Owner-configured shared Drive media catalog and verified local cache.

The provider boundary is deliberately independent of browser/API requests. It
accepts only opaque catalog selections and private, explicitly configured roots.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO, Protocol

FOLDER_MIME = "application/vnd.google-apps.folder"
SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif"})
VIDEO_EXTS = frozenset({".mp4", ".mov", ".avi", ".mkv", ".webm"})
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,200}\Z")
HASH_PATTERN = re.compile(r"[0-9a-f]{64}\Z")


class DriveMediaError(RuntimeError):
    """Sanitized, user-correctable or provider-unavailable media error."""


class MediaUnavailable(DriveMediaError):
    pass


class MediaChanged(DriveMediaError):
    pass


class ProviderMissing(MediaUnavailable):
    pass


@dataclass(frozen=True)
class DriveEntry:
    file_id: str
    name: str
    mime: str
    parents: tuple[str, ...]
    version: str = ""
    size: int | None = None
    sha256: str = ""
    trashed: bool = False
    dimensions: tuple[int, int] | None = None


class DriveProvider(Protocol):
    def get(self, file_id: str) -> DriveEntry: ...
    def children(self, folder_id: str, page: str | None) -> tuple[list[DriveEntry], str | None]: ...
    def download(self, file_id: str, sink: BinaryIO) -> None: ...


@dataclass(frozen=True)
class Media:
    entry: DriveEntry
    folder: str
    selection: str

    @property
    def relative_path(self) -> str:
        return f"{self.folder}/{self.entry.name}" if self.folder else self.entry.name


@dataclass(frozen=True)
class Catalog:
    media: tuple[Media, ...]
    omitted: int
    folders: tuple[tuple[str, str], ...]
    occupied_names: tuple[tuple[str, frozenset[str]], ...] = ()
    unverifiable: int = 0


def safe_component(name: str) -> bool:
    """Accept only a portable filename component; never rewrite an ambiguous one."""
    if not isinstance(name, str) or not 0 < len(name) <= 180 or name in {".", ".."}:
        return False
    if name[-1] in " ." or any(c in name for c in '<>:"/\\|?*') or any(ord(c) < 32 for c in name):
        return False
    stem = name.split(".", 1)[0].upper()
    return not re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9Â¹Â²Â³]|LPT[1-9Â¹Â²Â³]|CONIN\$|CONOUT\$", stem)


def name_key(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_media(entry: DriveEntry) -> bool:
    suffix = Path(entry.name).suffix.lower()
    return ((suffix in IMAGE_EXTS and entry.mime.startswith("image/"))
            or (suffix in VIDEO_EXTS and entry.mime.startswith("video/")))


def _pair_group(media: Media) -> tuple[str, str, str]:
    from src.fb_ads_rpa.creative_pairing import parse
    label = parse(media.entry.name)
    group = f"number:{label.number}" if label.number else f"file:{media.entry.file_id}"
    return (media.entry.parents[0], label.kind, group)


def _bind_selections(media: list[Media], root: str) -> list[Media]:
    groups = {}
    for item in media:
        groups.setdefault(_pair_group(item), []).append(item)
    result = []
    for members in groups.values():
        peers = sorted((item.entry.file_id, item.entry.version, item.entry.sha256, item.relative_path,
                        item.entry.mime, item.entry.size, item.entry.dimensions) for item in members)
        for item in members:
            value = json.dumps([root, item.entry.file_id, peers], ensure_ascii=False, separators=(",", ":"))
            result.append(replace(item, selection=f"drive:{_digest(value)}/{item.entry.name}"))
    return result


def _valid_metadata(entry: DriveEntry) -> bool:
    return (isinstance(entry.version, str) and bool(re.fullmatch(r"[0-9]{1,40}", entry.version))
            and type(entry.size) is int and entry.size > 0
            and bool(HASH_PATTERN.fullmatch(entry.sha256)))


def _hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            size += len(block)
            digest.update(block)
    return size, digest.hexdigest()


def _plain_directory(path: Path) -> None:
    ancestors = (*reversed(path.parents), path)
    def verify(item):
        try:
            info = item.lstat()
        except FileNotFoundError:
            return
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise MediaUnavailable("Creative cache directory is not a plain directory")
    for item in ancestors:
        verify(item)
    path.mkdir(parents=True, exist_ok=True)
    for item in ancestors:
        verify(item)


def _plain_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


class SharedDriveLibrary:
    def __init__(self, provider: DriveProvider, root_id: str, cache_root: Path):
        if not ID_PATTERN.fullmatch(root_id):
            raise MediaUnavailable("Invalid creative folder configuration")
        self.provider = provider
        self.root_id = root_id
        self.cache_root = Path(os.path.abspath(cache_root))

    def discover(self) -> Catalog:
        """Fresh full rooted catalog; a partial/unavailable listing is never published."""
        root = self.provider.get(self.root_id)
        if root.file_id != self.root_id or root.mime != FOLDER_MIME or root.trashed:
            raise MediaUnavailable("Configured creative folder is unavailable")
        visited = {self.root_id}
        stack = [(self.root_id, "")]
        media = []
        folders = []
        occupied_names = {}
        omitted = 0
        unverifiable = 0
        while stack:
            folder_id, folder_path = stack.pop()
            folders.append((folder_id, folder_path))
            names = occupied_names.setdefault(folder_id, set())
            seen_pages = set()
            page = None
            while True:
                entries, next_page = self.provider.children(folder_id, page)
                for entry in entries:
                    # The upload collision check includes every live child,
                    # even when it cannot be selected as a creative.
                    if not entry.trashed and folder_id in entry.parents:
                        if not isinstance(entry.name, str):
                            raise MediaUnavailable("Drive returned an invalid child name")
                        names.add(name_key(entry.name))
                    if (entry.trashed or entry.mime == SHORTCUT_MIME or not ID_PATTERN.fullmatch(entry.file_id)
                            or entry.parents != (folder_id,) or not safe_component(entry.name) or entry.file_id in visited):
                        omitted += 1
                        continue
                    visited.add(entry.file_id)
                    if entry.mime == FOLDER_MIME:
                        path = f"{folder_path}/{entry.name}" if folder_path else entry.name
                        stack.append((entry.file_id, path))
                    elif _is_media(entry):
                        if not _valid_metadata(entry):
                            omitted += 1
                            unverifiable += 1
                            continue
                        media.append(Media(entry, folder_path, ""))
                if next_page is None:
                    break
                if not isinstance(next_page, str) or not next_page or next_page in seen_pages:
                    raise MediaUnavailable("Creative catalog pagination did not complete")
                seen_pages.add(next_page)
                page = next_page
        media = _bind_selections(media, self.root_id)
        return Catalog(tuple(sorted(media, key=lambda item: (unicodedata.normalize("NFC", item.relative_path).casefold(), item.selection))),
                       omitted, tuple(folders),
                       tuple((folder, frozenset(names)) for folder, names in occupied_names.items()), unverifiable)

    def _current(self, selection: str) -> Media:
        if (not isinstance(selection, str) or not re.fullmatch(r"drive:[0-9a-f]{64}/.+", selection)
                or not safe_component(selection.split("/", 1)[1])):
            raise MediaChanged("Select a current Drive creative")
        for media in self.discover().media:
            if media.selection == selection:
                return media
        raise MediaChanged("Creative is missing, moved outside the library, or changed; select it again")

    def resolve(self, selection: str) -> Path:
        """Resolve the currently authorized immutable version, verifying bytes before use."""
        media = self._current(selection)
        directory = self.cache_root / selection.split(":", 1)[1].split("/", 1)[0]
        _plain_directory(directory)
        final = directory / media.entry.name
        expected = (media.entry.size, media.entry.sha256)
        if _plain_file(final) and _hash_file(final) == expected:
            if self._current(selection).entry != media.entry:
                raise MediaChanged("Creative changed while loading; select it again")
            return final
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w+b", prefix=".creative-", suffix=".part",
                                             dir=directory, delete=False) as stream:
                temporary = Path(stream.name)
                self.provider.download(media.entry.file_id, stream)
                stream.flush()
                os.fsync(stream.fileno())
            if _hash_file(temporary) != expected:
                raise MediaChanged("Creative content verification failed")
            current = self._current(selection)
            if current.entry != media.entry:
                raise MediaChanged("Creative changed while loading; select it again")
            # Same-volume hard link publishes a complete verified file only if
            # the destination is absent. Other processes can concurrently read
            # the winning immutable version without replacement on Windows.
            try:
                os.link(temporary, final)
            except FileExistsError:
                if not _plain_file(final) or _hash_file(final) != expected:
                    raise MediaUnavailable("Creative cache entry is damaged or unsafe; administrator review required") from None
            except OSError:
                raise MediaUnavailable("Could not publish verified creative cache entry") from None
            return final
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _members(self, selected: Media) -> list[Media]:
        return [item for item in self.discover().media if _pair_group(item) == _pair_group(selected)]

    def resolve_bundle(self, selection: str) -> Path:
        """Pin the selected media and its exact catalog-paired sibling versions.

        Existing RPA crop logic reads names and dimensions in one directory. A
        changed sibling invalidates this selection; never substitute a new one.
        """
        selected = self._current(selection)
        members = self._members(selected)
        if selected not in members:
            raise MediaChanged("Creative pair changed; select it again")
        # A Windows folder cannot represent ambiguous same-name sibling objects.
        labels = [unicodedata.normalize("NFC", item.entry.name).casefold() for item in members]
        if len(set(labels)) != len(labels):
            raise MediaChanged("Creative pair has duplicate names in the selected folder")
        primary = self.resolve(selection)
        for sibling in members:
            if sibling.selection == selection:
                continue
            source = self.resolve(sibling.selection)
            target = primary.parent / sibling.entry.name
            try:
                os.link(source, target)
            except FileExistsError:
                if not _plain_file(target) or _hash_file(target) != (sibling.entry.size, sibling.entry.sha256):
                    raise MediaUnavailable("Creative pair cache entry is damaged") from None
            except OSError:
                raise MediaUnavailable("Could not prepare verified creative pair") from None
        if self._current(selection) != selected:
            raise MediaChanged("Creative pair changed; select it again")
        return primary


def catalog_rows(catalog: Catalog) -> list[dict]:
    """Existing picker fields plus immutable selection; no private provider IDs."""
    from src.fb_ads_rpa import creative_pairing
    rows = []
    groups: dict[tuple[str, str, str], dict[str, Media]] = {}
    folder_names: dict[str, set[str]] = {}
    duplicate_folders = set()
    for item in catalog.media:
        folder = item.entry.parents[0]
        names = folder_names.setdefault(folder, set())
        key = name_key(item.entry.name)
        if key in names:
            duplicate_folders.add(folder)
        names.add(key)
        groups.setdefault(_pair_group(item), {})[item.entry.name] = item
    for item in catalog.media:
        entry = item.entry
        by_name = groups[_pair_group(item)]
        row = {"filename": entry.name, "rel_path": item.relative_path, "folder": item.folder,
               "selection": item.selection, "type": "Image" if entry.mime.startswith("image/") else "Video",
               "size_bytes": entry.size, "story_label": ""}
        if entry.parents[0] not in duplicate_folders:
            def size_of(name):
                candidate = by_name[name].entry
                if candidate.dimensions is None:
                    return creative_pairing.UNREAD
                return (*candidate.dimensions, candidate.size)
            plan = creative_pairing.plan(entry.name, by_name, size_of)
            row["story_label"] = plan.builder_label()
            if plan.square_file != entry.name:
                row["square_file"] = plan.square_file
            elif plan.replace_vertical and plan.vertical_file != entry.name and plan.vertical_file in by_name:
                row["vertical_partner"] = by_name[plan.vertical_file].selection
        rows.append(row)
    return rows
