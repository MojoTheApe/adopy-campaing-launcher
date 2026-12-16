"""ACL-3098: роль и ключ сотрудника у ACL Hub по уже проверенному JWT Access.

Hub проверяет тот же JWT сам (`POST /v1/session {cf_access_jwt}`) и выдаёт ключ юзера, как при
входе через Google; по ключу ребёнок берёт «мои аккаунты». Ответ кэшируется по sha256 JWT на
5 минут (не дольше срока ключа и JWT). Hub недоступен — 503 для новых личностей; доверия
заголовкам нет. JWT и ключ в журнал не пишутся: только первые 8 знаков sha256.
"""
from __future__ import annotations

import hashlib
import http.client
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
#: ACL-3199 N4: если срок ключа хаб не назвал — столько секунд последняя личность годится на время сбоя.
OUTAGE_REUSE_MAX_S = 12 * 3600.0
#: Ответы, которые значат «хаб недоступен», а не решение хаба.
OUTAGE_STATUSES = frozenset({502, 504})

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
        #: ACL-3199 N4: последняя личность каждого сотрудника (когда получена, личность) — на время сбоя хаба.
        self._last: dict[str, tuple[float, HubIdentity]] = {}

    def _outage_fallback(self, email: str, jwt: str, now: float, why: str) -> tuple[HubIdentity, bool]:
        """Хаб недоступен или отвечает 5xx: JWT уже проверен шлюзом, поэтому сотрудник с ещё живым ключом
        работает дальше под последней личностью. Отказы хаба (401/403) сюда не попадают никогда."""
        with self._lock:
            last = self._last.get(email.strip().lower())
        if last is not None:
            got_at, ident = last
            alive_until = ident.key_exp if ident.key_exp else got_at + OUTAGE_REUSE_MAX_S
            if now < alive_until:
                log.warning("ACL Hub %s for %s; reusing the last identity", why, short_hash(jwt))
                return ident, False
        raise AccessError(503, "ACL Hub is unavailable, try in a minute")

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
        except (OSError, http.client.HTTPException) as exc:
            # Сеть/таймаут/обрыв — настоящий сбой связи с хабом.
            log.warning("ACL Hub unreachable for %s: %s", short_hash(jwt), type(exc).__name__)
            return self._outage_fallback(email, jwt, now, "is unreachable")
        except Exception:
            log.exception("ACL Hub call failed for %s", short_hash(jwt))
            raise AccessError(503, "ACL Hub is unavailable, try in a minute") from None
        if status in (401, 403):
            log.info("ACL Hub refused %s with %s", short_hash(jwt), status)
            with self._lock:           # отключённый сотрудник не вернётся под старой личностью при сбое хаба
                self._last.pop(email.strip().lower(), None)
            error = data.get("error") if isinstance(data, dict) else None
            raise AccessError(status, str(error or "ACL Hub refused this account"))
        if status != 200 or not isinstance(data, dict) or not data.get("key"):
            log.warning("ACL Hub answered %s for %s", status, short_hash(jwt))
            # Только «хаб недоступен» (502/504 от Cloudflare). 503 хаб отвечает намеренно (не настроен,
            # ключи Access устарели) — его не обходим.
            if status in OUTAGE_STATUSES:
                return self._outage_fallback(email, jwt, now, f"answered {status}")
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
            self._last[hub_email] = (now, ident)
        return ident, True
