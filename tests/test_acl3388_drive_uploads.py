from io import BytesIO
from dataclasses import replace

import pytest

from src.meta_campaign_agent.drive_media import FOLDER_MIME, SHORTCUT_MIME, MediaChanged, MediaUnavailable, ProviderMissing, SharedDriveLibrary
from src.meta_campaign_agent.drive_uploads import DriveUploads, folder_choices
from tests.test_acl3388_drive_media import FakeProvider, asset

PNG = b"\x89PNG\r\n\x1a\nsynthetic-image"
OP = "0" * 32


class UploadFixture(FakeProvider):
    def __init__(self):
        super().__init__()
        self.reserved = 0
        self.creates = []
        self.interruption = None

    def get(self, file_id):
        if file_id not in self.entries:
            raise ProviderMissing("not found")
        return super().get(file_id)

    def reserve(self):
        self.reserved += 1
        return f"new-{self.reserved}"

    def create(self, file_id, folder_id, name, mime, source, size, session, save_session):
        self.creates.append((file_id, session))
        save_session("synthetic-session")
        if self.interruption == "before":
            self.interruption = None
            raise MediaUnavailable("interrupted")
        data = source.read()
        assert len(data) == size
        self.entries[file_id] = replace(asset(file_id, name, folder_id, data), mime=mime)
        self.data[file_id] = data
        if self.interruption == "after":
            self.interruption = None
            raise MediaUnavailable("confirmation lost")


def setup(tmp_path):
    provider = UploadFixture()
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    uploads = DriveUploads(library, provider)
    target = next(folder["selection"] for folder in folder_choices(library) if folder["folder"] == "A")
    return provider, library, uploads, target


def test_upload_resumes_same_reserved_id_after_interruption(tmp_path):
    provider, library, uploads, target = setup(tmp_path)
    provider.interruption = "before"
    with pytest.raises(MediaUnavailable):
        uploads.upload(OP, target, "new.png", BytesIO(PNG))
    assert len(library.discover().media) == 2
    committed = uploads.upload(OP, target, "new.png", BytesIO(PNG))
    assert committed.relative_path == "A/new.png"
    assert provider.reserved == 1 and provider.creates == [("new-1", None), ("new-1", "synthetic-session")]
    assert library.resolve(committed.selection).read_bytes() == PNG
    assert uploads.upload(OP, target, "new.png", BytesIO(PNG)) == committed
    assert len(provider.creates) == 2
    with pytest.raises(MediaUnavailable):
        uploads.upload(OP, target, "new.png", BytesIO(PNG + b"changed"))
    assert len(library.discover().media) == 3


def test_lost_commit_confirmation_is_reconciled_without_duplicate(tmp_path):
    provider, library, uploads, target = setup(tmp_path)
    provider.interruption = "after"
    first = uploads.upload(OP, target, "new.png", BytesIO(PNG))
    assert uploads.upload(OP, target, "new.png", BytesIO(PNG)) == first
    assert provider.reserved == 1 and len(provider.creates) == 1
    with pytest.raises(MediaUnavailable):
        uploads.upload("1" * 32, target, "new.png", BytesIO(PNG))
    assert len(provider.creates) == 1
    del provider.entries[first.entry.file_id]
    with pytest.raises(MediaChanged):
        uploads.upload(OP, target, "new.png", BytesIO(PNG))
    assert len(provider.creates) == 1


def test_reject_invalid_folder_filename_and_signature_before_provider_create(tmp_path):
    provider, _, uploads, target = setup(tmp_path)
    for folder, name, data in [("outside", "new.png", PNG), (target, "../new.png", PNG),
                               (target, "new.png", b"<html>bad</html>")]:
        with pytest.raises((MediaUnavailable, MediaChanged)):
            uploads.upload(OP, folder, name, BytesIO(data))
    assert provider.creates == [] and provider.reserved == 0

def test_upload_folder_moved_outside_root_prevents_resume(tmp_path):
    provider, library, uploads, target = setup(tmp_path)
    provider.interruption = "before"
    with pytest.raises(MediaUnavailable):
        uploads.upload(OP, target, "move.png", BytesIO(PNG))
    provider.entries["a"] = replace(provider.entries["a"], parents=("outside",))
    with pytest.raises(MediaChanged):
        uploads.upload(OP, target, "move.png", BytesIO(PNG))
    assert provider.reserved == 1
    assert len(provider.creates) == 1
    assert all(item.entry.name != "move.png" for item in library.discover().media)



@pytest.mark.parametrize("change", [
    {"mime": "text/plain"},
    {"mime": FOLDER_MIME},
    {"mime": SHORTCUT_MIME},
    {"sha256": ""},
    {"parents": ("a", "other")},
])
def test_upload_refuses_name_of_non_catalog_live_child(tmp_path, change):
    provider, library, uploads, target = setup(tmp_path)
    provider.entries["collision"] = replace(asset("collision", "Existing.png", "a", PNG), **change)
    # The duplicate is never a selectable creative, but its name is occupied.
    assert all(item.entry.file_id != "collision" for item in library.discover().media)
    with pytest.raises(MediaUnavailable, match="name already exists"):
        uploads.upload(OP, target, "existing.png", BytesIO(PNG))
    assert provider.creates == []


def test_upload_name_comparison_normalizes_unicode_and_exact_folder(tmp_path):
    provider, library, uploads, target = setup(tmp_path)
    provider.entries["collision"] = replace(asset("collision", "Cafe\u0301.png", "a", PNG), sha256="")
    with pytest.raises(MediaUnavailable, match="name already exists"):
        uploads.upload(OP, target, "Caf\u00e9.png", BytesIO(PNG))
    assert provider.creates == []
    provider.entries["collision"] = replace(provider.entries["collision"], parents=("b",))
    assert uploads.upload(OP, target, "Caf\u00e9.png", BytesIO(PNG)).relative_path == "A/Caf\u00e9.png"


def test_upload_incomplete_folder_pagination_fails_before_create(tmp_path):
    provider, _, uploads, target = setup(tmp_path)
    original = provider.children

    def repeated_page(folder_id, page):
        if folder_id == "a":
            return [], "repeated"
        return original(folder_id, page)

    provider.children = repeated_page
    with pytest.raises(MediaUnavailable, match="pagination"):
        uploads.upload(OP, target, "new.png", BytesIO(PNG))
    assert provider.creates == [] and provider.reserved == 0
