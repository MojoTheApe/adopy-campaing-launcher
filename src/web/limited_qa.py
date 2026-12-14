"""ACM client and local request history for Limited_QA duplication (DEV or PROD).

The browser never receives the n8n token.  This module is the same-origin,
server-side boundary between the local ACM dashboard and the n8n webhook of
one explicitly chosen environment (``ACL_LIMITED_QA_ENV`` = ``dev`` or
``prod``; anything else keeps the feature off).  DEV needs a webhook with the
random ``acm-dev-`` path; PROD (ACL-3189) calls only its two fixed paths on
``PROD_HOST`` with its own header and token, and sends a ``requester_id`` only
from the machine's PROD Campaign Manager list.  Variables of one environment
are never read in the other.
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
import traceback
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from config.paths import (_atomic_write, get_limited_qa_dev_requesters_path, get_limited_qa_prod_requesters_path,
                          get_local_config_dir, machine_file_lock)
from src.analysis_agent import account_names, country_names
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


class LimitedQaOtherEnvironmentError(LimitedQaError):
    """ACL-3189: a request of the other environment is never resent (answered with 409)."""


#: ACL-3189: the PROD side, confirmed by the landing team (ACL-3190). One host and two fixed paths.
PROD_HOST = "maragents.cloud"
PROD_INTAKE_PATH = "/webhook/acm-prod-limited-qa"
PROD_INTAKE_URL = f"https://{PROD_HOST}{PROD_INTAKE_PATH}"
PROD_IDEMPOTENCY_PREFIX = "acm-prod:"
DEV_IDEMPOTENCY_PREFIX = "acm-dev:"


@dataclass(frozen=True)
class _Env:
    """ACL-3189: everything that differs between DEV and PROD, in one place."""
    name: str
    title: str                 # "DEV" / "PROD" in texts about the environment itself
    automation: str            # how user texts name the automation
    label: str                 # "n8n DEV" / "n8n": logs and the ACL-3177 submit texts
    url_vars: tuple[str, ...]
    token_vars: tuple[str, ...]
    token_header: str
    extra_headers: tuple[tuple[str, str], ...]
    idem_prefix: str


_ENVS = {
    "dev": _Env("dev", "DEV", "The DEV automation", "n8n DEV", ("ACL_LIMITED_QA_INTAKE_URL", "ACM_LIMITED_QA_URL"),
                ("ACL_LIMITED_QA_TOKEN", "ACM_DEV_TOKEN"), "X-ACM-DEV-Token",
                (("X-ACM-DEV-Environment", "dev"),), DEV_IDEMPOTENCY_PREFIX),
    "prod": _Env("prod", "PROD", "The LP duplication automation (n8n)", "n8n", ("ACM_PROD_LIMITED_QA_URL",),
                 ("ACM_PROD_TOKEN",), "X-ACM-PROD-Token", (), PROD_IDEMPOTENCY_PREFIX),
}


def _env_of(name: Any) -> _Env:
    """ACL-3189 review F2: an unknown name is an error, never silently DEV."""
    env = _ENVS.get(name) if isinstance(name, str) else None
    if env is None:
        raise LimitedQaConfigError("LP duplication is disabled: ACL_LIMITED_QA_ENV must be dev or prod.")
    return env


@dataclass(frozen=True)
class LimitedQaConfig:
    environment: str
    intake_url: str
    token: str = field(repr=False)
    requesters: dict[str, str] | None = field(default=None, repr=False)

    relay_key: str = field(default="", repr=False)

    @property
    def env(self) -> _Env:
        return _env_of(self.environment)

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


def _valid_prod_webhook_url(value: str) -> bool:
    """ACL-3189: PROD accepts exactly its fixed intake URL (no other host, path, port, query or slash)."""
    return value == PROD_INTAKE_URL


def _env(*names: str) -> tuple[str, str]:
    """First non-empty value among ``names`` and the name it came from."""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value, name
    return "", ""


def with_buyers_config(config: LimitedQaConfig) -> LimitedQaConfig:
    """Fetch the current buyer list only for web submissions, never on the event loop."""
    if not config.relay_key:
        return config
    try:
        response = requests.get(config.intake_url + "-buyers", headers=_headers(config),
                                timeout=(3.05, 10), allow_redirects=False)
        if response.status_code == 200:
            return replace(config, requesters=_parse_prod_requesters(response.content))
    except (requests.RequestException, ValueError):
        pass
    raise LimitedQaConfigError("LP duplication is unavailable. Check the web server configuration.")


def submission_config() -> LimitedQaConfig:
    return with_buyers_config(load_config())


def load_config() -> LimitedQaConfig:
    if os.environ.get("ACL_WEB_USER", "").strip():
        from src.web import user_accounts

        hub = user_accounts.hub_url()
        key = user_accounts.load_key()
        relay = os.environ.get("ACL_WEB_RELAY_KEY", "")
        if not key or not re.fullmatch(r"https://[A-Za-z0-9.-]+", hub) or not re.fullmatch(r"[!-~]{32,256}", relay):
            raise LimitedQaConfigError("LP duplication is unavailable on this web server.")
        return LimitedQaConfig("prod", hub + "/v1/limited-qa", key, relay_key=relay)
    # ACL-3019: DEV machines were provisioned with ACM_LIMITED_QA_URL and
    # ACM_DEV_TOKEN; those names are accepted for the URL and token, but DEV
    # is never implied — ACL_LIMITED_QA_ENV=dev stays required (fail closed).
    # ACL-3189: ``prod`` is the other explicit choice. Each environment reads only its own
    # variables, so a DEV token never goes to PROD and a PROD token never goes to DEV.
    environment = os.environ.get("ACL_LIMITED_QA_ENV", "").strip().lower()
    env = _ENVS.get(environment)
    if env is None:
        raise LimitedQaConfigError("LP duplication is disabled: ACL_LIMITED_QA_ENV must be dev or prod.")
    intake_url, _ = _env(*env.url_vars)
    token, _ = _env(*env.token_vars)
    if env.name == "dev":
        if not _valid_dev_webhook_url(intake_url):
            raise LimitedQaConfigError("LP duplication is disabled: the DEV n8n webhook URL is not trusted.")
    else:
        # The URL is fixed in code; ACM_PROD_LIMITED_QA_URL, when set, must be exactly that URL.
        if intake_url and not _valid_prod_webhook_url(intake_url):
            raise LimitedQaConfigError("LP duplication is disabled: the PROD n8n webhook URL is not trusted.")
        intake_url = PROD_INTAKE_URL
    if len(token) < 32 or token.startswith("__"):
        raise LimitedQaConfigError(f"LP duplication is disabled: the {env.title} integration token is missing.")
    if env.name == "prod" and not (token.isascii() and token.isprintable() and " " not in token):
        # a header library error would quote the value; such a token is refused before any request
        raise LimitedQaConfigError("LP duplication is disabled: the PROD integration token is invalid.")
    if env.name == "prod":
        prod_requesters()  # no Campaign Manager list on this machine -> PROD stays off (Q2)
    else:
        _dev_requesters_file()  # ACL-3164 (§7a.7): an invalid DEV list turns DEV off; a missing one does not
    return LimitedQaConfig(environment=env.name, intake_url=intake_url, token=token)


def automation_name() -> str:
    """How user texts name the configured automation; "The automation" when none is configured."""
    try:
        return load_config().env.automation
    except Exception:  # noqa: BLE001 — review F4: it only names the automation inside an error text
        return "The automation"


_AVAILABILITY_WARNED: set[type] = set()


def availability() -> dict[str, Any]:
    """Never raises: it runs in the sidebar of every page (ACL-3189 R5)."""
    try:
        config = load_config()
    except Exception as exc:  # noqa: BLE001
        if not isinstance(exc, LimitedQaConfigError):
            if type(exc) not in _AVAILABILITY_WARNED:  # review F3: once per kind, with where it failed
                _AVAILABILITY_WARNED.add(type(exc))
                # the frames only: an exception message may quote a token
                _LOG.warning("Limited_QA: the configuration could not be read (%s)\n%s", type(exc).__name__,
                             "".join(traceback.format_tb(exc.__traceback__)).rstrip())
            exc = LimitedQaConfigError("LP duplication is disabled: its configuration could not be read.")
        environment = os.environ.get("ACL_LIMITED_QA_ENV", "").strip().lower()
        return {"enabled": False, "environment": environment if environment in _ENVS else "",
                "reason": str(exc)}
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


# ── ACL-3189: the PROD Campaign Manager list (machine config, never the repo) ──
#
# ``limited_qa_prod_requesters.json`` next to the other machine settings:
# ``{"version": 1, "requesters": [{"name": "<CM name as in the stats>", "requester_id": "<PROD value>"}]}``.
# It is read only when the file changes (path, mtime, size); a missing or invalid list keeps PROD off.
# At most 100 characters: the limit every stored requester value is checked against on Retry (review F1).
_PROD_REQUESTER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@:-]{0,99}$")
_PROD_REQUESTERS_MAX = 100
_PROD_LIST_MAX_BYTES = 64 * 1024
_PROD_LIST_INVALID = "LP duplication is disabled: the PROD Campaign Manager list is missing or invalid."
_prod_requesters_cache: tuple[tuple, dict[str, str] | str] | None = None
_prod_requesters_warned: tuple | None = None
_PROD_LOCK = threading.Lock()


def _parse_prod_requesters(raw: bytes) -> dict[str, str]:
    """name -> requester_id, or ValueError naming what is wrong (never a value from the file)."""
    if len(raw) > _PROD_LIST_MAX_BYTES:
        raise ValueError(f"it is larger than {_PROD_LIST_MAX_BYTES // 1024} KiB")
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):  # deep nesting must not reach the sidebar
        raise ValueError("it is not JSON") from None
    version = payload.get("version") if isinstance(payload, dict) else None
    if type(version) is not int or version != 1:
        raise ValueError("its version is not 1")
    rows = payload.get("requesters")
    if not isinstance(rows, list) or not 1 <= len(rows) <= _PROD_REQUESTERS_MAX:
        raise ValueError(f"it needs 1-{_PROD_REQUESTERS_MAX} requesters")
    table: dict[str, str] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"row {index + 1} is not an object")
        name = " ".join(str(row.get("name") or "").split()) if isinstance(row.get("name"), str) else ""
        rid = row.get("requester_id")
        if not 1 <= len(name) <= 100:
            raise ValueError(f"row {index + 1} has no valid name")
        if not isinstance(rid, str) or not _PROD_REQUESTER_ID_RE.fullmatch(rid):
            raise ValueError(f"row {index + 1} has no valid requester_id")
        if any(name.casefold() == known.casefold() for known in table):
            raise ValueError(f"row {index + 1} repeats a name")
        if rid in table.values():
            raise ValueError(f"row {index + 1} repeats a requester_id")
        table[name] = rid
    names = {name.casefold() for name in table}
    for index, rid in enumerate(table.values()):
        if rid.casefold() in names:  # a stored id is matched before a name: it must not be one
            raise ValueError(f"row {index + 1} has a requester_id that is another row's name")
    return table


def prod_requesters() -> dict[str, str]:
    """ACL-3189: the PROD Campaign Manager list of this machine, or ``LimitedQaConfigError``.

    Stat on every call, read only when the file changed (the sidebar asks on every render).
    A problem is logged once per file state, naming the file and the problem, never its content."""
    global _prod_requesters_cache, _prod_requesters_warned
    path = Path(get_limited_qa_prod_requesters_path())
    problem = ""
    try:
        st = path.stat()
        state: tuple = (str(path), st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        state, problem = (str(path), None, None), "it is missing"
    except (OSError, ValueError) as exc:  # review F4/F5: access denied or an odd path is not "missing"
        state, problem = (str(path), None, type(exc).__name__), f"it cannot be read ({type(exc).__name__})"
    with _PROD_LOCK:
        cached = _prod_requesters_cache
        if cached is None or cached[0] != state:
            if problem:
                result: dict[str, str] | str = problem
            elif state[2] > _PROD_LIST_MAX_BYTES:  # review F5: never read a huge file on the sidebar path
                result = f"it is larger than {_PROD_LIST_MAX_BYTES // 1024} KiB"
            else:
                try:
                    result = _parse_prod_requesters(path.read_bytes())
                except OSError as exc:
                    result = f"it cannot be read ({type(exc).__name__})"
                except ValueError as exc:
                    result = str(exc)
                except Exception as exc:  # noqa: BLE001 — R5: a broken list only keeps PROD off
                    result = f"it cannot be read ({type(exc).__name__})"
            _prod_requesters_cache = cached = (state, result)
        result = cached[1]
        if isinstance(result, str):
            if _prod_requesters_warned != state:
                _prod_requesters_warned = state
                _LOG.warning("ACL-3189: the PROD Campaign Manager list %s is not usable: %s", path, result)
            raise LimitedQaConfigError(_PROD_LIST_INVALID)
        return dict(result)


# ── ACL-3164: the DEV Campaign Manager list (no names in the repo) ──
#
# ``limited_qa_dev_requesters.json`` (same schema as the PROD file) wins when present; an invalid one
# turns DEV off like PROD. Without it the list is derived from the machine's BI manager map (ACL-3162):
# a two-word ASCII name "First Last" -> "first.last", the rule every DEV backend id followed. Other
# names are skipped (they need the file). No map and no file: an empty list ("not set up").
_DEV_LIST_INVALID = ("LP duplication is disabled: the DEV Campaign Manager list is invalid "
                     "(limited_qa_dev_requesters.json).")
_NO_REQUESTER_LIST = ("LP duplication has no Campaign Manager list on this computer: the BI manager map "
                      "or limited_qa_dev_requesters.json is missing.")
_dev_map_failed: set[str] = set()
_DEV_NAME_RE = re.compile(r"^[A-Za-z]+ [A-Za-z]+$")
_dev_requesters_cache: tuple[tuple, dict[str, str] | str] | None = None
_dev_requesters_warned: tuple | None = None
_dev_skipped_logged: int | None = None
_DEV_LOCK = threading.Lock()


def _dev_requesters_file() -> dict[str, str] | None:
    """The machine DEV list, ``None`` when there is no file, ``LimitedQaConfigError`` when it is invalid.

    Read only when the file changes; a problem is logged once per file state, never with a value."""
    global _dev_requesters_cache, _dev_requesters_warned
    path = Path(get_limited_qa_dev_requesters_path())
    try:
        st = path.stat()
        state: tuple = (str(path), st.st_mtime_ns, st.st_size)
        problem = ""
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:  # access denied or an odd path is not "missing"
        state, problem = (str(path), None, type(exc).__name__), f"it cannot be read ({type(exc).__name__})"
    with _DEV_LOCK:
        cached = _dev_requesters_cache
        if cached is None or cached[0] != state:
            if problem:
                result: dict[str, str] | str = problem
            elif state[2] > _PROD_LIST_MAX_BYTES:
                result = f"it is larger than {_PROD_LIST_MAX_BYTES // 1024} KiB"
            else:
                try:
                    result = _parse_prod_requesters(path.read_bytes())  # §7a.1: the PROD parser, unchanged
                except OSError as exc:
                    result = f"it cannot be read ({type(exc).__name__})"
                except ValueError as exc:
                    result = str(exc)
                except Exception as exc:  # noqa: BLE001 — a broken list only keeps DEV off
                    result = f"it cannot be read ({type(exc).__name__})"
            _dev_requesters_cache = cached = (state, result)
        result = cached[1]
        if isinstance(result, str):
            if _dev_requesters_warned != state:
                _dev_requesters_warned = state
                _LOG.warning("ACL-3164: the DEV Campaign Manager list %s is not usable: %s", path, result)
            raise LimitedQaConfigError(_DEV_LIST_INVALID)
        return dict(result)


def _dev_requesters_from_map() -> dict[str, str]:
    """Name -> "first.last" for the two-word ASCII names of the BI map; ``{}`` without a map. Never raises."""
    global _dev_skipped_logged
    try:
        from src.analysis_agent import cm_map

        names = [" ".join(str(n).split()) for n in (cm_map.load_cm_map() or {}).values()]
    except Exception as exc:  # noqa: BLE001 — no map means no DEV list, never a broken page
        if type(exc).__name__ not in _dev_map_failed:  # once per kind of fault, with its frames
            _dev_map_failed.add(type(exc).__name__)
            _LOG.warning("ACL-3164: the BI manager map could not be read for the DEV list (%s)",
                         type(exc).__name__, exc_info=True)
        return {}
    table = {name: ".".join(name.split()).casefold() for name in names if _DEV_NAME_RE.fullmatch(name)}
    skipped = len(set(names)) - len(table)
    if skipped and _dev_skipped_logged != skipped:
        _dev_skipped_logged = skipped
        _LOG.info("ACL-3164: %d BI map names are not in the DEV list (not two plain words); "
                  "limited_qa_dev_requesters.json can add them", skipped)
    return table


def dev_requesters() -> dict[str, str]:
    """ACL-3164: the DEV Campaign Manager list: the machine file, else derived from the BI map, else ``{}``.

    ``LimitedQaConfigError`` only for a DEV file that is present but invalid."""
    from_file = _dev_requesters_file()
    return from_file if from_file is not None else _dev_requesters_from_map()


def _requester_table(environment: str) -> dict[str, str]:
    return prod_requesters() if environment == "prod" else dev_requesters()


def requester_name(requester_id: Any, environment: str, table: dict[str, str] | None = None) -> str | None:
    """ACL-3189 (R6): the CM name a requester_id stands for in that environment's list, or ``None``."""
    try:
        table = _requester_table(environment) if table is None else table
    except LimitedQaConfigError:
        return None
    return next((name for name, rid in table.items() if rid == requester_id), None)


