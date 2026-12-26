"""ACL-3521: a person's own Google Drive on the Web version, read-only.

Every employee has a separate process and folder on the server, so the access saved here belongs to one person and no
code in another person's process can reach it. The feature is off until the owner puts the Google OAuth client of the
site (`google_drive_client.json`, type "web") next to the shared settings.

A file is chosen, saved and published by `gdrive:<file id>.<start of its SHA-256>/<name>`: exactly that content of
exactly that file, or nothing. It is never looked up by name.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
from concurrent.futures import Future, TimeoutError as NotYet
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests

from config import paths, token_vault
from src.meta_campaign_agent.drive_media import (
    FOLDER_MIME, ID_PATTERN, Catalog, DriveEntry, Media, MediaChanged, MediaUnavailable, ProviderMissing,
    SharedDriveLibrary, _hash_file, _is_media, _pair_group, _plain_directory, _plain_file, _valid_metadata, name_key,
    safe_component,
)
from src.meta_campaign_agent.google_drive_media import _FIELDS, GoogleDriveProvider

log = logging.getLogger(__name__)

PREFIX = "gdrive:"
CLIENT_FILE = "google_drive_client.json"
TOKEN_FILE = "google_drive_access.bin"
CACHE_DIR = "my-drive-cache"
CALLBACK = "/drive/callback"
ORIGIN_ENV = "ACL_WEB_PUBLIC_ORIGIN"
SCOPES = ("openid", "email", "https://www.googleapis.com/auth/drive.readonly")
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"

DAYS = 180              # single files shared or changed since then; folders are always read
MAX_FOLDERS, MAX_FILES, BATCH = 3000, 20000, 40
LIST_WAIT_S = 12.0      # the page gives up after 30, the shared folders of the server may take 8
REFRESH_WAIT_S = 2.0    # a list is already known
FRESH_S = 30.0
PREVIEW_S = 60.0
KEEP_COPIES_S = 14 * 86400
KEEP_AFTER_DISCONNECT_S = 3600.0        # a publish that already runs may need its files
SIGN_IN_S = 600
ROOT = "shared-with-me"
_SELECTION = re.compile(r"gdrive:([A-Za-z0-9_-]{1,200})\.([0-9a-f]{16})/(.+)")


class SignInError(RuntimeError):
    """Text for the person who connects their Drive."""


class NotConnected(MediaUnavailable):
    pass


_lock = threading.Lock()
_pending: dict[str, tuple[str, float]] = {}     # state → (PKCE verifier, when it expires)
_scan: Future | None = None
_last: tuple[float, Catalog] | None = None
_generation = 0         # changes with the connected account: an older listing is dropped
_previews: dict[str, tuple[Path, float, tuple | None]] = {}
_local = threading.local()


# ── settings ─────────────────────────────────────────────────────────────────

def _user() -> str:
    return (os.environ.get("ACL_WEB_USER") or "").strip().lower()


def _client() -> dict | None:
    """The site's OAuth client; None when the owner has not set it up or this is not the Web version."""
    shared = (os.environ.get("ACL_SHARED_ENV") or "").strip()
    if not paths.is_web_child() or not shared:
        return None
    path = Path(shared).parent / CLIENT_FILE
    if not path.exists():
        return None
    try:
        if not _plain_file(path):
            raise ValueError
        web = json.loads(path.read_text(encoding="utf-8-sig"))["web"]
        origin = (os.environ.get(ORIGIN_ENV) or "").rstrip("/")
        redirect = origin + CALLBACK
        if urlsplit(origin).scheme != "https" or redirect not in web["redirect_uris"]:
            raise ValueError
        return {"id": str(web["client_id"]), "secret": str(web["client_secret"]), "redirect": redirect}
    except (OSError, ValueError, KeyError, TypeError):
        log.warning("ACL-3521: %s cannot be used for this site", CLIENT_FILE)
        return None


def _folder() -> Path:
    return Path(paths.get_local_config_dir())


