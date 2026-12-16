"""ACL-3098: кому шлюз верит — только подписанному JWT Cloudflare Access.

* JWT берётся из `Cf-Access-Jwt-Assertion`, иначе из cookie `CF_Authorization`.
* Подпись RS256 по JWKS команды (`https://<team>/cdn-cgi/access/certs`), `iss` = команда,
  `aud` содержит тег приложения, `exp`/`nbf` с допуском 60 с, `email` из разрешённого домена.
* Нет JWT — 401; что-то не сошлось — 403; ключей нет и получить нельзя — 503. Без проверки
  токен не принимается никогда. `Cf-Access-Authenticated-User-Email` и любые `x-acl-*` не значат
  ничего и до ребёнка не доходят.

Чистые функции и кэш ключей с подменяемой загрузкой: тесты без сети.
"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

log = logging.getLogger(__name__)

LEEWAY_S = 60
JWKS_TTL_S = 3600.0
#: ACL-3199 N6: после стольких секунд без удачного обновления кэш ключей не используется (503).
JWKS_MAX_AGE_S = 24 * 3600.0
JWKS_REFETCH_MIN_S = 30.0
JWT_HEADER = "cf-access-jwt-assertion"
JWT_COOKIE = "CF_Authorization"
MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
#: Не пересылаются ребёнку: hop-by-hop и всё, чем снаружи можно выдать себя за другого.
DROP_HEADERS = frozenset({
    "host", "origin", "referer", "cookie", "connection", "keep-alive", "proxy-connection",
    "transfer-encoding", "te", "trailer", "upgrade", "proxy-authorization", "proxy-authenticate",
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip",
})
DROP_PREFIXES = ("x-acl-", "cf-access-", "cf-", "x-forwarded-")


class AccessError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Identity:
    email: str
    exp: int


def team_origin(team_domain: str) -> str:
    raw = str(team_domain or "").strip().rstrip("/").lower()
    if not raw:
        return ""
    return raw if raw.startswith("https://") else f"https://{raw}"


def _b64url(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _b64int(part: str) -> int:
    return int.from_bytes(_b64url(part), "big")


def _default_fetch(url: str) -> dict[str, Any]:
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "acl-web-gateway"})
    with urllib.request.urlopen(req, timeout=5) as res:  # noqa: S310 - адрес команды Access из настроек
        return json.loads(res.read().decode("utf-8"))


class JwksCache:
    """Ключи команды Access: кэш на час, перезапрос на незнакомый `kid` не чаще раза в 30 с."""

    def __init__(self, team_domain: str, *, fetch: Callable[[str], dict[str, Any]] = _default_fetch,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.url = f"{team_origin(team_domain)}/cdn-cgi/access/certs"
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, rsa.RSAPublicKey] = {}
        self._at: float | None = None
        self._failed_at: float | None = None

    def _load(self) -> dict[str, rsa.RSAPublicKey]:
        body = self._fetch(self.url)
        keys: dict[str, rsa.RSAPublicKey] = {}
        for jwk in (body or {}).get("keys") or []:
            if not isinstance(jwk, dict) or jwk.get("kty") != "RSA" or not jwk.get("kid"):
                continue
            try:
                keys[str(jwk["kid"])] = rsa.RSAPublicNumbers(_b64int(jwk["e"]), _b64int(jwk["n"])).public_key()
            except Exception:
                log.warning("Access key %s is malformed and is skipped", str(jwk.get("kid"))[:12])
        if not keys:
            raise ValueError("no usable Access keys in the answer")
        return keys

    def key(self, kid: str) -> rsa.RSAPublicKey | None:
        """Ключ по `kid`; None — такого нет. Нет ни одного ключа и загрузить нельзя — AccessError(503).

        Неудачная загрузка (сеть, пустой или битый ответ) не стирает рабочие ключи и повторяется не
        чаще раза в 30 с: иначе каждый запрос ждал бы таймаут под общим замком.
        """
        with self._lock:
            now = self._clock()
            stale = self._at is None or now - self._at > JWKS_TTL_S
            unknown = self._at is not None and kid not in self._keys and now - self._at > JWKS_REFETCH_MIN_S
            backoff = self._failed_at is not None and now - self._failed_at <= JWKS_REFETCH_MIN_S
            if (stale or unknown) and not backoff:
                try:
                    self._keys = self._load()
                    self._at, self._failed_at = now, None
                except Exception as exc:
                    log.warning("Access keys could not be fetched: %s", type(exc).__name__)
                    self._failed_at = now
            if self._keys and self._at is not None and now - self._at > JWKS_MAX_AGE_S:
                # ACL-3199 N6: ключи, которые сутки не удаётся обновить, больше не доверяем — отозванный
                # ключ не должен жить вечно, пока Access недоступен.
                log.error("Access keys are older than %s h and could not be refreshed; refusing sign-ins",
                          int(JWKS_MAX_AGE_S // 3600))
                self._keys = {}
            if not self._keys:
                raise AccessError(503, "Sign-in check is unavailable, try in a minute")
            return self._keys.get(kid)


def jwt_from_request(headers: Any, cookies: dict[str, str]) -> str:
    return str(headers.get(JWT_HEADER) or cookies.get(JWT_COOKIE) or "").strip()


def verify_access_jwt(token: str, *, team_domain: str, aud: str, allowed_domains: Iterable[str],
                      jwks: JwksCache, now: float | None = None) -> Identity:
    """Проверенная личность из JWT Access или AccessError (401 / 403 / 503)."""
    if not token:
        raise AccessError(401, "Sign in through the company login first")
    origin = team_origin(team_domain)
    domains = {str(d).strip().lower() for d in allowed_domains if str(d).strip()}
    if not origin or not aud or not domains:
        raise AccessError(503, "The server sign-in check is not configured")
    parts = token.split(".")
    if len(parts) != 3:
        raise AccessError(403, "Invalid sign-in token")
    try:
        header = json.loads(_b64url(parts[0]))
        claims = json.loads(_b64url(parts[1]))
        signature = _b64url(parts[2])
    except Exception:
        raise AccessError(403, "Invalid sign-in token") from None
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise AccessError(403, "Invalid sign-in token")
    if header.get("alg") != "RS256" or not header.get("kid"):
        raise AccessError(403, "Invalid sign-in token")
    key = jwks.key(str(header["kid"]))
    if key is None:
        raise AccessError(403, "Invalid sign-in token")
    try:
        key.verify(signature, f"{parts[0]}.{parts[1]}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    except (InvalidSignature, ValueError):
        raise AccessError(403, "Invalid sign-in token") from None
    current = int(time.time() if now is None else now)
    if str(claims.get("iss") or "").rstrip("/").lower() != origin:
        raise AccessError(403, "Sign-in token is for another team")
    auds = claims.get("aud")
    auds = auds if isinstance(auds, list) else [auds]
    if aud not in auds:
        raise AccessError(403, "Sign-in token is for another application")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or exp + LEEWAY_S < current:
        raise AccessError(403, "Sign-in expired, sign in again")
    nbf = claims.get("nbf")
    if isinstance(nbf, (int, float)) and nbf - LEEWAY_S > current:
        raise AccessError(403, "Sign-in token is not valid yet")
    email = str(claims.get("email") or "").strip().lower()
    if "@" not in email or email.rsplit("@", 1)[1] not in domains:
        raise AccessError(403, "This account is not allowed here")
    return Identity(email=email, exp=int(exp))


def csrf_ok(method: str, headers: Any, public_origin: str) -> bool:
    """ACL-3098 M6: изменение пускается, только если Origin — наш публичный адрес, либо Origin
    нет/`null` и браузер сам сказал `Sec-Fetch-Site: same-origin`. Referer не смотрим: страница
    шлёт `Referrer-Policy: no-referrer`."""
    if method.upper() not in MUTATING:
        return True
    origin = (headers.get("origin") or "").strip()
    site = (headers.get("sec-fetch-site") or "").strip().lower()
    if site == "cross-site":
        return False
    if origin and origin != "null":
        return origin.rstrip("/").lower() == public_origin.rstrip("/").lower()
    return site == "same-origin"


def forward_headers(items: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """Входящие заголовки, которые можно отдать ребёнку (имена в нижнем регистре)."""
    out = []
    for name, value in items:
        low = name.lower()
        if low in DROP_HEADERS or low.startswith(DROP_PREFIXES):
            continue
        out.append((low, value))
    return out