def _normalize_requester(value: Any, known: Any, environment: str = "dev", table: dict[str, str] | None = None) -> str:
    """ACL-3019: the Campaign Manager the backend maps to the Jira Reporter.

    ``known`` is the CM list ACM already shows (stats ``CM`` column).  ``None``
    skips the membership check — used on retry, which must resend the original
    request unchanged even if the stats moved on.  ACL-3189: the value comes from the
    environment's own list (PROD: the machine file), checked before any network call.
    """
    requester = re.sub(r"\s+", " ", str(value or "").strip())
    if not requester:
        raise LimitedQaValidationError("Choose a Campaign Manager.")
    if len(requester) > 100:
        raise LimitedQaValidationError("Campaign Manager is invalid.")
    if known is not None and requester not in set(known):
        raise LimitedQaValidationError("Choose a Campaign Manager from the list.")
    if known is not None and table is not None and requester in table.values():
        raise LimitedQaValidationError("Choose a configured Campaign Manager.")
    return _backend_requester_id(requester, _requester_table(environment) if table is None else table)


def _backend_requester_id(requester: str, table: dict[str, str] | None = None) -> str:
    """Manager name from the stats -> backend value; a stored value of the same list passes unchanged."""
    table = dev_requesters() if table is None else table
    if not table:  # review F1: an empty list is a setup problem of this computer, not of the chosen CM
        _LOG.warning("ACL-3164: LP duplication has no Campaign Manager list (no DEV file, no usable BI map)")
        raise LimitedQaValidationError(_NO_REQUESTER_LIST)
    if requester in table.values():
        return requester
    wanted = requester.casefold()
    value = next((rid for name, rid in table.items() if name.casefold() == wanted), "")
    if not value:
        raise LimitedQaValidationError("This Campaign Manager is not set up for LP duplication yet.")
    return value


