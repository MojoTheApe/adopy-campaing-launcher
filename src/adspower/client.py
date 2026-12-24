"""AdsPower Local API (v2) over loopback: state, proxy, start and stop of one profile.

Contract: AdsPower's published Local API collection. Every answer is HTTP 200 with
``{"code": 0, "msg": …, "data": …}``; a non-zero ``code`` is the failure. The key goes only in the
``Authorization`` header, and only to this computer.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

from src.adspower import raw_id

DEFAULT_BASE = "http://127.0.0.1:50325"
#: The key must never leave this computer. ``local.adspower.net`` is AdsPower's own name for loopback.
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "local.adspower.net"})
QUICK_TIMEOUT_S = 10.0
START_TIMEOUT_S = 120.0
#: The profile list is limited to one request a second for the whole application.
RATE_PAUSE_S = 1.1
RATE_TRIES = 4

NOT_RUNNING = "adspower_not_running"
NO_KEY = "adspower_no_key"
REFUSED = "adspower_refused"
NOT_FOUND = "adspower_profile_not_found"
TIMEOUT = "adspower_timeout"

NOT_RUNNING_MESSAGE = ("AdsPower is not running on this computer. Start the AdsPower app, "
                       "then press Open profile again. Nothing was started.")


class AdsPowerError(RuntimeError):
    def __init__(self, message: str, code: str = REFUSED):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ProfileState:
    active: bool
    port: str = ""


@dataclass(frozen=True)
class ProfileInfo:
    profile_id: str
    name: str
    group_id: str
    #: True / False, or None when AdsPower's answer does not say.
    has_proxy: bool | None


def configured() -> bool:
    return bool((os.environ.get("ADSPOWER_API_KEY") or "").strip())


def _base() -> str:
    base = (os.environ.get("ADSPOWER_API_BASE") or DEFAULT_BASE).strip().rstrip("/")
    try:
        parts = urlsplit(base)
        ok = (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS and not parts.username
              and not parts.path and not parts.query and parts.port is not None)
    except ValueError:
        ok = False
    if not ok:
        raise AdsPowerError("ADSPOWER_API_BASE must be an address on this computer, "
                            "for example http://127.0.0.1:50325.")
    return base


def _never_connected(exc: BaseException) -> bool:
    import requests

    text = str(exc).lower()
    return (isinstance(exc, requests.exceptions.ConnectTimeout)
            or "10061" in text or "refused" in text or "newconnectionerror" in text)


def _port(data: Any) -> str:
    data = data if isinstance(data, dict) else {}
    value = str(data.get("debug_port") or "").strip()
    if not value:
        ws = data.get("ws") if isinstance(data.get("ws"), dict) else {}
        value = str(ws.get("selenium") or "").rpartition(":")[2]
    return value if value.isdigit() and 0 < int(value) < 65536 else ""


def _has_proxy(row: dict) -> bool | None:
    config = row.get("user_proxy_config")
    if not isinstance(config, dict):
        return None
    soft = str(config.get("proxy_soft") or "").strip().lower()
    if not soft:
        return None
    if soft == "no_proxy":
        return False
    if soft == "other":
        return bool(str(config.get("proxy_host") or "").strip())
    return True


class AdsPowerClient:
    _list_lock = threading.Lock()

    def __init__(self, *, session: Any = None, sleep: Callable[[float], None] = time.sleep):
        self._key = (os.environ.get("ADSPOWER_API_KEY") or "").strip()
        if not self._key:
            raise AdsPowerError("AdsPower is not connected: ADSPOWER_API_KEY is not set on this computer.", NO_KEY)
        self._base = _base()
        if session is None:
            import requests

            session = requests.Session()
            session.trust_env = False   # a system proxy must not see the key or the call
        self._http = session
        self._sleep = sleep

    def _call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None,
              timeout: float = QUICK_TIMEOUT_S) -> Any:
        import requests

        for attempt in range(1, RATE_TRIES + 1):
            try:
                reply = self._http.request(method, self._base + path, params=params, json=body, timeout=timeout,
                                           allow_redirects=False,
                                           headers={"Authorization": f"Bearer {self._key}"})
            except requests.exceptions.RequestException as exc:
                if _never_connected(exc):
                    raise AdsPowerError(NOT_RUNNING_MESSAGE, NOT_RUNNING) from None
                # Sent, then lost: AdsPower may have done it. The caller looks at the state, never repeats blindly.
                raise AdsPowerError("AdsPower did not answer in time.", TIMEOUT) from None
            try:
                answer = reply.json()
            except ValueError:
                answer = None
            if not isinstance(answer, dict) or "code" not in answer:
                raise AdsPowerError(f"AdsPower gave an unreadable answer (HTTP {reply.status_code}).")
            if answer["code"] == 0:
                return answer.get("data")
            text = str(answer.get("msg") or "no reason given").replace(self._key, "***")[:300]
            if "too many request" in text.lower() and attempt < RATE_TRIES:
                self._sleep(RATE_PAUSE_S)
                continue
            raise AdsPowerError(f"AdsPower refused: {text}")
        raise AssertionError("unreachable")

    @staticmethod
    def _raw(profile_id: str) -> str:
        raw = raw_id(profile_id)
        if not raw:
            raise AdsPowerError("This is not an AdsPower profile id.", NOT_FOUND)
        return raw

    def state(self, profile_id: str) -> ProfileState:
        """Is the profile open on THIS computer, and on which debug port."""
        data = self._call("GET", "/api/v2/browser-profile/active", params={"profile_id": self._raw(profile_id)})
        status = str(data.get("status") if isinstance(data, dict) else "").strip().lower()
        if status not in ("active", "inactive"):
            raise AdsPowerError("AdsPower did not say whether the profile is open.")
        return ProfileState(status == "active", _port(data) if status == "active" else "")

    def opened_elsewhere(self, profile_id: str) -> bool:
        """Open under some AdsPower login on any computer. AdsPower answers "no" in its Multi device mode."""
        raw = self._raw(profile_id)
        data = self._call("POST", "/api/v1/browser/cloud-active", body={"user_ids": raw})
        return any(isinstance(row, dict) and str(row.get("user_id") or "").lower() == raw
                   for row in (data if isinstance(data, list) else []))

    def info(self, profile_id: str) -> ProfileInfo:
        raw = self._raw(profile_id)
        with self._list_lock:
            data = self._call("POST", "/api/v2/browser-profile/list",
                              body={"profile_id": [raw], "page": 1, "limit": 1})
        rows = data.get("list") if isinstance(data, dict) else None
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and str(row.get("profile_id") or "").strip().lower() == raw:
                return ProfileInfo(raw, str(row.get("name") or ""), str(row.get("group_id") or ""), _has_proxy(row))
        raise AdsPowerError("This AdsPower login has no such profile. Check the profile id and its sharing.", NOT_FOUND)

    def start(self, profile_id: str) -> str:
        """Open the profile's window and return its debug port ("" when AdsPower named none)."""
        return _port(self._call("POST", "/api/v2/browser-profile/start", timeout=START_TIMEOUT_S, body={
            "profile_id": self._raw(profile_id), "headless": "0", "last_opened_tabs": "0", "proxy_detection": "0",
            "password_saving": "0", "cdp_mask": "1", "delete_cache": "0"}))

    def stop(self, profile_id: str) -> None:
        self._call("POST", "/api/v2/browser-profile/stop", body={"profile_id": self._raw(profile_id)}, timeout=60.0)