def _access() -> dict | None:
    """The saved access of this person. One saved for somebody else, or by another Windows user, does not count."""
    try:
        saved = json.loads(token_vault.unprotect_bytes((_folder() / TOKEN_FILE).read_bytes()))
        return saved if saved["user"] == _user() and saved["refresh_token"] else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, token_vault.VaultError):
        log.warning("ACL-3521: the saved Google Drive access cannot be opened")
        return None


def state() -> str:
    """`off` — not set up here, `connect` — the person has not connected, `on`."""
    if _client() is None:
        return "off"
    return "on" if _access() else "connect"


# ── connect and disconnect ───────────────────────────────────────────────────

def sign_in_url() -> str:
    client = _client()
    if client is None:
        raise SignInError("Google Drive is not set up on this site. Tell the admin.")
    key, verifier, now = secrets.token_urlsafe(32), secrets.token_urlsafe(64), time.monotonic()
    with _lock:
        for old in [k for k, (_, until) in _pending.items() if until < now]:
            del _pending[old]
        while len(_pending) >= 5:
            _pending.pop(next(iter(_pending)))
        _pending[key] = (verifier, now + SIGN_IN_S)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return AUTH_URL + "?" + urlencode({
        "client_id": client["id"], "redirect_uri": client["redirect"], "response_type": "code",
        "scope": " ".join(SCOPES), "state": key, "code_challenge": challenge, "code_challenge_method": "S256",
        "access_type": "offline", "prompt": "consent", "login_hint": _user()})


def finish_sign_in(state_key: str, code: str, error: str = "") -> None:
    """Google sent the person back. Only a sign-in started in this workspace, for its own address, is saved."""
    with _lock:
        verifier, until = _pending.pop(state_key or "", ("", 0.0))
    if not verifier or until < time.monotonic():
        raise SignInError("This sign-in has expired. Close this tab and connect Google Drive again.")
    if error or not code:
        raise SignInError("Google Drive was not connected: access was not given.")
    client = _client()
    if client is None:
        raise SignInError("Google Drive is not set up on this site. Tell the admin.")
    try:
        answer = requests.post(TOKEN_URL, timeout=20, data={
            "code": code, "client_id": client["id"], "client_secret": client["secret"],
            "redirect_uri": client["redirect"], "grant_type": "authorization_code", "code_verifier": verifier})
        data = answer.json() if answer.status_code == 200 else {}
        refresh, granted = data.get("refresh_token"), str(data.get("scope", "")).split()
        email = _email_of(data["id_token"], client["id"]) if data.get("id_token") else ""
    except Exception as exc:  # noqa: BLE001 - never show or log what Google answered
        log.warning("ACL-3521: Google sign-in failed: %s", type(exc).__name__)
        raise SignInError("Google did not confirm the sign-in. Try again.") from None
    if not refresh or not email:
        raise SignInError("Google did not confirm the sign-in. Try again.")
    # A refused access is dropped, not revoked: Google would end every access that person gave to this project.
    if email != _user():
        raise SignInError("Choose your own work account at Google: the one you use for this site.")
    if SCOPES[-1] not in granted:
        raise SignInError("Google Drive was not connected: tick the box that lets this site see your Drive files.")
    saved = json.dumps({"user": email, "refresh_token": refresh}).encode()
    try:
        paths._atomic_write(_folder() / TOKEN_FILE, token_vault.protect_bytes(saved))
    except (OSError, token_vault.VaultError):
        raise SignInError("The server could not save the access. Tell the admin.") from None
    _forget_listing()


def _email_of(id_token: str, client_id: str) -> str:
    from google.auth.transport.requests import Request
    from google.oauth2 import id_token as verifier

    claims = verifier.verify_oauth2_token(id_token, Request(), client_id, clock_skew_in_seconds=10)
    return str(claims.get("email") or "").strip().lower() if claims.get("email_verified") else ""


