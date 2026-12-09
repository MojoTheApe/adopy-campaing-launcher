"""DEV-only ACM client and local request history for Limited_QA duplication.

The browser never receives the n8n token.  This module is the same-origin,
server-side boundary between the local ACM dashboard and the dedicated DEV
n8n webhook.  It deliberately refuses to start unless every DEV boundary is
explicit and the webhook URL has the expected random ``acm-dev-`` path.
"""
from __future__ import annotations

import json
import logging
import math
import statistics
from datetime import datetime, timedelta, timezone
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from config.paths import _atomic_write, get_local_config_dir, machine_file_lock
from src.analysis_agent import account_names
from src.keitaro import client as keitaro


_LOG = logging.getLogger(__name__)
_HISTORY_NAME = "limited_qa_requests_dev.json"
_LOCK_NAME = "limited_qa_requests_dev.lock"
_ALLOWED_HOSTS = frozenset({"maragents.cloud", "n8n.maragents.cloud"})
_ROOT_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_TERMINAL = frozenset({"succeeded", "failed", "mixed"})
_ACTIVE = frozenset({"accepted", "running", "paused"})
_STATUSES = frozenset({"accepted", "running", "paused", "succeeded", "failed", "mixed", "unknown"})
_SECOND_LEVEL_CCTLD = frozenset({
    "ac", "asn", "co", "com", "edu", "firm", "gen", "go", "gob", "gov",
    "id", "ind", "mil", "ne", "net", "nom", "or", "org",
})
_STORE_LOCK = threading.RLock()
# ACL-3056: the exact ``requester_id`` values the DEV backend accepts (its table,
# 2026-12-03).  ACM shows the manager's name and sends the value; no Jira IDs.
REQUESTER_IDS = {
    "Anna Shkvarets": "anna.shkvarets",
    "Dan Dicker": "dan.dicker",
    "Daniel Tyukavkin": "daniel.tyukavkin",
    "Dudi Rali": "dudi.rali",
    "Evgeni Sedin": "evgeni.sedin",
    "Gil Zangi": "gil.zangi",
    "Julia Orlitsa": "julia.orlitsa",
    "Karin Shwartz": "karin.shwartz",
    "Sara Salmo": "sara.salmo",
    "Udi Levin": "udi.levin",
    "Yinon Avraham": "yinon.avraham",
    "Yotam Balteriski": "yotam.balteriski",
    "Yulia Bondar": "yulia.bondar",
}
_KEITARO_BUSY: set[str] = set()
# Кампания создана, а запись не сохранилась: повторный клик досохраняет её, а не создаёт вторую.
_KEITARO_UNSAVED: dict[str, dict[str, Any]] = {}
_SAVE_ATTEMPTS = 3


class LimitedQaError(RuntimeError):
    """A safe, user-facing integration error."""


class LimitedQaConfigError(LimitedQaError):
    pass


class LimitedQaValidationError(LimitedQaError):
    pass


class LimitedQaBusyError(LimitedQaError):
    """ACL-3073: the account already has a request in progress."""


class LimitedQaUpstreamError(LimitedQaError):
    def __init__(self, message: str, *, ambiguous: bool = False, status_code: int = 502) -> None:
        super().__init__(message)
        self.ambiguous = ambiguous
        self.status_code = status_code


@dataclass(frozen=True)
class LimitedQaConfig:
    environment: str
    intake_url: str
    token: str

    @property
    def status_base_url(self) -> str:
        return self.intake_url.rstrip("/") + "-status"


def _valid_dev_webhook_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    path = parsed.path.rstrip("/")
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() in _ALLOWED_HOSTS
        and parsed.port in (None, 443)
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
        and path.startswith("/webhook/acm-dev-")
        and "/status" not in path
        and len(path) <= 180
    )


def _env(*names: str) -> tuple[str, str]:
    """First non-empty value among ``names`` and the name it came from."""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value, name
    return "", ""


def load_config() -> LimitedQaConfig:
    # ACL-3019: DEV machines were provisioned with ACM_LIMITED_QA_URL and
    # ACM_DEV_TOKEN; those names are accepted for the URL and token, but DEV
    # is never implied — ACL_LIMITED_QA_ENV=dev stays required (fail closed).
    environment = os.environ.get("ACL_LIMITED_QA_ENV", "").strip().lower()
    intake_url, _ = _env("ACL_LIMITED_QA_INTAKE_URL", "ACM_LIMITED_QA_URL")
    token, _ = _env("ACL_LIMITED_QA_TOKEN", "ACM_DEV_TOKEN")
    if environment != "dev":
        raise LimitedQaConfigError("LP duplication is disabled: ACL_LIMITED_QA_ENV must be dev.")
    if not _valid_dev_webhook_url(intake_url):
        raise LimitedQaConfigError("LP duplication is disabled: the DEV n8n webhook URL is not trusted.")
    if len(token) < 32 or token.startswith("__"):
        raise LimitedQaConfigError("LP duplication is disabled: the DEV integration token is missing.")
    return LimitedQaConfig(environment="dev", intake_url=intake_url, token=token)