def normalize_submission(
    data: Any,
    *,
    request_id: str | None = None,
    idempotency_key: str | None = None,
    known_requesters: Any = None,
    environment: str = "dev",
    requester_table: dict[str, str] | None = None,
) -> dict[str, Any]:
    env = _ENVS.get(environment)
    if env is None:
        raise LimitedQaConfigError("LP duplication is disabled: ACL_LIMITED_QA_ENV must be dev or prod.")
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
    idem = str(idempotency_key or _idempotency_key(env, rid)).strip()
    if not re.fullmatch(re.escape(env.idem_prefix) + r"[A-Za-z0-9][A-Za-z0-9._:-]{7,151}", idem):
        raise LimitedQaValidationError("Idempotency key is invalid.")
    return {
        "request_id": rid,
        "idempotency_key": idem,
        "source_urls": source_urls,
        "target_domain": canonical_root_domain(data.get("target_domain")),
        "country": _normalize_country(data.get("country")),
        "facebook_account": _normalize_account(data.get("facebook_account")),
        "requester_id": _normalize_requester(data.get("requester_id"), known_requesters, env.name, requester_table),
    }


def _idempotency_key(env: _Env, rid: str) -> str:
    """The agreed format: ``acm-dev:<request_id>`` / ``acm-prod:<request_id>`` (ACL-3190)."""
    return f"{env.idem_prefix}{rid}"


