"""ACL-3102: does a landing that n8n reports as done really open? A read-only, cache-safe check.

The first request of every check carries a unique ``acl_check`` query, a separate CDN cache key, so a page
that is not published yet never gets its 404 cached for visitors. A plain request (what visitors get) is sent
only after the origin already answered 2xx, when caching can only store the good page. Only https/http
URLs on the account's own domain that resolve to public addresses are requested; every redirect hop is checked
the same way; the body is never read. ``check_landing``/``check_urls`` never raise.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import secrets
import socket
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests

_LOG = logging.getLogger(__name__)

USER_AGENT = "ACL-landing-check/1"
CONNECT_TIMEOUT_S = 3.05
READ_TIMEOUT_S = 8.0
BUDGET_S = 20.0
MAX_REDIRECTS = 3
MAX_URLS = 10
MIN_INTERVAL_S = 30
AUTO_WINDOW = timedelta(minutes=30)
PRE_UPGRADE_WINDOW = timedelta(days=7)
READY = frozenset({"succeeded", "mixed"})
STATES = ("ok", "not_ready", "cdn_stale", "error", "skipped")
_WORST_FIRST = ("not_ready", "cdn_stale", "error", "skipped")
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_CACHE_STATUS_RE = re.compile(r"^[A-Z]{1,12}$")
_HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")
_BUSTER = "acl_check"

Resolve = Callable[[str], Iterable[str]]


def _default_resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)]


def _result(url: Any, state: str, *, http_status: int | None = None, reason: str | None = None,
            location_host: str | None = None, cdn: dict | None = None) -> dict[str, Any]:
    return {"url": url if isinstance(url, str) else None, "state": state, "http_status": http_status,
            "reason": reason, "location_host": location_host,
            "cdn": cdn or {"cache_status": None, "age": None}}


def _host_of(url: str) -> str | None:
    try:
        host = (urlsplit(url).hostname or "").rstrip(".").lower()
    except ValueError:
        return None
    return host if _HOST_RE.fullmatch(host) else None


def _unsafe(url: str, domain: str, resolve: Resolve) -> str | None:
    """Why ``url`` must not be requested (``unsafe_url``/``outside_domain``/``dns``), or ``None``."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "unsafe_url"
    if parts.scheme not in ("https", "http") or not parts.netloc or parts.username or parts.password:
        return "unsafe_url"
    if port not in (None, 80, 443):
        return "unsafe_url"
    host = (parts.hostname or "").rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
        return "unsafe_url"  # an IP literal is never an account landing
    except ValueError:
        pass
    if not _HOST_RE.fullmatch(host):
        return "unsafe_url"
    if not domain or not (host == domain or host.endswith("." + domain)):
        return "outside_domain"
    try:
        addresses = list(resolve(host))
    except OSError:
        return "dns"
    if not addresses:
        return "dns"
    try:
        if not all(ipaddress.ip_address(str(a).split("%", 1)[0]).is_global for a in addresses):
            return "unsafe_url"
    except ValueError:
        return "unsafe_url"
    return None


