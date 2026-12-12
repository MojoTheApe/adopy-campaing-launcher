"""ACL-3098: роль и ключ сотрудника у ACL Hub по уже проверенному JWT Access.

Hub проверяет тот же JWT сам (`POST /v1/session {cf_access_jwt}`) и выдаёт ключ юзера, как при
входе через Google; по ключу ребёнок берёт «мои аккаунты». Ответ кэшируется по sha256 JWT на
5 минут (не дольше срока ключа и JWT). Hub недоступен — 503 для новых личностей; доверия
заголовкам нет. JWT и ключ в журнал не пишутся: только первые 8 знаков sha256.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from src.web_gateway.trust import AccessError

log = logging.getLogger(__name__)

CACHE_S = 300.0

#: post(url, body) -> (status, json|None)
Post = Callable[[str, dict[str, Any]], tuple[int, Any]]


@dataclass(frozen=True)
class HubIdentity:
    email: str
    role: str
    key: str
    key_exp: float


def _urllib_post(url: str, body: dict[str, Any]) -> tuple[int, Any]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "acl-web-gateway"})
    try:
        with urllib.request.urlopen(req, timeout=10) as res:  # noqa: S310 - адрес хаба из настроек
            raw, status = res.read(), res.status
    except urllib.error.HTTPError as err:
        raw, status = (err.read() if err.fp else b""), err.code
    try:
        return status, json.loads(raw.decode("utf-8")) if raw else None
    except ValueError:
        return status, None


def short_hash(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()[:8]


def _epoch(iso: str) -> float:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


class HubSessions:
    def __init__(self, hub_url: str, *, post: Post = _urllib_post,
                 clock: Callable[[], float] = time.time) -> None:
        self.hub_url = str(hub_url or "").rstrip("/")
        self._post = post
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, HubIdentity]] = {}

    def resolve(self, jwt: str, email: str, jwt_exp: float) -> tuple[HubIdentity, bool]:
        """(личность, свежий ли ключ). AccessError 401/403/503 — ответ хаба или его недоступность."""
        digest = hashlib.sha256(jwt.encode("utf-8")).hexdigest()
        now = self._clock()
        with self._lock:
            hit = self._cache.get(digest)
            if hit and hit[0] > now:
                return hit[1], False
        if not self.hub_url:
            raise AccessError(503, "ACL Hub is not configured on the server")
        try:
            status, data = self._post(f"{self.hub_url}/v1/session", {"cf_access_jwt": jwt})
        except Exception as exc:
            log.warning("ACL Hub unreachable for %s: %s", short_hash(jwt), type(exc).__name__)
            raise AccessError(503, "ACL Hub is unavailable, try in a minute") from None
        if status in (401, 403):
            log.info("ACL Hub refused %s with %s", short_hash(jwt), status)
            error = data.get("error") if isinstance(data, dict) else None
            raise AccessError(status, str(error or "ACL Hub refused this account"))
        if status != 200 or not isinstance(data, dict) or not data.get("key"):
            log.warning("ACL Hub answered %s for %s", status, short_hash(jwt))
            raise AccessError(503, "ACL Hub is unavailable, try in a minute")
        hub_email = str(data.get("email") or "").strip().lower()
        if hub_email != email.strip().lower():
            log.warning("ACL Hub identity mismatch for %s", short_hash(jwt))
            raise AccessError(403, "Identity mismatch")
        key_exp = _epoch(str(data.get("expires_at") or ""))
        ident = HubIdentity(email=hub_email, role=str(data.get("role") or "buyer"), key=str(data["key"]),
                            key_exp=key_exp)
        until = min(now + CACHE_S, key_exp or now + CACHE_S, float(jwt_exp))
        with self._lock:
            self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
            self._cache[digest] = (until, ident)
        return ident, True