def _headers(config: LimitedQaConfig) -> dict[str, str]:
    if config.relay_key:
        return {"Authorization": "Bearer " + config.token, "X-ACL-Web-Relay": config.relay_key,
                "Content-Type": "application/json"}
    env = config.env
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        env.token_header: config.token,
        **dict(env.extra_headers),
    }


def _request_options(config: LimitedQaConfig) -> dict[str, Any]:
    """ACL-3189 (M1), ACL-3204: no environment follows a redirect — requests would send the token header
    to whatever host the redirect names."""
    return {"allow_redirects": False}


def _scrub(value: Any, token: str) -> Any:
    """ACL-3189 (R4): the configured token never comes back from an upstream answer (texts, lists, objects)."""
    if not token:
        return value
    if isinstance(value, str):
        return value.replace(token, "<hidden>")
    if isinstance(value, list):
        return [_scrub(item, token) for item in value]
    if isinstance(value, dict):
        return {_scrub(key, token): _scrub(item, token) for key, item in value.items()}
    return value


def _json_response(response: requests.Response, config: LimitedQaConfig | None = None) -> dict[str, Any]:
    automation = config.env.automation if config is not None else "The DEV automation"
    token = config.token if config is not None else ""
    if 300 <= int(response.status_code or 0) < 400:
        raise LimitedQaUpstreamError(f"{automation} answered with a redirect, which is not followed.",
                                     status_code=502)
    try:
        payload = response.json()
    except ValueError as exc:
        raise LimitedQaUpstreamError(f"{automation} returned an invalid response.", status_code=502) from exc
    if not isinstance(payload, dict):
        raise LimitedQaUpstreamError(f"{automation} returned an invalid response.", status_code=502)
    payload = _scrub(payload, token)
    if config and config.relay_key:
        payload = _scrub(payload, config.relay_key)
    if response.status_code >= 400:
        message = str(payload.get("error") or f"{automation} rejected the request.")[:500]
        raise LimitedQaUpstreamError(message, status_code=502)
    return payload