def _revoke(token: str) -> bool:
    try:
        return requests.post(REVOKE_URL, data={"token": token}, timeout=10).status_code == 200
    except requests.RequestException:
        return False


def disconnect() -> bool:
    """Remove the access and the copied files. False: Google did not confirm that the access was revoked."""
    saved, file = _access(), _folder() / TOKEN_FILE
    existed = file.exists()
    file.unlink(missing_ok=True)
    _forget_listing()
    drop_copies(KEEP_AFTER_DISCONNECT_S)
    return _revoke(saved["refresh_token"]) if saved else not existed


def _forget_listing() -> None:
    global _scan, _last, _generation
    with _lock:
        _scan, _last = None, None
        _generation += 1
        _previews.clear()


# ── files ────────────────────────────────────────────────────────────────────

def _selection(entry: DriveEntry) -> str:
    return f"{PREFIX}{entry.file_id}.{entry.sha256[:16]}/{entry.name}"


class _Provider(GoogleDriveProvider):
    def search(self, query: str, fields: str = _FIELDS):
        page, seen = None, set()
        while True:
            params = {"q": query, "spaces": "drive", "corpora": "user", "pageSize": 1000,
                      "fields": f"nextPageToken,incompleteSearch,files({fields})",
                      "supportsAllDrives": True, "includeItemsFromAllDrives": True}
            if page:
                params["pageToken"] = page
            result = self._execute(self.files.list(**params))
            if not isinstance(result, dict) or result.get("incompleteSearch") or not isinstance(result.get("files"), list):
                raise MediaUnavailable("Drive catalog was incomplete")
            yield from result["files"]
            page = result.get("nextPageToken")
            if not page:
                return
            if page in seen:
                raise MediaUnavailable("Creative catalog pagination did not complete")
            seen.add(page)


