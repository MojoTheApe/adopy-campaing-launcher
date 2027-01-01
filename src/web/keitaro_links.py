"""ACL-3177: Keitaro tracking links that never depend on LP duplication (n8n DEV).

One core for every source of landing URLs — a ready LP-duplication record (``generated``) or URLs
typed by hand (``manual``) — with one local store, ``keitaro_links.json``, and one dedup key:
account + country + sorted URLs + Keitaro manager + tracking domain.

- A repeat press with the same key returns the saved link; no Keitaro call.
- A ``pending`` row is written under the machine lock before every Keitaro call, so a second press,
  a second ACL process or a restart never creates a second campaign. A pending row older than
  ``PENDING_STALE_S`` says the link may already exist in Keitaro instead of creating it again.
- ``force`` ("Create a new link") makes another link on purpose; the old row stays.
- A name another link already used gets `` #2``, `` #3`` … (Keitaro names must be unique; the offers of
  one link already take `` v2`` …).

The module lives under ``src/web`` (not ``src/keitaro``) because it reads the account key and the
Generate records of ``src.web.limited_qa``.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from config.paths import _atomic_write, get_local_config_dir, machine_file_lock, person_dir
from src.keitaro import client as keitaro

_LOG = logging.getLogger(__name__)
_STORE_NAME = "keitaro_links.json"
_LOCK_NAME = "keitaro_links.lock"
#: ACL-3147: last used asset per account, in the signed-in person's own folder (never the shared link list)
_LAST_ASSET_NAME = "keitaro_last_asset.json"
_LOCK = threading.RLock()
MAX_URLS = 10
MAX_ROWS = 500
PENDING_STALE_S = 120.0
_SAVE_ATTEMPTS = 3
SOURCES = ("manual", "generated")
#: dedup keys this process is creating right now
_BUSY: set[str] = set()
#: row id -> the link Keitaro made but the store did not take; the next press saves it
_UNSAVED: dict[str, dict[str, Any]] = {}
_LINK_FIELDS = ("offer_id", "offer_ids", "campaign_id", "alias", "tracking_url")


class LinkBusy(keitaro.ValidationError):
    """The same link is being created right now (this or another ACL process)."""


class LinkMaybeExists(keitaro.ValidationError):
    """An old pending row: Keitaro may already have the campaign. "Create a new link" goes on."""


class LinkNameTaken(keitaro.ValidationError):
    """ACL-3225 (D6): Keitaro refused the campaign or offer name as already used; the saved link is kept."""


# "name" followed by a used-name word; a missing, invalid or not-found name is another error.
_NAME_TAKEN_RE = re.compile(r"\bname\b.*\b(already|taken|duplicated?|exists?|unique)\b"
                            r"|\b(duplicated?|already used)\b.*\bname\b", re.S)
_NOT_TAKEN_RE = re.compile(r"\b(not exists?|does not exist|doesn't exist|invalid|not found|no such)\b")


def _name_taken(exc: BaseException) -> bool:
    text = str(exc).casefold()
    return bool(_NAME_TAKEN_RE.search(text)) and not _NOT_TAKEN_RE.search(text)


def _refusal(exc: BaseException, name: str, force: bool) -> BaseException:
    """ACL-3225 (D6): the error the buyer sees for a Keitaro refusal; other error types are passed on as they are."""
    if not isinstance(exc, keitaro.KeitaroError) or isinstance(exc, keitaro.NotConfigured):
        return exc
    if _name_taken(exc):
        # the original refusal goes to the log: the buyer gets the plain text (review F2)
        _LOG.warning("ACL-3225: Keitaro refused the name %s: %s", name, str(exc)[:300])
        kept = " Your existing link is kept." if force else ""
        button = "Create a new link" if force else "Create tracking link"
        text = (f"Keitaro already has a campaign or offer named «{name}».{kept} Change the asset, or rename or remove "
                f"the old campaign in Keitaro, then press '{button}' again.")
        if "could not remove" in str(exc).casefold():
            text += f" Keitaro also said: {exc}"  # rolled-back offers left in Keitaro are named (review F1)
        return LinkNameTaken(text)
    if force:
        return keitaro.KeitaroError(f"{exc} Your existing link is kept.")
    return exc


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _store_path() -> Path:
    return Path(get_local_config_dir()) / _STORE_NAME


def _lock_path() -> Path:
    return Path(get_local_config_dir()) / _LOCK_NAME


# ------------------------------------------------------------ validation --

def _landing_url(value: Any) -> str:
    raw = str(value or "").strip()
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        raise keitaro.ValidationError(f"Landing URL is not an absolute http(s) link: {raw[:200]}") from None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise keitaro.ValidationError(f"Landing URL is not an absolute http(s) link: {raw[:200]}")
    if port not in (None, 80, 443):
        raise keitaro.ValidationError("Landing URLs cannot use a custom port.")
    host = parsed.hostname.lower().rstrip(".")
    return parsed._replace(scheme=parsed.scheme.lower(), netloc=host, fragment="").geturl()


def _landing_urls(value: Any) -> list[str]:
    lines = value.splitlines() if isinstance(value, str) and "\n" in value else value
    if isinstance(lines, str):
        lines = [lines]
    if not isinstance(lines, list):
        raise keitaro.ValidationError(f"Enter between 1 and {MAX_URLS} landing URLs, one per line.")
    urls: list[str] = []
    for line in lines:
        if str(line or "").strip():
            url = _landing_url(line)
            if url not in urls:
                urls.append(url)
    if not 1 <= len(urls) <= MAX_URLS:
        raise keitaro.ValidationError(f"Enter between 1 and {MAX_URLS} landing URLs, one per line.")
    return urls


def _account_key(account: str) -> str:
    from src.web import limited_qa

    return limited_qa.history_account_key(account) or account.casefold()


# --------------------------------------------------------- last used asset --

def _last_asset_path() -> Path:
    return Path(person_dir(get_local_config_dir())) / _LAST_ASSET_NAME


def _read_last_assets() -> dict[str, Any]:
    try:
        data = json.loads(_last_asset_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, UnicodeDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def last_asset(account: str) -> str:
    """ACL-3147: the asset of the signed-in person's last link for this account; ``""`` if unknown. Never raises."""
    try:
        value = _read_last_assets().get(_account_key(account))
        return value if isinstance(value, str) else ""
    except Exception:  # noqa: BLE001 — only a hint; the Asset field stays empty
        _LOG.warning("ACL-3147: the last used asset could not be read", exc_info=True)
        return ""