_AUTOMATION = "The LP duplication automation (n8n DEV)"
_SAME_ID = "Retry uses the same request ID."


def _submit_name(config: LimitedQaConfig | None) -> str:
    """ACL-3189: the automation as submit texts name it — "(n8n DEV)" in DEV (ACL-3177), "(n8n)" in PROD."""
    return _AUTOMATION if config is None or config.env.name == "dev" else f"The LP duplication automation ({config.env.label})"


def submit_failure_text(exc: BaseException, config: LimitedQaConfig | None = None) -> str:
    """ACL-3177: a slow automation (it may have the request) is told apart from an unreachable one."""
    automation = _submit_name(config)
    if isinstance(exc, requests.ConnectionError):  # also ConnectTimeout, SSLError, proxy and DNS errors
        return f"{automation} could not be reached (connection failed). {_SAME_ID}"
    if isinstance(exc, requests.Timeout):
        return f"{automation} did not answer within 35 s; it may still have received the request. {_SAME_ID}"
    return f"{automation} did not confirm whether the request was accepted. {_SAME_ID}"


class LimitedQaClient:
    def __init__(self, config: LimitedQaConfig, session: requests.Session | Any | None = None) -> None:
        self.config = config
        self.session = session or requests.Session()

    def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self.session.post(
                self.config.intake_url,
                headers=_headers(self.config),
                json=({**payload, "buyer": requester_name(payload["requester_id"], "prod", self.config.requesters)}
                      if self.config.relay_key else payload),
                timeout=(3.05, 35),
                **_request_options(self.config),
            )
        except requests.RequestException as exc:
            # ACL-3177 (R9): say which failure it was and log its class with the request id; the token
            # and the webhook path never reach the log or the text.
            _LOG.warning("Limited_QA %s: the %s intake failed (%s)", payload.get("request_id"),
                         self.config.env.label, type(exc).__name__)
            raise LimitedQaUpstreamError(submit_failure_text(exc, self.config), ambiguous=True,
                                         status_code=502) from exc
        if 300 <= int(response.status_code or 0) < 400:
            # ACL-3189 (M1), ACL-3204: a redirected intake may or may not have the request; Retry keeps the IDs.
            # Logged without its Location (where it points is not ours to record).
            _LOG.warning("Limited_QA %s: the %s intake answered with a redirect (HTTP %s), not followed",
                         payload.get("request_id"), self.config.env.label, response.status_code)
            raise LimitedQaUpstreamError(
                f"{_submit_name(self.config)} answered with a redirect; it may or may not have the request. "
                f"{_SAME_ID}", ambiguous=True, status_code=502)
        return _json_response(response, self.config)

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
                **_request_options(self.config),
            )
        except requests.RequestException as exc:
            raise LimitedQaUpstreamError(
                f"Could not read the {self.config.env.title} automation status.", ambiguous=True) from exc
        return _json_response(response, self.config)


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
    stored = next((row for row in rows if row.get("request_id") == rid), None) or {}
    # ACL-3045: опрос статуса мог прочитать запись до того, как к ней приписали ссылку Keitaro.
    linked = stored.get("keitaro")
    if linked and not safe.get("keitaro"):
        safe["keitaro"] = linked
    # ACL-3102 (B6): a save from an older copy keeps the newer landing check and the "ready" time.
    check = stored.get("landing_check")
    incoming = safe.get("landing_check")
    if isinstance(check, dict) and (not isinstance(incoming, dict) or
                                    str(incoming.get("checked_at") or "") < str(check.get("checked_at") or "")):
        safe["landing_check"] = check
    if stored.get("ready_seen_at") and not safe.get("ready_seen_at"):
        safe["ready_seen_at"] = stored["ready_seen_at"]
    rows = [row for row in rows if row.get("request_id") != rid]
    rows.append(safe)
    rows = sorted(rows, key=lambda row: str(row.get("created_at") or ""), reverse=True)[:100]
    _atomic_write(_history_path(), json.dumps({"version": 1, "requests": rows}, ensure_ascii=False, indent=2).encode("utf-8"))