class MyDrive(SharedDriveLibrary):
    """The checks and the verified copies of the shared library, for the files shared with one person."""

    def __init__(self, provider: _Provider, cache_root: Path):
        super().__init__(provider, ROOT, cache_root)

    def discover(self) -> Catalog:
        since = (datetime.now(timezone.utc) - timedelta(days=DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
        names: dict[str, str] = {}              # folder id → name
        parent: dict[str, str] = {}             # folder id → folder id
        files: dict[str, DriveEntry] = {}
        omitted, complete = 0, True
        shared = self.provider.search("sharedWithMe = true and trashed = false", _FIELDS + ",sharedWithMeTime,modifiedTime")
        dated = [(max(str(r.get("sharedWithMeTime") or ""), str(r.get("modifiedTime") or "")), r) for r in shared]
        for date, row in sorted(dated, key=lambda item: item[0], reverse=True):     # a limit leaves out the oldest
            entry = self.provider._entry(row)
            if entry.mime == FOLDER_MIME and len(names) >= MAX_FOLDERS // 2:
                complete = False                # the other half is for the folders inside
            elif entry.mime == FOLDER_MIME:
                names[entry.file_id], parent[entry.file_id] = entry.name, ROOT
            elif _is_media(entry) and date >= since:
                files[entry.file_id] = replace(entry, parents=(ROOT,))
        level = list(names)
        while level:
            below = []
            for start in range(0, len(level), BATCH):
                batch = level[start:start + BATCH]
                query = " or ".join(f"'{folder}' in parents" for folder in batch)
                for row in self.provider.search(
                        f"trashed = false and ({query}) and (mimeType = '{FOLDER_MIME}' or mimeType contains 'image/'"
                        " or mimeType contains 'video/')"):
                    entry = self.provider._entry(row)
                    holder = next((p for p in entry.parents if p in names), None)
                    if holder is None:
                        omitted += 1
                    elif entry.mime == FOLDER_MIME:
                        # A folder shared on its own may also be inside another shared one: show it there.
                        if entry.file_id not in names:
                            names[entry.file_id] = entry.name
                            below.append(entry.file_id)
                        if parent.get(entry.file_id, ROOT) == ROOT and not _inside(parent, holder, entry.file_id):
                            parent[entry.file_id] = holder
                    elif _is_media(entry):
                        files[entry.file_id] = replace(entry, parents=(holder,))
            if len(names) > MAX_FOLDERS or len(files) > MAX_FILES:
                complete = False
                break
            level = below
        labels = _labels(names, parent)
        media = []
        for entry in files.values():
            if safe_component(entry.name) and _valid_metadata(entry):
                media.append(Media(entry, labels.get(entry.parents[0], ""), _selection(entry)))
            else:
                omitted += 1
        media.sort(key=lambda item: (item.relative_path.casefold(), item.selection))
        return Catalog(tuple(media), omitted, (), (), 0 if complete else 1)

    def _current(self, selection: str) -> Media:
        match = _SELECTION.fullmatch(selection or "")
        if match is None or not safe_component(match.group(3)):
            raise MediaChanged("Select a current Drive creative")
        try:
            entry = self.provider.get(match.group(1))
        except ProviderMissing:
            raise MediaChanged("This creative is not shared with your Google account, or it was removed") from None
        if entry.trashed or not _is_media(entry) or not _valid_metadata(entry) or _selection(entry) != selection:
            raise MediaChanged("Creative was replaced, renamed or removed in Google Drive; select it again")
        # Google raises `version` for a comment or a new reader too; the content is what the selection names.
        return Media(replace(entry, version="", dimensions=None), "", selection)

    def _members(self, selected: Media) -> list[Media]:
        """The file and the files that make a story pair with it in its folder."""
        found, page = {selected.selection: selected}, None
        while selected.entry.parents:           # none: shared as a single file
            entries, page = self.provider.children(selected.entry.parents[0], page)
            for entry in entries:
                if entry.parents and _is_media(entry) and _valid_metadata(entry) and safe_component(entry.name):
                    item = Media(entry, "", _selection(entry))
                    if _pair_group(item) == _pair_group(selected):
                        found.setdefault(item.selection, item)
            if not page:
                break
        return list(found.values())

    def resolve_bundle(self, selection: str) -> Path:
        """A folder of its own for exactly these versions, so a replaced or removed story never stays beside the post."""
        members = self._members(self._current(selection))
        if len({name_key(item.entry.name) for item in members}) != len(members):
            raise MediaChanged("Creative pair has duplicate names in the selected folder")
        copies = {item.selection: self.resolve(item.selection) for item in members}
        if len(copies) == 1:
            return copies[selection]
        folder = self.cache_root / ("pair-" + hashlib.sha256("\n".join(sorted(copies)).encode()).hexdigest()[:32])
        _plain_directory(folder)
        for item in members:
            try:
                os.link(copies[item.selection], folder / item.entry.name)
            except FileExistsError:
                if not _plain_file(folder / item.entry.name) \
                        or _hash_file(folder / item.entry.name) != (item.entry.size, item.entry.sha256):
                    raise MediaUnavailable("Creative pair cache entry is damaged") from None
            except OSError:
                raise MediaUnavailable("Could not prepare verified creative pair") from None
        return folder / copies[selection].name


def _inside(parent: dict[str, str], folder: str, ancestor: str) -> bool:
    for _ in range(len(parent) + 1):
        if folder == ancestor:
            return True
        if folder not in parent:
            return False
        folder = parent[folder]
    return True


def _labels(names: dict[str, str], parent: dict[str, str]) -> dict[str, str]:
    """A readable path for every folder; folders with the same name in one place are numbered."""
    own: dict[str, str] = {}
    used: set[tuple[str, str]] = set()
    for folder in sorted(names, key=lambda f: (str(names[f]).casefold(), f)):
        name = str(names[folder]).replace("/", "_").replace("\\", "_").strip() or "Folder"
        shown_name, count = name, 1
        while (parent[folder], shown_name.casefold()) in used:
            count += 1
            shown_name = f"{name} ({count})"
        used.add((parent[folder], shown_name.casefold()))
        own[folder] = shown_name

    def path(folder: str) -> str:
        parts = []
        while folder in own:
            parts.append(own[folder])
            folder = parent[folder]
        return "/".join(reversed(parts))

    return {folder: path(folder) for folder in names}


def library() -> MyDrive:
    client, access = _client(), _access()
    if client is None or access is None:
        raise NotConnected("Connect Google Drive to use this creative")
    key = hashlib.sha256(json.dumps([client, access]).encode()).hexdigest()
    cached = getattr(_local, "library", None)       # the Google client is not safe to share between threads
    if cached is None or cached[0] != key:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        credentials = Credentials(None, refresh_token=access["refresh_token"], token_uri=TOKEN_URL,
                                  client_id=client["id"], client_secret=client["secret"], scopes=[SCOPES[-1]])
        service = build("drive", "v3", credentials=credentials, cache_discovery=False)
        cached = _local.library = (key, MyDrive(_Provider(service), _folder() / CACHE_DIR))
    return cached[1]


def _run(done: Future, generation: int) -> None:
    global _scan, _last
    try:
        catalog = library().discover()
    except BaseException as exc:  # noqa: BLE001 - handed to the request that waits
        with _lock:
            if _scan is done:
                _scan = None
        done.set_exception(exc)
        return
    with _lock:
        if _generation == generation:
            _last = (time.monotonic(), catalog)
            if _scan is done:
                _scan = None
    done.set_result(catalog)
    drop_copies(KEEP_COPIES_S)


def listing() -> tuple[Catalog | None, str]:
    """The catalog and a note for the person. None: not known now, so the page keeps the files it has."""
    global _scan
    with _lock:
        last, generation = _last, _generation
        if last is not None and time.monotonic() - last[0] < FRESH_S:
            return last[1], ""
        done = _scan
        if done is None:
            done = Future()
            threading.Thread(target=_run, args=(done, generation), name="acl-my-drive", daemon=True).start()
            _scan = done
    try:
        return done.result(LIST_WAIT_S if last is None else REFRESH_WAIT_S), ""
    except NotYet:
        if last is not None:
            return last[1], ""
        note = "Google Drive is still loading. Open the list again in a minute."
    except Exception as exc:  # noqa: BLE001 - the other creatives must still be listed
        log.warning("ACL-3521: Google Drive could not be listed: %s", type(exc).__name__)
        note = "Google Drive does not answer. If this stays, disconnect and connect it again."
    return (last[1] if last is not None else None), note


def exists(selection: str) -> bool:
    library()._current(selection)
    return True


def resolve(selection: str, *, bundle: bool = False) -> Path:
    """The verified copy of exactly this file. A preview asks for a video many times, so for it an answer of the last
    minute is enough; publishing (`bundle`, with the story files) checks everything again."""
    drive = library()
    if not bundle:
        with _lock:
            path, checked, mark = _previews.get(selection, (None, 0.0, None))
        if path is not None and time.monotonic() - checked < PREVIEW_S and _mark(path) == mark:
            return path
    path = drive.resolve_bundle(selection) if bundle else drive.resolve(selection)
    try:
        os.utime(path.parent)
    except OSError:
        pass
    if not bundle:
        with _lock:
            if len(_previews) > 200:
                _previews.clear()
            _previews[selection] = (path, time.monotonic(), _mark(path))
    return path


def _mark(path: Path) -> tuple | None:
    try:
        info = path.stat()
        return info.st_size, info.st_mtime_ns
    except OSError:
        return None


def drop_copies(unused_s: float) -> None:
    """Copies nobody used for this long. They can be taken from Drive again."""
    try:
        for folder in (_folder() / CACHE_DIR).iterdir():
            if folder.is_dir() and time.time() - folder.stat().st_mtime > unused_s:
                shutil.rmtree(folder, ignore_errors=True)
    except OSError:
        pass