def _remember_asset(account: str, asset: Any) -> None:
    try:
        with _LOCK:
            data = _read_last_assets()
            data[_account_key(account)] = str(asset or "")
            _atomic_write(_last_asset_path(), json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))
    except Exception:  # noqa: BLE001 — the link exists; a lost hint must not fail it
        _LOG.warning("ACL-3147: the last used asset was not saved", exc_info=True)


def normalize_link_request(data: Any) -> dict[str, Any]:
    """The browser's (or a Generate record's) request -> checked fields; nothing is called yet."""
    if not isinstance(data, dict):
        raise keitaro.ValidationError("A JSON request is required.")
    source = str(data.get("source") or "manual").strip().lower()
    if source not in SOURCES:
        raise keitaro.ValidationError("Unknown landing URL source.")
    urls = _landing_urls(data.get("landing_urls"))
    account = " ".join(str(data.get("account") or "").split())
    if not account:
        raise keitaro.ValidationError("The Facebook account is required for the Keitaro link.")
    code, region, language = keitaro.geo_for(data.get("country"))
    asset = " ".join(str(data.get("brand") or "").split())
    if not asset:
        raise keitaro.ValidationError("Enter the asset.")
    try:
        domain_id = int(str(data.get("domain_id")).strip())
    except (TypeError, ValueError):
        raise keitaro.ValidationError("Choose a tracking domain.") from None
    who = data.get("requester_id")
    if who in (None, "") or not str(who).strip():
        raise keitaro.ValidationError("Choose a Campaign Manager.")
    m = keitaro.manager(who)  # "no Keitaro setup" before anything is written
    keitaro.offer_name(m["id"], region, account, language, asset, code)  # alias and name rules, early
    request_id = str(data.get("request_id") or "").strip().lower()[:64] or None
    return {"source": source, "request_id": request_id if source == "generated" else None,
            "account": account, "country": code, "region": region, "language": language, "urls": urls,
            "asset": asset, "domain_id": domain_id, "requester_id": m["id"], "manager": m["name"],
            "force": data.get("force") is True}


def link_key(req: dict[str, Any]) -> str:
    identity = [_account_key(req["account"]), req["country"], sorted(req["urls"]),
                str(req["requester_id"]), int(req["domain_id"])]
    if req.get("web_binding") is not None:
        identity.extend([req["web_binding"], req["source"], req.get("request_id")])
    return json.dumps(identity, ensure_ascii=False)


