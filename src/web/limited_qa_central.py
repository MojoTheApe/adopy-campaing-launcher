"""Authenticated Hub provisioning; one protected snapshot, never partial env edits.

A first 404 preserves legacy setup. Once managed, invalid/revoked configuration
blocks duplication instead of falling back to DEV. Offline snapshots last at
most 24 hours and only for the same, still valid Hub session and origin.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from urllib.parse import urlsplit

from config import paths, token_vault

FILE_NAME = "limited_qa_central.json"
MAX_AGE = 86400
MAX_BYTES = 80 * 1024
_blocked: set[str] = set()
ERROR = "LP duplication is disabled: refresh your Hub sign-in and central PROD configuration."


def _path() -> Path:
    return Path(paths.get_local_config_dir()) / FILE_NAME


def _identity(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def validate(data: object) -> dict:
    from src.web.limited_qa import _parse_prod_requesters

    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError(ERROR)
    if data.get("environment") != "prod" or type(data.get("enabled")) is not bool:
        raise ValueError(ERROR)
    if not data["enabled"]:
        return {"version": 1, "environment": "prod", "enabled": False}
    token = data.get("token")
    if not isinstance(token, str) or not 32 <= len(token) <= 4096 or not token.isascii() or not token.isprintable() or " " in token or token.startswith("__"):
        raise ValueError(ERROR)
    rows = data.get("requesters")
    _parse_prod_requesters(json.dumps({"version": 1, "requesters": rows}, ensure_ascii=False).encode())
    return {"version": 1, "environment": "prod", "enabled": True, "token": token, "requesters": rows}


def read() -> dict | None:
    """None means never centrally managed; every broken managed state fails closed."""
    from src.web import user_accounts

    path = _path()
    if str(path) in _blocked:
        raise ValueError(ERROR)
    if not path.exists():
        return None
    try:
        if path.stat().st_size > MAX_BYTES * 2:
            raise ValueError(ERROR)
        data = json.loads(token_vault.read_secret_text(path))
        key = user_accounts.load_key()
        now = time.time()
        if (not key or data.get("session") != _identity(key)
                or data.get("hub") != user_accounts.hub_url()
                or not now < float(key.rsplit(".", 2)[1])
                or not 0 <= now - data["received_at"] < MAX_AGE):
            raise ValueError(ERROR)
        value = validate(data)
        if not value["enabled"]:
            raise ValueError(ERROR)
        return value
    except Exception:
        raise ValueError(ERROR) from None


def _http(method, url, headers, body):
    import requests

    with requests.get(url, headers=headers, timeout=(3.05, 10), allow_redirects=False, stream=True) as response:
        raw = bytearray()
        for chunk in response.iter_content(8192):
            raw.extend(chunk)
            if len(raw) > MAX_BYTES:
                return 502, {}, None
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        return response.status_code, {}, data


def sync(http, key: str) -> int | None:
    """Called with an existing Hub session, never returns secrets to the browser."""
    from src.web import user_accounts

    http = http or _http
    base = user_accounts.hub_url()
    url = urlsplit(base)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        return
    try:
        status, _headers, data = http("GET", base + "/v1/limited-qa-config",
                                    {"Authorization": f"Bearer {key}", "User-Agent": "acl-dashboard"}, None)
    except Exception:
        return  # last complete snapshot remains usable only until its expiry
    if status == 404 and not _path().exists():
        return 404 if isinstance(data, dict) and data.get("error") == "not configured" else None
    try:
        value = validate(data) if status == 200 else {"version": 1, "environment": "prod", "enabled": False}
    except Exception:
        value = {"version": 1, "environment": "prod", "enabled": False}
    value.update(session=_identity(key), hub=base, received_at=time.time())
    # Atomic protected replacement: credential, mapping and enabled state travel together.
    try:
        _path().parent.mkdir(parents=True, exist_ok=True)
        token_vault.write_secret_text(_path(), json.dumps(value, ensure_ascii=False))
        _blocked.discard(str(_path()))
    except Exception:
        _blocked.add(str(_path()))  # refuse old DEV even if the new snapshot cannot be saved
    return status


def before_submit() -> None:
    """First authenticated dispatch must resolve central setup before using legacy DEV."""
    from src.web import user_accounts

    if _path().exists():
        return  # load_config checks the managed snapshot, including expiry and revocation
    key = user_accounts.load_key()
    if not key:
        return  # legacy installations without a Hub session are not centrally provisioned
    status = sync(None, key)
    if not _path().exists() and status != 404:
        raise ValueError(ERROR)
