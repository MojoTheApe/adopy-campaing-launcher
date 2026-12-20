"""Provider-neutral durable idempotent upload for the Web creative library."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import BinaryIO, Protocol

from config.paths import _atomic_write, machine_file_lock
from src.meta_campaign_agent.drive_media import (
    DriveEntry, ID_PATTERN, Media, MediaChanged, MediaUnavailable, ProviderMissing,
    SharedDriveLibrary, _digest, _plain_directory, _plain_file, name_key, safe_component,
)

MAX_BYTES = 2 * 1024 * 1024 * 1024
_UPLOAD_LOCK = threading.RLock()


class UploadProvider(Protocol):
    def reserve(self) -> str: ...
    def get(self, file_id: str) -> DriveEntry: ...
    def create(self, file_id: str, folder_id: str, name: str, mime: str, source: BinaryIO,
               size: int, session: str | None, save_session) -> None: ...


def _folder_ref(root: str, folder: str) -> str:
    return "folder:" + _digest(f"{root}\0{folder}")


def folder_choices(library: SharedDriveLibrary) -> list[dict]:
    return [{"selection": _folder_ref(library.root_id, folder), "folder": path}
            for folder, path in library.discover().folders]


def _mime(head: bytes, name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext in {".jpg", ".jpeg"} and head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if ext == ".png" and head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if ext == ".gif" and head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if ext == ".webp" and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if ext in {".mp4", ".mov"} and head[4:8] in {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"}:
        return "video/mp4" if ext == ".mp4" else "video/quicktime"
    if ext == ".webm" and head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    raise MediaUnavailable("Unsupported creative upload format")


def _stage(source: BinaryIO, staged: BinaryIO, name: str) -> tuple[int, str, str]:
    digest = hashlib.sha256()
    size = 0
    for block in iter(lambda: source.read(1024 * 1024), b""):
        size += len(block)
        if size > MAX_BYTES:
            raise MediaUnavailable("Creative upload is too large")
        digest.update(block)
        staged.write(block)
    staged.flush()
    os.fsync(staged.fileno())
    staged.seek(0)
    mime = _mime(staged.read(64), name)
    staged.seek(0)
    return size, digest.hexdigest(), mime


class DriveUploads:
    def __init__(self, library: SharedDriveLibrary, provider: UploadProvider):
        self.library = library
        self.provider = provider

    def _folder(self, selection: str) -> str:
        for folder, _ in self.library.discover().folders:
            if _folder_ref(self.library.root_id, folder) == selection:
                return folder
        raise MediaChanged("Selected upload folder is no longer in the creative library")

    def upload(self, operation_id: str, folder_selection: str, name: str, source: BinaryIO) -> Media:
        if not re.fullmatch(r"[0-9a-f]{32}", operation_id) or not safe_component(name):
            raise MediaUnavailable("Invalid creative upload selection")
        folder = self._folder(folder_selection)
        directory = self.library.cache_root / "upload-journal"
        _plain_directory(directory)
        # Global lock handles in-process POSIX advisory lock semantics; file lock
        # serializes workers for the same scoped name/operation across processes.
        operation_key = _digest(f"{self.library.root_id}\0{operation_id}")
        record = directory / (operation_key + ".json")
        with tempfile.TemporaryFile(mode="w+b", dir=directory) as staged:
            size, checksum, mime = _stage(source, staged, name)
            intent = {"root": self.library.root_id, "folder": folder, "name": name, "size": size,
                      "sha256": checksum, "mime": mime}
            with _UPLOAD_LOCK, machine_file_lock(directory / (operation_key + ".lock"), timeout=30):
                normalized_name = name_key(name)
                name_lock = _digest(f"{folder}\0{normalized_name}")
                with machine_file_lock(directory / (name_lock + ".name.lock"), timeout=30):
                    if self._folder(folder_selection) != folder:
                        raise MediaChanged("Selected upload folder changed")
                    if record.exists():
                        if not _plain_file(record):
                            raise MediaUnavailable("Unsafe upload receipt")
                        try:
                            state = json.loads(record.read_text(encoding="utf-8"))
                            file_id = state["file_id"]
                            if state["intent"] != intent or not ID_PATTERN.fullmatch(file_id):
                                raise ValueError
                        except (ValueError, TypeError, KeyError, OSError):
                            raise MediaUnavailable("Upload operation has a different or invalid recorded intent") from None
                    else:
                        file_id = self.provider.reserve()
                        if not ID_PATTERN.fullmatch(file_id):
                            raise MediaUnavailable("Drive did not reserve a valid item")
                        state = {"intent": intent, "file_id": file_id, "session": None, "complete": False}
                        _atomic_write(record, json.dumps(state).encode("utf-8"))

                    def save_session(uri):
                        state["session"] = uri
                        _atomic_write(record, json.dumps(state).encode("utf-8"))

                    try:
                        existing = self.provider.get(file_id)
                    except ProviderMissing:
                        existing = None
                    if existing is None:
                        if state.get("complete"):
                            raise MediaChanged("The previously confirmed upload is no longer available")
                        # Drive allows duplicate same-folder names. Avoid creating
                        # one from this library. Existing remote items are never patched.
                        occupied = dict(self.library.discover().occupied_names)
                        if folder not in occupied:
                            raise MediaChanged("Selected upload folder changed")
                        if normalized_name in occupied[folder]:
                            raise MediaUnavailable("Creative name already exists in the selected folder")
                        try:
                            self.provider.create(file_id, folder, name, mime, staged, size, state.get("session"), save_session)
                        except MediaUnavailable:
                            # Timeout/409 may mean the exact reserved file committed.
                            pass
                        existing = self.provider.get(file_id)
                    if (existing.file_id != file_id or existing.trashed or existing.parents != (folder,)
                            or existing.name != name or existing.mime != mime or existing.size != size or existing.sha256 != checksum):
                        raise MediaChanged("Drive did not confirm the intended creative bytes and location")
                    for media in self.library.discover().media:
                        if media.entry == existing:
                            state.update(session=None, complete=True)
                            _atomic_write(record, json.dumps(state).encode("utf-8"))
                            return media
                    raise MediaChanged("Committed creative was not found in the authorized catalog")