# ------------------------------------------------------------------ store --

def _read_rows() -> list[dict[str, Any]]:
    try:
        raw = _store_path().read_bytes()
    except FileNotFoundError:
        return []
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        payload = None
    rows = payload.get("links") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        # never overwrite what we cannot read: a broken store stops new links until it is fixed
        raise keitaro.KeitaroError(f"The Keitaro link list ({_STORE_NAME}) is not readable; no link was created.")
    return [r for r in rows if isinstance(r, dict)]


def _write_rows(rows: list[dict[str, Any]]) -> None:
    body = json.dumps({"links": rows[-MAX_ROWS:]}, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write(_store_path(), body)


def list_links() -> list[dict[str, Any]]:
    with _LOCK, machine_file_lock(_lock_path()):
        return _read_rows()


def link_for_request(request_id: str) -> dict[str, Any] | None:
    """The newest finished link made for this Generate record, if the store has one."""
    rid = str(request_id or "").lower()
    rows = [r for r in list_links() if r.get("status") == "done" and r.get("request_id") == rid]
    return rows[-1] if rows else None


def _new_row(req: dict[str, Any], name: str, status: str) -> dict[str, Any]:
    now = _now()
    row = {"id": uuid.uuid4().hex, "key": link_key(req), "status": status, "source": req["source"],
            "request_id": req.get("request_id"), "account": req["account"], "country": req["country"],
            "urls": list(req["urls"]), "asset": req["asset"], "domain_id": req["domain_id"],
            "requester_id": req["requester_id"], "manager": req["manager"], "name": name,
            "created_at": now, "updated_at": now}
    if req.get("web_binding") is not None:
        row["web_binding"] = req["web_binding"]
    return row


def _age_s(row: dict[str, Any]) -> float:
    try:
        stamp = datetime.fromisoformat(str(row.get("updated_at") or row.get("created_at")))
    except ValueError:
        return float("inf")
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - stamp).total_seconds()


def _generate_names() -> set[str]:
    """Names of links made by Generate before this store existed (ACL-3045 records)."""
    from src.web import limited_qa

    try:
        records = limited_qa.list_requests()
    except Exception as exc:  # noqa: BLE001 — a name clash is then refused by Keitaro, not silent
        _LOG.warning("ACL-3177: Generate records not read for Keitaro names (%s)", type(exc).__name__)
        return set()
    return {str(r["keitaro"].get("name")) for r in records if isinstance(r.get("keitaro"), dict)}


def _free_name(base: str, rows: list[dict[str, Any]], taken: set[str]) -> str:
    used = taken | {str(r.get("name")) for r in rows}
    if base not in used:
        return base
    n = 2
    while f"{base} #{n}" in used:
        n += 1
    return f"{base} #{n}"


def public(row: dict[str, Any], *, existing: bool = False, note: str = "") -> dict[str, Any]:
    out = {k: row.get(k) for k in ("tracking_url", "name", "campaign_id", "alias", "offer_id", "offer_ids",
                                    "manager", "requester_id",
                                    "asset", "urls", "source", "request_id", "account", "country", "domain_id",
                                    "created_at")}
    out["existing"] = existing
    out["note"] = note
    return out


# ------------------------------------------------------------------- core --

@contextmanager
def _reserve_link():
    try:
        with machine_file_lock(_lock_path()):
            yield
    except OSError:
        raise keitaro.KeitaroError(
            "ACM could not lock or save the local link history. No request to create a link was sent."
        ) from None


def _unconfirmed(row: dict[str, Any]) -> LinkMaybeExists:
    return LinkMaybeExists(
        f"Keitaro did not confirm campaign {row['name']}. Check its name in Keitaro before creating another link."
    )


def _mark_uncertain(row_id: str) -> None:
    try:
        with _LOCK, machine_file_lock(_lock_path()):
            rows = _read_rows()
            for item in rows:
                if item.get("id") == row_id and item.get("status") == "pending":
                    item.update(status="uncertain", updated_at=_now())
                    _write_rows(rows)
                    break
    except (OSError, keitaro.KeitaroError):
        # The original pending record still blocks a normal retry.
        _LOG.warning("Could not update the pending Keitaro link after an unconfirmed response")