def availability() -> dict[str, Any]:
    try:
        config = load_config()
    except LimitedQaConfigError as exc:
        return {"enabled": False, "environment": "dev", "reason": str(exc)}
    return {
        "enabled": True,
        "environment": config.environment,
        "reason": "",
    }


def _normalize_source_url(value: Any) -> str:
    raw = str(value or "").strip()
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise LimitedQaValidationError("Every source LP must be an absolute HTTP(S) URL.") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise LimitedQaValidationError("Every source LP must be an absolute HTTP(S) URL.")
    if parsed.port not in (None, 80, 443):
        raise LimitedQaValidationError("Source LP URLs cannot use a custom port.")
    return parsed._replace(fragment="").geturl()


def _host_from_target(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        raise LimitedQaValidationError("Target domain is required.")
    try:
        if "://" in raw:
            parsed = urlsplit(raw)
            if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
                raise ValueError(raw)
            if parsed.port not in (None, 80, 443) or parsed.query or parsed.fragment:
                raise ValueError(raw)
            if parsed.path not in {"", "/"}:
                raise ValueError(raw)
            host = parsed.hostname or ""
        else:
            if any(ch in raw for ch in "/?#@:"):
                raise ValueError(raw)
            host = raw
    except ValueError as exc:
        raise LimitedQaValidationError("Target must be one root domain, without a page path or port.") from exc
    host = host.strip(".")
    if not _ROOT_RE.fullmatch(host) or ".." in host:
        raise LimitedQaValidationError("Target domain is invalid.")
    labels = host.split(".")
    if len(labels) < 2 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels):
        raise LimitedQaValidationError("Target domain is invalid.")
    return host


def canonical_root_domain(value: Any) -> str:
    host = _host_from_target(value)
    if host.startswith("www."):
        host = host[4:]
    elif host.startswith("lpa.") or host.startswith("lpr."):
        host = host[4:]
    labels = host.split(".")
    ordinary_root = len(labels) == 2
    country_root = len(labels) == 3 and len(labels[2]) == 2 and labels[1] in _SECOND_LEVEL_CCTLD
    if host.startswith(("www.", "lpa.", "lpr.")) or not (ordinary_root or country_root):
        raise LimitedQaValidationError("Target must resolve unambiguously to a root domain.")
    return host


def _normalize_country(value: Any) -> str:
    country = re.sub(r"\s+", " ", str(value or "").strip())
    if not country or len(country) > 80 or country[0].isdigit():
        raise LimitedQaValidationError("Target country is required.")
    if any(ch.isdigit() or (not ch.isalpha() and ch not in " .'-") for ch in country):
        raise LimitedQaValidationError("Target country is invalid.")
    return country


def _normalize_account(value: Any) -> str | None:
    if value is None or not str(value).strip():
        return None
    account = re.sub(r"\s+", " ", str(value).strip())
    account = re.sub(r"^facebook[\s:_-]*", "", account, flags=re.IGNORECASE).strip()
    if not account or len(account) > 100:
        raise LimitedQaValidationError("Facebook account name is invalid.")
    return account


def n8n_account_name(account: Any) -> str | None:
    """ACL-3100: the BI account name sent to n8n (it adds "Facebook" itself).

    ``account`` is the label after ``_normalize_account``. The name is the Keitaro alias
    (``keitaro.alias_for``, ACL-3083/ACL-3101) without "Facebook", so n8n, Keitaro and BI name
    one account the same: ``KLD_BFM_080 Chile`` / ``KLD_BFM_ 080`` -> ``MKTOBFM080``,
    ``Doc533 EC`` -> ``Doc533``, ``Doc 659 - Jane Roe`` -> ``Doc659``. Free text without a code
    (the alias only glues its words: ``Some Account``, ``Main 1``) and a label with no valid alias
    (``KLD_BFM_08ß``) are sent as before. Never raises. Only the sent body uses this; the record
    keeps the label.
    """
    if account is None or not str(account).strip():
        return None
    label = " ".join(str(account).split())
    try:
        alias = keitaro.alias_for(label)
    except keitaro.ValidationError:
        return label
    except Exception as exc:  # review N1: a helper bug must not turn Generate into a 500
        _LOG.warning("Limited_QA: no n8n account name for %r, sending the label: %r", label, exc)
        return label
    name = alias[8:] if alias[:8] == "Facebook" else ""
    # free text (outside the rules) whose alias only glues its words keeps the label; a rule name
    # such as "MKTOBFM 080" is the BI name even when gluing gives the same text (review F1b)
    if not name or (" " in label and not account_names.bi_name(label) and name == keitaro._alias_text(label)):
        return label
    return name