def _with_buster(url: str) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != _BUSTER]
    query.append((_BUSTER, secrets.token_hex(6)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _cdn(response: Any) -> dict[str, Any]:
    status = str(response.headers.get("CF-Cache-Status") or "")
    age_text = str(response.headers.get("Age") or "")
    age = int(age_text) if age_text.isdigit() and int(age_text) <= 10 ** 7 else None
    return {"cache_status": status if _CACHE_STATUS_RE.fullmatch(status) else None, "age": age}


class _Budget:
    def __init__(self, seconds: float, clock: Callable[[], float]):
        self.clock = clock
        self.deadline = clock() + seconds

    def left(self) -> float:
        return self.deadline - self.clock()


def _get(session: Any, url: str, *, buster: bool, domain: str, resolve: Resolve, budget: _Budget) -> tuple:
    """One request with its own redirect hops: ``("answer", status, response_headers_cdn)`` or ``("result", dict)``."""
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        left = budget.left()
        if left <= 0:
            return "result", {"state": "error", "reason": "timeout"}
        target = _with_buster(current) if buster else current
        headers = {"User-Agent": USER_AGENT, "Accept": "text/html"}
        if buster:
            headers["Cache-Control"] = "no-cache"
        with session.get(target, headers=headers, allow_redirects=False, stream=True,
                         timeout=(min(CONNECT_TIMEOUT_S, left), min(READ_TIMEOUT_S, left))) as response:
            status = int(response.status_code)
            location = response.headers.get("Location")
            cdn = _cdn(response)
        if status not in _REDIRECTS:
            return "answer", status, cdn
        if not location:
            return "result", {"state": "not_ready", "reason": "bad_redirect", "http_status": status}
        if hop == MAX_REDIRECTS:
            return "result", {"state": "not_ready", "reason": "too_many_redirects", "http_status": status}
        following = urljoin(current, location)
        why = _unsafe(following, domain, resolve)
        if why == "outside_domain":
            return "result", {"state": "not_ready", "reason": "redirect_elsewhere", "http_status": status,
                              "location_host": _host_of(following)}
        if why:
            return "result", {"state": "not_ready", "reason": "redirect_unsafe", "http_status": status}
        current = following
    raise AssertionError("unreachable")


def _check_one(url: Any, domain: str, session: Any, resolve: Resolve, budget: _Budget) -> dict[str, Any]:
    if not isinstance(url, str):
        return _result(url, "skipped", reason="unsafe_url")
    if budget.left() <= 0:
        return _result(url, "error", reason="timeout")
    why = _unsafe(url, domain, resolve)
    if why == "dns":
        return _result(url, "error", reason="dns")
    if why:
        return _result(url, "skipped", reason=why)
    origin = _get(session, url, buster=True, domain=domain, resolve=resolve, budget=budget)
    if origin[0] == "result":
        return _result(url, **origin[1])
    _, status, cdn = origin
    if not 200 <= status < 300:
        return _result(url, "not_ready", http_status=status, cdn=cdn)  # no plain GET: it would cache this
    visitor = _get(session, url, buster=False, domain=domain, resolve=resolve, budget=budget)
    if visitor[0] == "result":
        return _result(url, **visitor[1])
    _, status, cdn = visitor
    if 200 <= status < 300:
        return _result(url, "ok", http_status=status)
    return _result(url, "cdn_stale", http_status=status, cdn=cdn)


def check_landing(url: Any, target_domain: Any, *, session: Any, resolve: Resolve | None = None,
                  budget: _Budget | None = None, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """One landing URL; never raises."""
    domain = str(target_domain or "").strip().rstrip(".").lower()
    budget = budget or _Budget(BUDGET_S, clock)
    try:
        return _check_one(url, domain, session, resolve or _default_resolve, budget)
    except requests.Timeout:
        return _result(url, "error", reason="timeout")
    except requests.exceptions.SSLError:
        # visitors cannot open it either (a new subdomain without a valid certificate yet)
        return _result(url, "not_ready", reason="ssl")
    except requests.RequestException as exc:
        _LOG.info("ACL-3102: landing check network error (%s)", type(exc).__name__)
        return _result(url, "error", reason="network")
    except Exception as exc:  # noqa: BLE001 — a check must never break the page that asked for it
        _LOG.warning("ACL-3102: landing check failed unexpectedly (%s)", type(exc).__name__, exc_info=True)
        return _result(url, "error", reason="internal")


def check_urls(urls: Any, target_domain: Any, *, session: Any = None, resolve: Resolve | None = None,
               budget_s: float = BUDGET_S, clock: Callable[[], float] = time.monotonic) -> list[dict[str, Any]]:
    """The first ``MAX_URLS`` landings within one time budget; never raises. A session is made per check
    without proxies or .netrc (``trust_env=False``) unless one is given."""
    if not isinstance(urls, list):
        return []
    own = session is None
    if own:
        session = requests.Session()
        session.trust_env = False
    budget = _Budget(budget_s, clock)
    try:
        return [check_landing(url, target_domain, session=session, resolve=resolve, budget=budget, clock=clock)
                for url in urls[:MAX_URLS]]
    finally:
        if own:
            session.close()


def aggregate(results: Any) -> str:
    states = [r.get("state") for r in results or [] if isinstance(r, dict)]
    if states and all(state == "ok" for state in states):
        return "ok"
    for state in _WORST_FIRST:
        if state in states:
            return state
    return "skipped"


# ── when ───────────────────────────────────────────────────────────────────────────────────────


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _anchor(record: dict) -> datetime | None:
    """ACL's own "became ready" time; pre-upgrade rows fall back to n8n's completed_at (B5)."""
    return _when(record.get("ready_seen_at")) or (
        None if record.get("ready_seen_at") else _when(record.get("completed_at")))


def ready(record: Any) -> bool:
    return (isinstance(record, dict) and record.get("status") in READY
            and isinstance(record.get("result_urls"), list) and bool(record["result_urls"]))


def _stored(record: dict) -> dict:
    value = record.get("landing_check")
    return value if isinstance(value, dict) else {}


def _last(record: dict, last_attempt: datetime | None) -> datetime | None:
    stamps = [s for s in (_when(_stored(record).get("checked_at")), last_attempt) if s is not None]
    return max(stamps) if stamps else None


def auto(record: Any, now: datetime) -> bool:
    """Would the server check this record on its own now (ignoring the 30 s throttle)?"""
    if not ready(record) or _stored(record).get("state") == "ok":
        return False
    anchor = _anchor(record)
    if anchor is None:
        return False
    if now - anchor <= AUTO_WINDOW:
        return True
    return not _stored(record) and now - anchor <= PRE_UPGRADE_WINDOW  # pre-upgrade row: once (Q6-A)


def due(record: Any, now: datetime, *, manual: bool = False, last_attempt: datetime | None = None) -> bool:
    if not ready(record) or _stored(record).get("state") == "ok":
        return False
    last = _last(record, last_attempt)
    if last is not None and (now - last).total_seconds() < MIN_INTERVAL_S:
        return False
    return manual or auto(record, now)


def next_at(record: dict, now: datetime, *, last_attempt: datetime | None = None) -> str | None:
    last = _last(record, last_attempt)
    return (last + timedelta(seconds=MIN_INTERVAL_S)).isoformat() if last else None