def create_link(data: Any, *, web_binding: list[str] | None = None) -> dict[str, Any]:
    """Create (or return the saved) Keitaro tracking link for these landings."""
    from src.web import limited_qa_scope

    req = normalize_link_request(data)
    binding = limited_qa_scope.validate_link(data, web_binding)
    if binding is not None:
        req["web_binding"] = binding
    key = link_key(req)

    def verify_current() -> None:
        if binding is not None:
            limited_qa_scope.validate_domain(data, binding)
    base = keitaro.offer_name(req["requester_id"], req["region"], req["account"], req["language"],
                              req["asset"], req["country"])
    taken = _generate_names()  # read before our lock: the two locks are never held together
    with _LOCK:
        if key in _BUSY:
            raise LinkBusy("The tracking link is already being created.")
        with _reserve_link():
            rows = _read_rows()
            if binding is not None:
                limited_qa_scope.validate_link(data, binding)
            same = [r for r in rows if r.get("key") == key
                    and (binding is None or r.get("web_binding") == binding)]
            pending = [r for r in same if r.get("status") == "pending"]
            for row in pending:
                if row.get("id") in _UNSAVED:
                    _BUSY.add(key)
                    break
            else:
                row = None
            if row is None and not req["force"]:
                if same and same[-1].get("status") == "uncertain":
                    raise _unconfirmed(same[-1])
                done = [r for r in same if r.get("status") == "done"]
                if done:
                    last = done[-1]
                    note = ("" if last.get("asset") == req["asset"] else
                            f"A link for these landings already exists ({last.get('name')}). "
                            "Press 'Create a new link' to make another.")
                    if not note:
                        _remember_asset(req["account"], req["asset"])
                    return public(last, existing=True, note=note)
                if pending:
                    last = pending[-1]
                    if _age_s(last) < PENDING_STALE_S:
                        raise LinkBusy("The tracking link is already being created.")
                    raise LinkMaybeExists(
                        f"This link may already exist in Keitaro (campaign name {last.get('name')}). Check Keitaro, "
                        "then press 'Create a new link' if it is not there.")
            if row is None:
                row = _new_row(req, _free_name(base, rows, taken), "pending")
                _write_rows(rows + [row])
                _BUSY.add(key)
    try:
        link = _UNSAVED.get(row["id"])
        if link is None:
            try:
                verify_current()
                options = {"verify_current": verify_current} if binding is not None else {}
                link = keitaro.create_tracking_link(req["requester_id"], req["region"], row["name"], req["urls"],
                                                    req["account"], req["domain_id"], **options)
            except keitaro.CampaignUnconfirmed as exc:
                _mark_uncertain(row["id"])
                raise _unconfirmed(row) from exc
            except BaseException as exc:
                _drop_pending(row["id"])
                shown = _refusal(exc, row["name"], req["force"])
                if shown is exc:
                    raise
                raise shown from exc
        finished = _finish(row, link)
        _remember_asset(req["account"], finished.get("asset"))
        verify_current()
        return public(finished)
    finally:
        with _LOCK:
            _BUSY.discard(key)


def _drop_pending(row_id: str) -> None:
    try:
        with _LOCK, machine_file_lock(_lock_path()):
            rows = _read_rows()
            _write_rows([r for r in rows if not (r.get("id") == row_id and r.get("status") == "pending")])
    except Exception as exc:  # noqa: BLE001 — Keitaro rolled back; a stale pending row only warns later
        _LOG.warning("ACL-3177: pending Keitaro link row %s was not removed (%s)", row_id, type(exc).__name__)


def _finish(row: dict[str, Any], link: dict[str, Any]) -> dict[str, Any]:
    done = {**row, **{k: link.get(k) for k in _LINK_FIELDS}, "status": "done", "updated_at": _now()}
    for attempt in range(_SAVE_ATTEMPTS):
        try:
            with _LOCK, machine_file_lock(_lock_path()):
                rows = _read_rows()
                kept = [r for r in rows if r.get("id") != row["id"]]
                _write_rows(kept + [done])
        except Exception as exc:  # noqa: BLE001 — the disk or the lock; the campaign is already in Keitaro
            if attempt + 1 < _SAVE_ATTEMPTS:
                _pause(0.5)
                continue
            _UNSAVED[row["id"]] = dict(link)
            _LOG.warning("ACL-3177: Keitaro campaign %s was created but not saved (%s)",
                         link.get("campaign_id"), type(exc).__name__)
            raise keitaro.KeitaroError(
                f"Campaign {link.get('campaign_id')} was created ({link.get('tracking_url')}) "
                "but could not be saved here. Press the button again to save it.") from exc
        _UNSAVED.pop(row["id"], None)
        return done
    raise AssertionError("unreachable")