def _normalize_requester(value: Any, known: Any) -> str:
    """ACL-3019: the Campaign Manager the backend maps to the Jira Reporter.

    ``known`` is the CM list ACM already shows (stats ``CM`` column).  ``None``
    skips the membership check — used on retry, which must resend the original
    request unchanged even if the stats moved on.
    """
    requester = re.sub(r"\s+", " ", str(value or "").strip())
    if not requester:
        raise LimitedQaValidationError("Choose a Campaign Manager.")
    if len(requester) > 100:
        raise LimitedQaValidationError("Campaign Manager is invalid.")
    if known is not None and requester not in set(known):
        raise LimitedQaValidationError("Choose a Campaign Manager from the list.")
    return _backend_requester_id(requester)


def _backend_requester_id(requester: str) -> str:
    """Manager name from the stats -> backend value; a stored value passes unchanged."""
    if requester in REQUESTER_IDS.values():
        return requester
    wanted = requester.casefold()
    value = next((rid for name, rid in REQUESTER_IDS.items() if name.casefold() == wanted), "")
    if not value:
        raise LimitedQaValidationError("This Campaign Manager is not set up for LP duplication yet.")
    return value


def normalize_submission(
    data: Any,
    *,
    request_id: str | None = None,
    idempotency_key: str | None = None,
    known_requesters: Any = None,
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise LimitedQaValidationError("A JSON request is required.")
    source_values = data.get("source_urls")
    if not isinstance(source_values, list) or not 1 <= len(source_values) <= 3:
        raise LimitedQaValidationError("Provide between one and three source LP URLs.")
    source_urls = [_normalize_source_url(value) for value in source_values]
    if len(source_urls) != len(set(source_urls)):
        raise LimitedQaValidationError("Duplicate source LP URLs are not allowed.")
    rid = str(request_id or uuid.uuid4()).lower()
    if not _UUID_RE.fullmatch(rid):
        raise LimitedQaValidationError("Request ID is invalid.")
    idem = str(idempotency_key or f"acm-dev:{rid}").strip()
    if not re.fullmatch(r"acm-dev:[A-Za-z0-9][A-Za-z0-9._:-]{7,151}", idem):
        raise LimitedQaValidationError("Idempotency key is invalid.")
    return {
        "request_id": rid,
        "idempotency_key": idem,
        "source_urls": source_urls,
        "target_domain": canonical_root_domain(data.get("target_domain")),
        "country": _normalize_country(data.get("country")),
        "facebook_account": _normalize_account(data.get("facebook_account")),
        "requester_id": _normalize_requester(data.get("requester_id"), known_requesters),
    }


def _headers(config: LimitedQaConfig) -> dict[str, str]:
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-ACM-DEV-Token": config.token,
        "X-ACM-DEV-Environment": "dev",
    }