def save_request(record: dict[str, Any]) -> dict[str, Any]:
    safe = _safe_record(record)
    with _STORE_LOCK, machine_file_lock(Path(get_local_config_dir()) / _LOCK_NAME):
        _store_unlocked(_load_unlocked(), safe)
    return safe


def save_landing_check(request_id: str, check: dict[str, Any]) -> dict[str, Any] | None:
    """ACL-3102 (R4): set only ``landing_check`` on the latest stored row (never an older copy of it).

    Returns the stored check, or ``None`` when the request is no longer in the history."""
    rid = str(request_id or "").lower()
    if not _UUID_RE.fullmatch(rid):
        raise LimitedQaValidationError("Request ID is invalid.")
    with _STORE_LOCK, machine_file_lock(Path(get_local_config_dir()) / _LOCK_NAME):
        rows = _load_unlocked()
        row = next((r for r in rows if r.get("request_id") == rid), None)
        if row is None:
            return None
        previous = row.get("landing_check") if isinstance(row.get("landing_check"), dict) else {}
        attempts = previous.get("attempts")
        stored = {**check,
                  "first_checked_at": previous.get("first_checked_at") or check.get("checked_at"),
                  "attempts": (attempts if isinstance(attempts, int) and attempts >= 0 else 0) + 1}
        _store_unlocked(rows, _safe_record({**row, "landing_check": stored}))
    return stored


