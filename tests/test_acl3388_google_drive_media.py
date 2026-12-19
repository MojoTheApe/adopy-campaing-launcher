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


def test_google_resumable_upload_recovers_same_reserved_id_and_progress():
    service = Service()
    uri = "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id=synthetic"
    sessions = []

    class Response(dict):
        status = 308

    class HTTP:
        def request(self, actual, method, body, headers):
            assert actual == uri and method == "PUT" and body == b""
            assert headers["Content-Range"] == "bytes */8"
            return Response(range="bytes=0-3"), b""

    class UploadRequest:
        resumable_uri = None
        resumable_progress = 0
        http = HTTP()
        def next_chunk(self, num_retries):
            assert num_retries == 3 and self.resumable_uri == uri and self.resumable_progress == 4
            return None, {"id": "reserved"}

    def generate(**params):
        assert params == {"count": 1, "space": "drive", "type": "files"}
        return Request({"ids": ["reserved"]})

    def create(**params):
        assert params["body"] == {"id": "reserved", "name": "file.png", "parents": ["folder"], "mimeType": "image/png"}
        assert params["supportsAllDrives"] is True
        assert params["media_body"].resumable() is True
        return UploadRequest()

    service.resource.create = create
    service.resource.generateIds = generate
    provider = GoogleDriveProvider(service, drive_id="shared", download_factory=Download)
    assert provider.reserve() == "reserved"
    provider.create("reserved", "folder", "file.png", "image/png", BytesIO(b"12345678"), 8, uri, sessions.append)
    assert sessions == [uri]
    with pytest.raises(MediaUnavailable):
        provider.create("reserved", "folder", "file.png", "image/png", BytesIO(b"12345678"), 8,
                        "https://example.invalid/upload", sessions.append)
