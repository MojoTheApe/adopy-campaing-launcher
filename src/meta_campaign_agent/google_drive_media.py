"""Google Drive v3 transport for shared media. Network is explicit and injectable."""
from __future__ import annotations

import re
from typing import BinaryIO
from urllib.parse import parse_qs, urlsplit

from src.meta_campaign_agent.drive_media import DriveEntry, ID_PATTERN, MediaUnavailable, ProviderMissing

_FIELDS = "id,name,mimeType,parents,version,size,sha256Checksum,trashed,driveId,imageMediaMetadata(width,height),videoMediaMetadata(width,height)"
_CHUNK = 8 * 1024 * 1024


def _status(exc: Exception) -> int | None:
    return getattr(getattr(exc, "resp", None), "status", None)


def _checked_id(value: str) -> str:
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise MediaUnavailable("Invalid Drive resource selection")
    return value


class GoogleDriveProvider:
    def __init__(self, service, *, drive_id: str | None = None, download_factory=None):
        self.files = service.files()
        self.drive_id = _checked_id(drive_id) if drive_id else None
        if download_factory is None:
            from googleapiclient.http import MediaIoBaseDownload
            download_factory = MediaIoBaseDownload
        self.download_factory = download_factory

    @staticmethod
    def _execute(request):
        try:
            return request.execute(num_retries=3)
        except Exception as exc:
            if _status(exc) == 404:
                raise ProviderMissing("Drive item unavailable") from None
            raise MediaUnavailable("Drive request was not confirmed") from None

    def _entry(self, row: dict) -> DriveEntry:
        if not isinstance(row, dict) or (self.drive_id and row.get("driveId") != self.drive_id):
            raise MediaUnavailable("Drive returned an unexpected resource")
        try:
            size = row.get("size")
            details = row.get("imageMediaMetadata") or row.get("videoMediaMetadata") or {}
            width, height = details.get("width"), details.get("height")
            dimensions = (width, height) if type(width) is int and type(height) is int and width > 0 and height > 0 else None
            return DriveEntry(_checked_id(row["id"]), row["name"], row["mimeType"], tuple(row.get("parents", [])),
                              str(row.get("version", "")), int(size) if size is not None else None,
                              row.get("sha256Checksum", "").lower(), row.get("trashed", False), dimensions)
        except (TypeError, KeyError, ValueError, AttributeError):
            raise MediaUnavailable("Drive returned invalid file metadata") from None

    def get(self, file_id: str) -> DriveEntry:
        return self._entry(self._execute(self.files.get(fileId=_checked_id(file_id), fields=_FIELDS,
                                                         supportsAllDrives=True)))

    def children(self, folder_id: str, page: str | None) -> tuple[list[DriveEntry], str | None]:
        params = {"q": f"'{_checked_id(folder_id)}' in parents and trashed = false", "spaces": "drive",
                  "fields": f"nextPageToken,incompleteSearch,files({_FIELDS})", "pageSize": 100,
                  "supportsAllDrives": True, "includeItemsFromAllDrives": True}
        if self.drive_id:
            params.update(corpora="drive", driveId=self.drive_id)
        else:
            params["corpora"] = "user"
        if page:
            params["pageToken"] = page
        result = self._execute(self.files.list(**params))
        if not isinstance(result, dict) or result.get("incompleteSearch") or not isinstance(result.get("files"), list):
            raise MediaUnavailable("Drive catalog was incomplete")
        return [self._entry(row) for row in result["files"]], result.get("nextPageToken")

    def download(self, file_id: str, sink: BinaryIO) -> None:
        try:
            request = self.files.get_media(fileId=_checked_id(file_id), supportsAllDrives=True)
            downloader = self.download_factory(sink, request, chunksize=_CHUNK)
            done = False
            while not done:
                _, done = downloader.next_chunk(num_retries=3)
        except Exception:
            raise MediaUnavailable("Drive creative download was interrupted") from None

    def reserve(self) -> str:
        result = self._execute(self.files.generateIds(count=1, space="drive", type="files"))
        try:
            return _checked_id(result["ids"][0])
        except (KeyError, TypeError, IndexError):
            raise MediaUnavailable("Drive did not reserve a file identifier") from None

    @staticmethod
    def _session_uri(uri: str) -> str:
        parts = urlsplit(uri)
        query = parse_qs(parts.query)
        if (parts.scheme != "https" or parts.netloc != "www.googleapis.com"
                or parts.path != "/upload/drive/v3/files" or parts.fragment
                or not query.get("upload_id")):
            raise MediaUnavailable("Drive returned an invalid resumable session")
        return uri

    def create(self, file_id: str, folder_id: str, name: str, mime: str, source: BinaryIO,
               size: int, session: str | None, save_session) -> None:
        from googleapiclient.http import MediaIoBaseUpload

        upload = MediaIoBaseUpload(source, mimetype=mime, chunksize=_CHUNK, resumable=True)
        try:
            request = self.files.create(body={"id": _checked_id(file_id), "name": name,
                                             "parents": [_checked_id(folder_id)], "mimeType": mime},
                                        media_body=upload, supportsAllDrives=True, fields=_FIELDS)
            if session:
                uri = self._session_uri(session)
                response, _ = request.http.request(uri, method="PUT", body=b"", headers={
                    "Content-Length": "0", "Content-Range": f"bytes */{size}"})
                status = int(response.status)
                if status in (200, 201):
                    return  # Caller independently verifies metadata and content.
                if status == 308:
                    received = response.get("range")
                    match = re.fullmatch(r"bytes=0-(\d+)", received) if received else None
                    if received and not match:
                        raise MediaUnavailable("Invalid Drive upload progress")
                    progress = int(match.group(1)) + 1 if match else 0
                    if progress >= size:
                        raise MediaUnavailable("Invalid Drive upload progress")
                    request.resumable_uri = uri
                    request.resumable_progress = progress
                elif status == 404:
                    save_session(None)  # Expired session, recreate the same reserved ID.
                else:
                    raise MediaUnavailable("Drive upload recovery was not confirmed")
            response = None
            while response is None:
                try:
                    _, response = request.next_chunk(num_retries=3)
                finally:
                    if request.resumable_uri:
                        save_session(self._session_uri(request.resumable_uri))
        except Exception:
            raise MediaUnavailable("Drive upload was not confirmed; retry the same operation") from None