def row_environment(row: Any) -> str:
    """ACL-3189: the environment a history row was sent to; rows without the field are DEV."""
    value = row.get("environment") if isinstance(row, dict) else None
    return value if value in _ENVS else "dev"


def environment_title(name: Any) -> str:
    return _env_of(name).title


def _account_key(value: Any) -> str:
    return " ".join(str(value or "").split()).lower()


# ACL-3225: one country comparison for requests, Keitaro links and the account map.
country_key = country_names.link_country_key


def _same_copy(row: dict[str, Any], record: dict[str, Any]) -> bool:
    return (str(row.get("target_domain") or "") == str(record.get("target_domain") or "")
            and sorted(row.get("source_urls") or []) == sorted(record.get("source_urls") or []))


def reserve_submission(record: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """ACL-3073: save a new request unless the account already has this one in this country.

    ACL-3225: the key is account + country, so requests of other countries of the account run in parallel.
    A repeated press (same account, country, domain and sources) returns the original
    request — running, unknown or done — with ``True`` and nothing is sent again;
    only a failed original may be sent anew. Another request while the account's
    newest request in this country is still running is refused. Check and save share one lock, so two
    quick presses cannot both get through.
    """
    safe = _safe_record(record)
    account = _account_key(safe.get("facebook_account"))
    country = country_key(safe.get("country"))
    environment = row_environment(safe)
    with _STORE_LOCK, machine_file_lock(Path(get_local_config_dir()) / _LOCK_NAME):
        rows = _load_unlocked()
        # Only a request for a named account can be a repeated press: without an account
        # (the standalone LP duplication page) every submission is sent (review D2).
        # ACL-3189 (R3): a row of the other environment is never polled again, so it is neither
        # an original nor a busy request.
        same_account = sorted(
            (_expire_unsent(row) for row in rows
             if account and _account_key(row.get("facebook_account")) == account
             and country_key(row.get("country")) == country
             and row_environment(row) == environment),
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
            raise LimitedQaBusyError("A request for this account and country is in progress. Wait until it finishes.")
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


#: ACL-3148 review: a broken name map is reported with its traceback once per error type, not on every poll.
_BUYER_WARNED: set[str] = set()


def _warn_buyer(message: str, rid: Any, exc: BaseException) -> None:
    kind = type(exc).__name__
    _LOG.warning(message + " (%s)", rid, kind, exc_info=kind not in _BUYER_WARNED)
    _BUYER_WARNED.add(kind)


def buyer_code(record: Any) -> str:
    """ACL-3148: the Keitaro manager code of a request: its link's manager, else its requester; ``""``.

    Never raises: an odd row only has no buyer."""
    try:
        if not isinstance(record, dict):
            return ""
        link = record.get("keitaro")
        code = str(link.get("requester_id") or "") if isinstance(link, dict) else ""
        if code in keitaro.MANAGERS:
            return code
        # ACL-3189 (R6): a PROD row keeps the CM name; its PROD requester_id may not be a known form
        return keitaro.code_for(record.get("requester_name") or record.get("requester_id")) or ""
    except Exception as exc:  # noqa: BLE001 — the filter shows the row under "No Keitaro manager"
        _warn_buyer("ACL-3148: no buyer for request %s", record.get("request_id"), exc)
        return ""


def with_buyers(rows: Any) -> Any:
    """ACL-3148: copies of the rows with ``buyer_code`` and ``buyer_name`` for the /limited-qa "Show" filter.

    Each distinct (link manager, requester) pair is mapped once per call (``code_for`` reads
    ``bi_cm_map.json``). Never raises; a failed row gets ``""`` for both."""
    if not isinstance(rows, list):
        return rows
    seen: dict[str, str] = {}
    out: list[Any] = []
    names = keitaro._cm_names()  # never raises; {} without a map
    for row in rows:
        if not isinstance(row, dict):
            out.append(row)
            continue
        try:
            link = row.get("keitaro")
            key = repr((link.get("requester_id") if isinstance(link, dict) else None,
                        row.get("requester_name") or row.get("requester_id")))
            if key not in seen:
                seen[key] = buyer_code(row)
            code = seen[key]
            name = names.get(code, "") if code else ""  # ACL-3164: from the BI map, read once per call
        except Exception as exc:  # noqa: BLE001 — the list must still load (R4)
            _warn_buyer("ACL-3148: the buyer of request %s could not be read", row.get("request_id"), exc)
            code = name = ""
        out.append({**row, "buyer_code": code, "buyer_name": name})
    return out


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
    who = (requester_id if requester_id not in (None, "")
           else record.get("requester_name") or record.get("requester_id"))  # ACL-3189 (R6)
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
            owner = str(link.get("requester_id")
                        or keitaro.code_for(record.get("requester_name") or record.get("requester_id")))
            if not owner:
                _LOG.warning("ACL-3111: unsaved Keitaro link of request %s has no manager", rid)
                raise keitaro.ValidationError(
                    f"Campaign {link.get('campaign_id')} was already created in Keitaro ({link.get('tracking_url')}) "
                    "but its manager is unknown. Save it in Keitaro by hand or restart ACL.")
            if owner != m["id"]:
                shown = str(link.get("manager") or keitaro.manager_name(owner) or owner or "another manager")
                raise keitaro.ValidationError(
                    f"A tracking link was already created in Keitaro for {shown}. Choose {shown} to save it.")
        else:
            # ACL-3177 (A4): one link core and one store for Generate and typed URLs, so a link already
            # made for these landings (by hand, or before a restart) is returned, not a second campaign.
            from src.web import keitaro_links

            created = keitaro_links.create_link({
                "source": "generated", "request_id": rid, "account": record.get("facebook_account"),
                "country": record.get("country"), "landing_urls": record["result_urls"], "brand": asset,
                "domain_id": domain, "requester_id": m["id"]})
            link = {**{k: created.get(k) for k in ("offer_id", "offer_ids", "campaign_id", "alias", "tracking_url")},
                    "name": created.get("name") or name, "requester_id": m["id"], "manager": m["name"]}
        return _save_link(rid, record, link)
    finally:
        _KEITARO_BUSY.discard(rid)


def attach_link(request_id: str, created: dict[str, Any]) -> dict[str, Any] | None:
    """ACL-3177: a display copy of a link made from this record's own landings (the link store decides)."""
    record = get_request(request_id)
    if record is None or record.get("keitaro"):
        return record
    if sorted(record.get("result_urls") or []) != sorted(created.get("urls") or []):
        return record  # typed URLs that are not this record's landings stay a manual link
    link = {**{k: created.get(k) for k in ("offer_id", "offer_ids", "campaign_id", "alias", "tracking_url")},
            "name": created.get("name"), "requester_id": created.get("requester_id"),
            "manager": created.get("manager")}
    return save_request({**record, "keitaro": link})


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