def _json_response(response: requests.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise LimitedQaUpstreamError("The DEV automation returned an invalid response.", status_code=502) from exc
    if not isinstance(payload, dict):
        raise LimitedQaUpstreamError("The DEV automation returned an invalid response.", status_code=502)
    if response.status_code >= 400:
        message = str(payload.get("error") or "The DEV automation rejected the request.")[:500]
        raise LimitedQaUpstreamError(message, status_code=502)
    return payload


class LimitedQaClient:
    def __init__(self, config: LimitedQaConfig, session: requests.Session | Any | None = None) -> None:
        self.config = config
        self.session = session or requests.Session()

    def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self.session.post(
                self.config.intake_url,
                headers=_headers(self.config),
                json=payload,
                timeout=(3.05, 35),
            )
        except requests.RequestException as exc:
            raise LimitedQaUpstreamError(
                "The DEV automation did not confirm whether the request was accepted. Retry uses the same request ID.",
                ambiguous=True,
                status_code=502,
            ) from exc
        return _json_response(response)

    def status(self, request_id: str) -> dict[str, Any]:
        rid = str(request_id or "").lower()
        if not _UUID_RE.fullmatch(rid):
            raise LimitedQaValidationError("Request ID is invalid.")
        try:
            response = self.session.get(
                self.config.status_base_url,
                headers=_headers(self.config),
                params={"request_id": rid},
                timeout=(3.05, 20),
            )
        except requests.RequestException as exc:
            raise LimitedQaUpstreamError("Could not read the DEV automation status.", ambiguous=True) from exc
        return _json_response(response)


def _history_path() -> Path:
    return Path(get_local_config_dir()) / _HISTORY_NAME


#: ACL-3112 review N2: the history state (path, mtime, size) already reported as broken.
_HISTORY_WARNED: tuple | None = None


def _warn_history_once(message: str, exc_info: bool = False) -> None:
    """Log a broken history once per file state, not on every builder render."""
    global _HISTORY_WARNED
    path = _history_path()
    try:
        st = path.stat()
        state = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        state = (str(path), None, None)
    if state == _HISTORY_WARNED:
        return
    _HISTORY_WARNED = state
    _LOG.warning(message, path, exc_info=exc_info)


def _load_unlocked(*, warn: bool = False) -> list[dict[str, Any]]:
    """``warn`` (ACL-3112): log an unreadable or broken history instead of returning ``[]`` silently."""
    try:
        payload = json.loads(_history_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        if warn:
            _warn_history_once("ACL-3112: the Limited_QA history %s could not be read", exc_info=True)
        return []
    rows = payload.get("requests") if isinstance(payload, dict) else None
    # ACL-3081: ``{"requests": 5}`` (any non-list) is a broken history, not a crash of every reader.
    if not isinstance(rows, list):
        if warn:
            _warn_history_once("ACL-3112: the Limited_QA history %s has no request list")
        return []
    return [row for row in rows if isinstance(row, dict) and _UUID_RE.fullmatch(str(row.get("request_id") or ""))]


#: ACL-3073 review D1: a submit takes at most ~40 s. A record still ``accepted`` with no answer
#: from the automation (no ``sent_at``, no Jira issue) after this long never reached it — the app
#: stopped mid-submit, the handler was cancelled, an unexpected error. It is shown as ``unknown``:
#: it does not hold the account, a repeated press or Retry sends it under its own ID.
UNSENT_AFTER_S = 120


def _expire_unsent(row: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    if (row.get("status") != "accepted" or row.get("sent_at") or row.get("jira_issue_key")):
        return row
    try:
        stamp = datetime.fromisoformat(str(row.get("updated_at") or row.get("created_at") or ""))
    except ValueError:
        stamp = None
    now = now or datetime.now(timezone.utc)
    if stamp is not None and stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if stamp is not None and (now - stamp).total_seconds() < UNSENT_AFTER_S:
        return row
    return {**row, "status": "unknown", "terminal": False,
            "error": row.get("error") or "The automation did not confirm this request. Press Retry to send it again."}


def history_account_key(value: Any) -> str:
    """ACL-3112 (B1): one key for a builder label and a history row of the same account.

    The BI name casefolded: ``FacebookMKTOBFM034`` and ``KLD_BFM_034`` give ``mktobfm034``,
    ``FacebookDoc1 - X`` and ``Doc1 - X`` give one key, ``Main 2`` never meets ``Main``.
    ``""`` for an empty or invalid label. Never raises."""
    try:
        return (n8n_account_name(_normalize_account(value)) or "").casefold()
    except LimitedQaValidationError:  # an empty or overlong label only has no key
        return ""
    except Exception:  # noqa: BLE001 — never break the builder, but say why the fallback is off
        _LOG.warning("ACL-3112: no history key for an account label", exc_info=True)
        return ""


#: ACL-3112: only a target that worked is suggested again; a failed typo never is (R5).
_SUCCESSFUL = ("succeeded", "mixed")


def last_targets() -> dict[str, str]:
    """ACL-3112: ``history_account_key`` -> the newest successful target domain on this machine.

    Runs inside every builder render (R1): it reads the history without the machine lock
    (the writer replaces the file atomically) and never raises; any problem gives ``{}``."""
    try:
        rows = [row for row in _load_unlocked(warn=True)
                if row.get("status") in _SUCCESSFUL and isinstance(row.get("target_domain"), str)
                and row["target_domain"].strip()]
        rows.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
        targets: dict[str, str] = {}
        for row in rows:
            key = history_account_key(row.get("facebook_account"))
            if key and key not in targets:
                targets[key] = row["target_domain"].strip().lower()
        return targets
    except Exception:  # noqa: BLE001 — the fallback is optional; the builder must render
        _LOG.warning("ACL-3112: the Limited_QA history could not be read for the domain fallback", exc_info=True)
        return {}


#: ACL-3147: the asset inside a name made by ``keitaro.offer_name`` (links saved before ``keitaro.asset``).
#: The alias is ``[A-Za-z0-9_]``, so the part between the language and the country code is the asset.
_ASSET_IN_NAME = re.compile(r"^Facebook_[A-Za-z]{2,3}_(?:LATAM|GCC) - Global - [A-Za-z0-9_]+ - All Brands - "
                            r"[A-Za-z]{2,3} - (?P<asset>.+) - [A-Za-z]{2,3} - All$")
_HINT_CANDIDATES = 10


def _asset_text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _distinct_assets(values: Any) -> list[str]:
    """Non-empty assets, whitespace collapsed, the first spelling of each case-insensitive value."""
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        text = _asset_text(value)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            out.append(text)
    return out


def asset_from_name(name: Any) -> str:
    """ACL-3147: ``… - All Brands - ES - Asset Two - CO - All`` -> ``Asset Two``; ``""`` when it does not match."""
    match = _ASSET_IN_NAME.match(name) if isinstance(name, str) else None
    return _asset_text(match.group("asset")) if match else ""


def _landing_assets(account: str, source_urls: Any) -> list[str]:
    """The assets of the landings this request used; all the account's landings when none of them matches."""
    from src.web import account_landings  # local: account_landings.set_domain imports this module

    def key(url: Any) -> str:
        try:
            return _normalize_source_url(url)
        except (LimitedQaValidationError, ValueError):  # "http://h:99999" raises a plain ValueError
            return ""

    used = {key(url) for url in source_urls} - {""} if isinstance(source_urls, list) else set()
    landings = account_landings.get_landings(account)
    matched = [row for row in landings if key(row.get("url")) in used]
    return _distinct_assets(row.get("asset") for row in (matched or landings))


def _last_used_asset(account: str) -> str:
    """The asset of this account's newest tracking link on this machine (ACL-3112 account key)."""
    wanted = history_account_key(account)
    if not wanted:
        return ""
    rows = [row for row in _load_unlocked(warn=True) if isinstance(row.get("keitaro"), dict)]
    rows.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
    for row in rows:
        if history_account_key(row.get("facebook_account")) != wanted:
            continue
        link = row["keitaro"]
        asset = _asset_text(link.get("asset")) or asset_from_name(link.get("name"))
        if asset:
            return asset
    return ""


def _map_assets(account: str) -> list[str]:
    from src.web import account_links

    return _distinct_assets(account_links.values_for(account, "asset"))


def _hint_part(what: str, fn: Any, empty: Any, *args: Any) -> Any:
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 — one broken source never hides the others or the Keitaro step
        _LOG.warning("ACL-3147: asset hint failed (%s)", what, exc_info=True)
        return empty


def asset_hint(record: Any) -> dict[str, Any]:
    """ACL-3147: the Asset to pre-fill for this request's tracking link, and where it came from.

    The landing's asset (``source="landing"``), else the account's last used one (``"last_used"``).
    Landings with different assets fill nothing (``"landings_differ"``, ``differ`` lists them). The account
    map is only a candidate: its names are not guaranteed to be the JCloud names. Local reads only, no
    JCloud/Keitaro/n8n call. Never raises: any problem gives the empty answer for that source."""
    empty = {"asset": "", "source": "", "candidates": []}
    try:
        if not isinstance(record, dict):
            return empty
        account = record.get("facebook_account")
        account = account.strip() if isinstance(account, str) else ""
        if not account:
            return empty
        landing = _hint_part("landings", _landing_assets, [], account, record.get("source_urls"))
        last = _hint_part("history", _last_used_asset, "", account)
        mapped = _hint_part("account map", _map_assets, [], account)
        hint = {**empty, "candidates": _distinct_assets([*landing, last, *mapped])[:_HINT_CANDIDATES]}
        if len(landing) == 1:
            hint.update(asset=landing[0], source="landing")
        elif landing:
            hint.update(source="landings_differ", differ=landing)
        elif last:
            hint.update(asset=last, source="last_used")
        return hint
    except Exception:  # noqa: BLE001 — the Keitaro step works without a hint
        _LOG.warning("ACL-3147: asset hint failed", exc_info=True)
        return empty


def list_requests() -> list[dict[str, Any]]:
    with _STORE_LOCK, machine_file_lock(Path(get_local_config_dir()) / _LOCK_NAME):
        rows = _load_unlocked()
    rows = [_expire_unsent(row) for row in rows]
    return sorted(rows, key=lambda row: str(row.get("created_at") or ""), reverse=True)[:100]


def get_request(request_id: str) -> dict[str, Any] | None:
    rid = str(request_id or "").lower()
    if not _UUID_RE.fullmatch(rid):
        raise LimitedQaValidationError("Request ID is invalid.")
    return next((row for row in list_requests() if row.get("request_id") == rid), None)


def _safe_record(record: dict[str, Any]) -> dict[str, Any]:
    rid = str(record.get("request_id") or "").lower()
    if not _UUID_RE.fullmatch(rid):
        raise LimitedQaValidationError("Request ID is invalid.")
    safe = dict(record)
    safe["request_id"] = rid
    safe.pop("token", None)
    return safe


def _store_unlocked(rows: list[dict[str, Any]], safe: dict[str, Any]) -> None:
    rid = safe["request_id"]
    # ACL-3045: опрос статуса мог прочитать запись до того, как к ней приписали ссылку Keitaro.
    linked = next((row.get("keitaro") for row in rows if row.get("request_id") == rid), None)
    if linked and not safe.get("keitaro"):
        safe["keitaro"] = linked
    rows = [row for row in rows if row.get("request_id") != rid]
    rows.append(safe)
    rows = sorted(rows, key=lambda row: str(row.get("created_at") or ""), reverse=True)[:100]
    _atomic_write(_history_path(), json.dumps({"version": 1, "requests": rows}, ensure_ascii=False, indent=2).encode("utf-8"))


def save_request(record: dict[str, Any]) -> dict[str, Any]:
    safe = _safe_record(record)
    with _STORE_LOCK, machine_file_lock(Path(get_local_config_dir()) / _LOCK_NAME):
        _store_unlocked(_load_unlocked(), safe)
    return safe


def _account_key(value: Any) -> str:
    return " ".join(str(value or "").split()).lower()


def _same_copy(row: dict[str, Any], record: dict[str, Any]) -> bool:
    return (str(row.get("target_domain") or "") == str(record.get("target_domain") or "")
            and sorted(row.get("source_urls") or []) == sorted(record.get("source_urls") or []))


def reserve_submission(record: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """ACL-3073: save a new request unless the account already has this one.

    A repeated press (same account, domain and sources) returns the original
    request — running, unknown or done — with ``True`` and nothing is sent again;
    only a failed original may be sent anew. Another request while the account's
    newest request is still running is refused. Check and save share one lock, so two
    quick presses cannot both get through.
    """
    safe = _safe_record(record)
    account = _account_key(safe.get("facebook_account"))
    with _STORE_LOCK, machine_file_lock(Path(get_local_config_dir()) / _LOCK_NAME):
        rows = _load_unlocked()
        # Only a request for a named account can be a repeated press: without an account
        # (the standalone LP duplication page) every submission is sent (review D2).
        same_account = sorted(
            (_expire_unsent(row) for row in rows
             if account and _account_key(row.get("facebook_account")) == account),
            key=lambda row: str(row.get("created_at") or ""), reverse=True)
        original = next((row for row in same_account
                         if row.get("status") != "failed" and _same_copy(row, safe)), None)
        if original is not None:
            return original, True
        # Only the newest request of the account can hold it: that is the one the panel
        # polls and shows, so an older record left "running" in local history (never
        # polled again after a newer press) cannot block the account for good. An
        # ``unknown`` request (no answer from the automation) does not hold the account
        # either: it may stay so for days and has its own Retry.
        if same_account and str(same_account[0].get("status") or "") in _ACTIVE:
            raise LimitedQaBusyError("A request for this account is in progress. Wait until it finishes.")
        _store_unlocked(rows, safe)
    return safe, False


_STAGE_RE = re.compile(r"^[a-z0-9_]{1,40}$")


def _clean_stage(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if _STAGE_RE.fullmatch(value) else None


# ACL-3081: "usually 1.5–2.5 min" from the runs this machine already recorded.
ESTIMATE_MIN_SAMPLES = 3
ESTIMATE_MAX_SAMPLES = 10
ESTIMATE_MAX_AGE = timedelta(days=30)
ESTIMATE_BOUNDS_S = (20, 15 * 60)
_ESTIMATE_STEP_S = 30


def _utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):  # e.g. "0001-01-01T00:00:00+05:00" cannot move to UTC
        return None


def duration_estimate(rows: Any, *, source_count: int | None = None,
                      now: datetime | None = None) -> dict[str, int] | None:
    """``{"samples", "low_s", "high_s", "median_s"}`` of recent finished runs, or ``None``.

    Only ``succeeded``/``mixed`` rows with readable ``created_at`` and ``completed_at`` count,
    lasting 20 s – 15 min and finished within 30 days; the newest ten. When at least three of
    them had the same number of sources as this request, only those count. Fewer than three →
    ``None`` (the page then shows the timer alone). The range is min…max rounded out to half
    a minute (never below half a minute); a broken row is skipped, never an error.
    """
    now = now or datetime.now(timezone.utc)
    low_bound, high_bound = ESTIMATE_BOUNDS_S
    samples: list[tuple[datetime, float, int | None]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("status") not in ("succeeded", "mixed"):
            continue
        start, end = _utc(row.get("created_at")), _utc(row.get("completed_at"))
        if start is None or end is None or now - end > ESTIMATE_MAX_AGE:
            continue
        seconds = (end - start).total_seconds()
        if not low_bound <= seconds <= high_bound:
            continue
        urls = row.get("source_urls")
        samples.append((end, seconds, len(urls) if isinstance(urls, list) else None))
    samples.sort(key=lambda item: item[0], reverse=True)
    if source_count is not None:
        same = [item for item in samples if item[2] == source_count]
        if len(same) >= ESTIMATE_MIN_SAMPLES:
            samples = same
    samples = samples[:ESTIMATE_MAX_SAMPLES]
    if len(samples) < ESTIMATE_MIN_SAMPLES:
        return None
    durations = [item[1] for item in samples]
    step = _ESTIMATE_STEP_S
    return {
        "samples": len(samples),
        "low_s": max(step, int(math.floor(min(durations) / step) * step)),
        "high_s": max(step, int(math.ceil(max(durations) / step) * step)),
        "median_s": int(round(statistics.median(durations))),
    }


def with_estimate(record: dict[str, Any], rows: Any) -> dict[str, Any]:
    """A running request gets ``estimate`` (dict or ``None``); any other record is returned as is."""
    if record.get("status") not in _ACTIVE:
        return record
    urls = record.get("source_urls")
    count = len(urls) if isinstance(urls, list) else None
    return {**record, "estimate": duration_estimate(rows, source_count=count)}


def request_and_history(request_id: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """ACL-3081: one history read gives the request and the rows its estimate needs."""
    rid = str(request_id or "").lower()
    if not _UUID_RE.fullmatch(rid):
        raise LimitedQaValidationError("Request ID is invalid.")
    rows = list_requests()
    return next((row for row in rows if row.get("request_id") == rid), None), rows


_JIRA_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{1,9}-\d{1,9}$")
JIRA_STATUS_MAX = 60
REASON_MAX = 300


def _short_text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip()[:limit] or None


def _reason(value: Any, where: str, rid: Any) -> str | None:
    """An n8n reason as short text: a string, or ``{"message": "..."}``. Anything else is not
    shown (it could carry markup or objects) and is logged, so the reason is not lost silently."""
    if isinstance(value, dict) and isinstance(value.get("message"), str):
        value = value["message"]
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)  # review N4: an HTTP-like code such as 404 is still a reason
    text = _short_text(value, REASON_MAX)
    if text is None and value not in (None, ""):
        _LOG.warning("Limited_QA %s: n8n %s is not text (%s %.120r); not shown",
                     rid, where, type(value).__name__, value)
    return text


def _jira_url(url: Any, key: Any) -> str | None:
    """ACL-3100: only ``https://<site>.atlassian.net/browse/<key>`` of this very task is a link."""
    if not isinstance(url, str) or not isinstance(key, str) or not _JIRA_KEY_RE.fullmatch(key):
        return None
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if (parsed.scheme != "https" or port is not None or parsed.username or parsed.password
            or parsed.query or parsed.fragment or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.atlassian\.net", host)
            or parsed.path != f"/browse/{key}"):
        return None
    return url


def public_jira(row: dict[str, Any]) -> dict[str, Any]:
    """ACL-3100: the stored Jira link is shown only when it passes ``_jira_url``; also for rows
    saved before this check (finished rows are never polled again)."""
    if not row.get("jira_issue_url"):
        return row
    url = _jira_url(row.get("jira_issue_url"), row.get("jira_issue_key"))
    return row if url == row.get("jira_issue_url") else {**row, "jira_issue_url": url}


def _clean_items(items: Any, rid: Any = None) -> Any:
    """Per-source n8n reason: ``error`` (or ``reason``) as a short text; other keys untouched."""
    if not isinstance(items, list):
        return items
    cleaned = []
    for item in items:
        if isinstance(item, dict) and ("error" in item or "reason" in item):
            item = dict(item)
            reason = (_reason(item.get("error"), "item error", rid)
                      or _reason(item.get("reason"), "item reason", rid))
            if reason:
                item["error"] = reason
            else:
                item.pop("error", None)
        cleaned.append(item)
    return cleaned


def merge_status(local: dict[str, Any], upstream: dict[str, Any]) -> dict[str, Any]:
    status = str(upstream.get("status") or local.get("status") or "unknown").lower()
    if status not in _STATUSES:
        status = "unknown"
    merged = dict(local)
    for key in (
        "jira_issue_key", "jira_issue_url", "jira_status", "dispatch_state", "result_urls",
        "result_items", "error", "created_at", "updated_at", "completed_at", "stage", "stage_updated_at",
    ):
        if key in upstream:
            merged[key] = upstream[key]
    # ACL-3100: n8n texts are shown to the buyer — short strings only, the Jira link only to its task.
    rid = merged.get("request_id")
    if "jira_issue_url" in upstream or "jira_issue_key" in upstream:
        merged["jira_issue_url"] = _jira_url(merged.get("jira_issue_url"), merged.get("jira_issue_key"))
    if "jira_status" in upstream:
        jira_status = _short_text(merged.get("jira_status"), JIRA_STATUS_MAX + 1)
        merged["jira_status"] = jira_status if jira_status and len(jira_status) <= JIRA_STATUS_MAX else None
        if merged["jira_status"] is None and upstream["jira_status"] not in (None, ""):
            _LOG.warning("Limited_QA %s: n8n jira_status not shown (%.80r)", rid, upstream["jira_status"])
    if "error" in upstream:
        merged["error"] = _reason(merged.get("error"), "error", rid)
    if "result_items" in upstream:
        merged["result_items"] = _clean_items(merged.get("result_items"), rid)
    # ACL-3081: an optional n8n field (requested from its owner); only a short code passes.
    merged["stage"] = _clean_stage(merged.get("stage"))
    stamp = merged.get("stage_updated_at")
    merged["stage_updated_at"] = stamp if isinstance(stamp, str) and 0 < len(stamp) <= 40 else None
    merged["status"] = status
    merged["terminal"] = status in _TERMINAL
    return merged


def create_tracking_link(request_id: str, asset: Any, domain_id: Any, requester_id: Any = None) -> dict[str, Any]:
    """ACL-3045: Keitaro offers + one campaign for the landing pages this request created.

    Country, account and links come from the stored record; the browser
    only chooses the asset name and the tracking domain.  One request makes at
    most one campaign.

    ACL-3111: the browser may also choose the Keitaro manager (``requester_id``);
    without it the record's requester is used.  The record's own requester (the
    n8n/Jira reporter) is never changed; the link carries its own.
    """
    record = get_request(request_id)
    if record is None:
        raise keitaro.ValidationError("Request not found.")
    if record.get("keitaro"):
        return record
    if record.get("status") not in ("succeeded", "mixed") or not record.get("result_urls"):
        raise keitaro.ValidationError("The landing pages are not ready yet.")
    try:
        domain = int(domain_id)
    except (TypeError, ValueError):
        raise keitaro.ValidationError("Choose a tracking domain.") from None
    code, region, language = keitaro.geo_for(record.get("country"))
    who = requester_id if requester_id not in (None, "") else record.get("requester_id")
    m = keitaro.manager(who)  # "no Keitaro setup" before any Keitaro call (ACL-3111, 1106)
    name = keitaro.offer_name(m["id"], region, record.get("facebook_account"), language, asset, code)
    rid = record["request_id"]
    with _STORE_LOCK:
        if rid in _KEITARO_BUSY:
            raise keitaro.ValidationError("The tracking link is already being created.")
        _KEITARO_BUSY.add(rid)
    try:
        record = get_request(rid) or record
        if record.get("keitaro"):
            return record
        link = _KEITARO_UNSAVED.get(rid)
        if link is not None:
            # R3: a link Keitaro already made is saved only under the manager it was made for
            owner = str(link.get("requester_id") or keitaro.code_for(record.get("requester_id")))
            if not owner:
                _LOG.warning("ACL-3111: unsaved Keitaro link of request %s has no manager", rid)
                raise keitaro.ValidationError(
                    f"Campaign {link.get('campaign_id')} was already created in Keitaro ({link.get('tracking_url')}) "
                    "but its manager is unknown. Save it in Keitaro by hand or restart ACL.")
            if owner != m["id"]:
                known = keitaro.MANAGERS.get(owner) or {}
                shown = str(link.get("manager") or known.get("name") or owner or "another manager")
                raise keitaro.ValidationError(
                    f"A tracking link was already created in Keitaro for {shown}. Choose {shown} to save it.")
        else:
            created = keitaro.create_tracking_link(
                m["id"], region, name, record["result_urls"], record.get("facebook_account"), domain)
            # ACL-3147: the asset is kept, so "last used" is exact for new links
            link = {**created, "name": name, "requester_id": m["id"], "manager": m["name"],
                    "asset": _asset_text(str(asset or ""))}
        return _save_link(rid, record, link)
    finally:
        _KEITARO_BUSY.discard(rid)


def _save_link(rid: str, record: dict[str, Any], link: dict[str, Any]) -> dict[str, Any]:
    for attempt in range(_SAVE_ATTEMPTS):
        try:
            saved = save_request({**(get_request(rid) or record), "keitaro": link})
        except Exception as exc:  # noqa: BLE001 — диск или замок; кампания в Keitaro уже есть
            if attempt + 1 < _SAVE_ATTEMPTS:
                time.sleep(0.5)
                continue
            _KEITARO_UNSAVED[rid] = link
            raise keitaro.KeitaroError(
                f"Campaign {link.get('campaign_id')} was created ({link.get('tracking_url')}) "
                "but could not be saved here. Press the button again to save it.") from exc
        _KEITARO_UNSAVED.pop(rid, None)
        return saved
    raise AssertionError("unreachable")


def repair_tracking_urls(backup: Any, timeout: float = 2.0) -> int:
    """ACL-3124: add the Facebook query to bare Keitaro links of the Generate records; returns how many changed.

    Reads the store as it is (no UUID filter, no re-sort, no cap: those belong to the normal writers), changes only
    ``keitaro.tracking_url`` and keeps the rows in their order. ``backup(path)`` copies the original first; if it
    raises, nothing is written. A malformed store is left alone with a warning. The store lock is waited on for
    ``timeout`` seconds at most (TimeoutError): another ACL process must not hold up the dashboard start.
    """
    path = _history_path()
    if not _STORE_LOCK.acquire(timeout=timeout):
        raise TimeoutError("the Generate records are busy")
    try:
        return _repair_tracking_urls_locked(path, backup, timeout)
    finally:
        _STORE_LOCK.release()


def _repair_tracking_urls_locked(path: Path, backup: Any, timeout: float) -> int:
    from src.keitaro import fb_query as _fq

    with machine_file_lock(Path(get_local_config_dir()) / _LOCK_NAME, timeout=timeout):
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return 0
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            payload = None
        rows = payload.get("requests") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            _LOG.warning("ACL-3124: the Generate records file is not readable; its links were not repaired")
            return 0
        changed = 0
        for row in rows:
            link = row.get("keitaro") if isinstance(row, dict) else None
            url = link.get("tracking_url") if isinstance(link, dict) else None
            if isinstance(url, str):
                fixed = _fq.with_fb_query(url.strip())
                if fixed != url.strip():
                    link["tracking_url"] = fixed
                    changed += 1
        if changed:
            saved = backup(path)
            try:
                _atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
            except OSError as exc:
                _LOG.warning("ACL-3124: %s was not rewritten (%s); the original is in %s", path.name,
                             exc.strerror or type(exc).__name__, getattr(saved, "name", "the backup"))
                raise
        return changed
