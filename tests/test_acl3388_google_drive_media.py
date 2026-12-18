from io import BytesIO

import pytest

from src.meta_campaign_agent.drive_media import MediaUnavailable
from src.meta_campaign_agent.google_drive_media import GoogleDriveProvider


class Request:
    def __init__(self, result):
        self.result = result

    def execute(self, *, num_retries):
        assert num_retries == 3
        return self.result


class Files:
    def __init__(self):
        self.calls = []
        self.incomplete = False
        self.row = {"id": "media", "name": "sample.png", "mimeType": "image/png", "parents": ["folder"],
                    "version": "42", "size": "8", "sha256Checksum": "a" * 64, "driveId": "shared"}

    def get(self, **params):
        self.calls.append(("get", params))
        return Request(self.row)

    def list(self, **params):
        self.calls.append(("list", params))
        return Request({"files": [self.row], "nextPageToken": "next", "incompleteSearch": self.incomplete})

    def get_media(self, **params):
        self.calls.append(("download", params))
        return Request({})


class Service:
    def __init__(self):
        self.resource = Files()

    def files(self):
        return self.resource


class Download:
    def __init__(self, sink, request, chunksize):
        self.sink = sink
        self.chunksize = chunksize
        self.count = 0

    def next_chunk(self, *, num_retries):
        assert num_retries == 3 and self.chunksize == 8 * 1024 * 1024
        self.count += 1
        self.sink.write(b"part")
        return None, self.count == 2


def test_google_provider_confines_queries_and_shared_drive_flags():
    service = Service()
    provider = GoogleDriveProvider(service, drive_id="shared", download_factory=Download)
    item = provider.get("media")
    assert item.size == 8 and item.version == "42" and item.sha256 == "a" * 64
    rows, next_page = provider.children("folder", "prior")
    assert rows == [item] and next_page == "next"
    params = service.resource.calls[-1][1]
    assert params["q"] == "'folder' in parents and trashed = false"
    assert params["corpora"] == "drive" and params["driveId"] == "shared"
    assert params["supportsAllDrives"] and params["includeItemsFromAllDrives"] and params["pageToken"] == "prior"
    assert "sha256Checksum" in params["fields"]
    with pytest.raises(MediaUnavailable):
        provider.children("folder' or true", None)
    assert len(service.resource.calls) == 2
    sink = BytesIO()
    provider.download("media", sink)
    assert sink.getvalue() == b"partpart"
    assert service.resource.calls[-1] == ("download", {"fileId": "media", "supportsAllDrives": True})


def test_google_provider_rejects_incomplete_or_foreign_drive():
    service = Service()
    provider = GoogleDriveProvider(service, drive_id="shared", download_factory=Download)
    service.resource.incomplete = True
    with pytest.raises(MediaUnavailable):
        provider.children("folder", None)
    service.resource.incomplete = False
    service.resource.row["driveId"] = "other"
    with pytest.raises(MediaUnavailable):
        provider.get("media")
