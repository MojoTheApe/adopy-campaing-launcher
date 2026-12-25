"""Explicit, Web-only shared Drive creative configuration.

No credential discovery, desktop OAuth, inherited user credential, or browser
configuration. A dedicated service account must be granted access by the owner.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

from config import paths
from src.meta_campaign_agent.drive_media import MediaUnavailable, SharedDriveLibrary, _plain_file, safe_component
from src.meta_campaign_agent.drive_uploads import DriveUploads
from src.meta_campaign_agent.google_drive_media import GoogleDriveProvider

CONFIG_FILE = "creative_drive.json"
_LOCAL = threading.local()


def _configured():
    if not paths.is_web_child():
        return None
    shared = (os.environ.get("ACL_SHARED_ENV") or "").strip()
    if not shared:
        return None
    folder = Path(shared).parent
    config = folder / CONFIG_FILE
    try:
        config.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise MediaUnavailable("Server Drive creative library configuration is unavailable") from None
    try:
        if not _plain_file(config) or folder.resolve().is_relative_to(paths.PROJECT_ROOT.resolve()):
            raise ValueError
        settings_bytes = config.read_bytes()
        settings = json.loads(settings_bytes.decode("utf-8-sig"))
        if not isinstance(settings, dict) or set(settings) - {"root_id", "shared_drive_id", "credential_file", "allow_upload"}:
            raise ValueError
        if type(settings.get("allow_upload", False)) is not bool:
            raise ValueError
        credential = settings["credential_file"]
        if not safe_component(credential):
            raise ValueError
        credential_path = folder / credential
        if not _plain_file(credential_path):
            raise ValueError
        credential_bytes = credential_path.read_bytes()
        info = json.loads(credential_bytes.decode("utf-8-sig"))
        if (not isinstance(info, dict) or info.get("type") != "service_account"
                or info.get("token_uri") != "https://oauth2.googleapis.com/token"):
            raise ValueError
        fingerprint = hashlib.sha256(settings_bytes + b"\0" + credential_bytes).hexdigest()
        return folder, settings, info, fingerprint
    except (OSError, KeyError, TypeError, ValueError):
        raise MediaUnavailable("Server Drive creative library configuration is unavailable") from None


def _library_and_permissions():
    configured = _configured()
    if configured is None:
        return None
    folder, settings, info, fingerprint = configured
    key = (str(folder.resolve()), fingerprint)
    cached = getattr(_LOCAL, "configured_library", None)
    if cached is not None and cached[0] == key:
        return cached[1]
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        allow_upload = settings.get("allow_upload", False)
        scope = "https://www.googleapis.com/auth/drive" if allow_upload else "https://www.googleapis.com/auth/drive.readonly"
        credentials = service_account.Credentials.from_service_account_info(info, scopes=[scope])
        service = build("drive", "v3", credentials=credentials, cache_discovery=False)
        provider = GoogleDriveProvider(service, drive_id=settings.get("shared_drive_id"))
        library = SharedDriveLibrary(provider, settings["root_id"], folder / "drive-media-cache")
    except Exception:
        raise MediaUnavailable("Server Drive creative library could not be initialized") from None
    result = (library, allow_upload)
    _LOCAL.configured_library = (key, result)
    return result


def web_library() -> SharedDriveLibrary | None:
    result = _library_and_permissions()
    return result[0] if result is not None else None


def web_uploads() -> DriveUploads:
    result = _library_and_permissions()
    if result is None or not result[1]:
        raise MediaUnavailable("Drive creative upload is not enabled on the server")
    return DriveUploads(result[0], result[0].provider)
