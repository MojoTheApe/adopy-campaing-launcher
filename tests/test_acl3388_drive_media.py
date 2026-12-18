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



def test_catalog_pairing_work_is_scoped_to_the_number(tmp_path, monkeypatch):
    from src.fb_ads_rpa import creative_pairing
    from src.meta_campaign_agent.drive_media import catalog_rows

    provider = FakeProvider()
    for i in range(20):
        for role in ("post", "story"):
            file_id = f"pair-{i}-{role}"
            provider.entries[file_id] = asset(file_id, f"campaign_{1000+i}_{role}.png", "a")
    original = creative_pairing.plan
    candidate_counts = []

    def tracked_plan(chosen, candidates, size_of):
        candidate_counts.append(len(candidates))
        return original(chosen, candidates, size_of)

    monkeypatch.setattr(creative_pairing, "plan", tracked_plan)
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    rows = catalog_rows(library.discover())
    assert len(rows) == 42
    assert len(candidate_counts) == 42
    assert max(candidate_counts) == 2
    paired = [row for row in rows if row.get("vertical_partner")]
    assert len(paired) == 20


def test_catalog_pairing_uses_reported_size_to_rank_equal_dimensions(tmp_path):
    from src.meta_campaign_agent.drive_media import catalog_rows

    provider = FakeProvider()
    for file_id, name, data, dimensions in (
        ("main", "ad_123_post.png", b"main", (100, 100)),
        ("thin", "ad_123_a_story.png", b"thin", (90, 160)),
        ("heavy", "ad_123_z_story.png", b"heavier-content", (90, 160)),
    ):
        provider.entries[file_id] = replace(asset(file_id, name, "a", data), dimensions=dimensions)
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    rows = catalog_rows(library.discover())
    main = next(row for row in rows if row["filename"] == "ad_123_post.png")
    heavy = next(row for row in rows if row["filename"] == "ad_123_z_story.png")
    assert main["vertical_partner"] == heavy["selection"]
