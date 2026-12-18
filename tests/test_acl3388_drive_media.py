"""Synthetic scope, version and media verification tests for ACL-3388."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib

import pytest

from src.meta_campaign_agent.drive_media import (
    DriveEntry, FOLDER_MIME, SHORTCUT_MIME, MediaChanged, MediaUnavailable, SharedDriveLibrary,
)


def folder(file_id, name, parent=None):
    return DriveEntry(file_id, name, FOLDER_MIME, (parent,) if parent else ())


def asset(file_id, name, parent, data=b"synthetic", version="1"):
    return DriveEntry(file_id, name, "image/png", (parent,), version, len(data), hashlib.sha256(data).hexdigest())


class FakeProvider:
    def __init__(self):
        self.root = folder("root", "root")
        self.entries = {"root": self.root, "a": folder("a", "A", "root"), "b": folder("b", "B", "root"),
                        "image-a": asset("image-a", "image.png", "a"), "image-b": asset("image-b", "image.png", "b")}
        self.data = {"image-a": b"synthetic", "image-b": b"synthetic"}
        self.downloads = 0
        self.fail = False

    def get(self, file_id):
        if self.fail:
            raise MediaUnavailable("provider unavailable")
        return self.entries[file_id]

    def children(self, folder_id, page):
        selected = sorted([entry for entry in self.entries.values() if folder_id in entry.parents], key=lambda e: e.file_id)
        offset = int(page or "0")
        return selected[offset:offset + 1], str(offset + 1) if offset + 1 < len(selected) else None

    def download(self, file_id, sink):
        self.downloads += 1
        sink.write(self.data[file_id])


def test_rooted_catalog_page_and_duplicate_basenames(tmp_path):
    provider = FakeProvider()
    provider.entries["outside"] = asset("outside", "outside.png", "outside-root")
    provider.entries["shortcut"] = DriveEntry("shortcut", "outside", SHORTCUT_MIME, ("root",))
    provider.entries["unsafe"] = asset("unsafe", "../bad.png", "root")
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    result = library.discover()
    assert [item.relative_path for item in result.media] == ["A/image.png", "B/image.png"]
    assert len({item.selection for item in result.media}) == 2
    assert result.omitted == 2
    assert not (tmp_path / "cache").exists()


def test_verified_atomic_cache_and_concurrent_reads(tmp_path):
    provider = FakeProvider()
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    selected = library.discover().media[0].selection
    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(library.resolve, [selected] * 4))
    assert len(set(paths)) == 1
    assert paths[0].read_bytes() == b"synthetic"
    assert list((tmp_path / "cache").rglob("*.part")) == []
    assert list(paths[0].parent.iterdir()) == [paths[0]]
    provider.fail = True
    with pytest.raises(MediaUnavailable):
        library.resolve(selected)


def test_changed_media_or_failed_download_never_exposes_partial_file(tmp_path):
    provider = FakeProvider()
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    selection = library.discover().media[0].selection
    provider.data["image-a"] = b"corrupt"
    with pytest.raises(MediaChanged):
        library.resolve(selection)
    assert not list((tmp_path / "cache").rglob("*.png"))
    assert not list((tmp_path / "cache").rglob("*.part"))
    provider.data["image-a"] = b"synthetic"
    resolved = library.resolve(selection)
    provider.entries["image-a"] = replace(provider.entries["image-a"], version="2")
    with pytest.raises(MediaChanged):
        library.resolve(selection)
    assert resolved.read_bytes() == b"synthetic"
    newest = library.discover().media[0].selection
    assert newest != selection
    provider.entries["image-a"] = replace(provider.entries["image-a"], parents=("outside",))
    with pytest.raises(MediaChanged):
        library.resolve(newest)


def test_provider_changes_during_download(tmp_path):
    provider = FakeProvider()
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    selection = library.discover().media[0].selection
    original = provider.download
    def download(file_id, sink):
        original(file_id, sink)
        provider.entries[file_id] = replace(provider.entries[file_id], version="2")
    provider.download = download
    with pytest.raises(MediaChanged):
        library.resolve(selection)
    assert not list((tmp_path / "cache").rglob("*.png"))


def test_selection_blocks_path_and_raw_provider_id(tmp_path):
    provider = FakeProvider()
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    for bad in ["../../file.png", "image-a", "drive:bad"]:
        with pytest.raises(MediaChanged):
            library.resolve(bad)
    assert not (tmp_path / "cache").exists()

def test_damaged_cache_never_serves_or_replaces_existing_file(tmp_path):
    provider = FakeProvider()
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    selected = library.discover().media[0].selection
    resolved = library.resolve(selected)
    resolved.write_bytes(b"damaged")
    with pytest.raises(MediaUnavailable):
        library.resolve(selected)
    assert resolved.read_bytes() == b"damaged"
    assert not list((tmp_path / "cache").rglob("*.part"))
