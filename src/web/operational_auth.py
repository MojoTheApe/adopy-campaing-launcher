"""Fresh named-user authorization for Web operational accounts and profiles.

The desktop contract is unchanged. The Hub decides scope and binding; a local
projection can only be used when its complete execution identity agrees.
"""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from contextvars import ContextVar
import re
import hashlib
import json
from uuid import UUID

from src import adspower
from src.analysis_agent.account_names import account_key
from src.web import my_buyers, user_accounts, web_child


class Denied(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Grant:
    actor: str
    role: str
    account: str
    owner: str
    assignment: str
    canonical_id: str
    profile_id: str
    folder_id: str
    instance: str
    builder_only: bool = False


_CURRENT: ContextVar[Grant | None] = ContextVar("web_operational_grant", default=None)


@contextmanager
def job_grant(grant: Grant | None):
    from src.web import profile_ownership

    token = _CURRENT.set(grant)
    try:
        with profile_ownership.operation():
            yield
    finally:
        _CURRENT.reset(token)


def revalidate_job(label: str) -> None:
    revalidate(_CURRENT.get(), label=label)


def current_grant() -> Grant | None:
    return _CURRENT.get()


def verify_entry(entry, label: str) -> None:
    """Validate the actual resolved immutable provider entry, never another map read."""
    if not web_child.is_web_child():
        return
    grant = _CURRENT.get()
    revalidate(grant, label=label, projection=False)
    assert grant is not None
    if entry is None or (_canonical(getattr(entry, "ad_account_id", None)),
                         _profile_id(getattr(entry, "profile_id", None)), _text(getattr(entry, "folder_id", None)),
                         _instance(getattr(entry, "multilogin_instance", None))) != (
                             grant.canonical_id, grant.profile_id, grant.folder_id, grant.instance):
        raise Denied(403, "The actual provider account binding differs from the authorized assignment.")
    from src.web.profile_ownership import authorize
    authorize(grant)


def verify_actual_profile(profile_id: str, folder_id: str, instance: str) -> None:
    """Check the immutable profile tuple at the provider's actual start boundary."""
    if not web_child.is_web_child():
        return
    grant = _CURRENT.get()
    revalidate(grant, projection=False)
    assert grant is not None
    if (_profile_id(profile_id), _text(folder_id), _instance(instance)) != (
            grant.profile_id, grant.folder_id, grant.instance):
        raise Denied(403, "The actual profile binding differs from the authorized assignment.")
    from src.web.profile_ownership import authorize
    authorize(grant)


def verify_profile_entry(entry, label: str) -> None:
    """A raw profile probe has no Meta account field; its full provider tuple still must match."""
    if not web_child.is_web_child():
        return
    if getattr(entry, "ad_account_id", None):
        verify_entry(entry, label)
    else:
        revalidate_profile_job(getattr(entry, "profile_id", ""), getattr(entry, "folder_id", ""),
                               getattr(entry, "multilogin_instance", ""))


def verify_draft(draft) -> None:
    if not web_child.is_web_child():
        return
    grant = _CURRENT.get()
    label = _text(getattr(draft, "account_label", None))
    revalidate(grant, label=label, projection=False)
    assert grant is not None
    if (not label or _canonical(getattr(draft, "ad_account_id", None)) != grant.canonical_id
            or _text(getattr(draft, "status", None)).upper() != "DRAFT"):
        raise Denied(403, "The actual campaign draft differs from the authorized assigned account.")


def verify_provider_account(expected_act: str) -> None:
    if not web_child.is_web_child():
        return
    grant = _CURRENT.get()
    revalidate(grant, projection=False)
    assert grant is not None
    if _canonical(expected_act) != grant.canonical_id:
        raise Denied(403, "The actual provider account differs from the authorized assignment.")
    from src.web.profile_ownership import authorize, require_dispatch_lease
    require_dispatch_lease(grant.profile_id)
    authorize(grant)


def revalidate_profile_job(profile_id: str, folder_id: str, instance: str) -> None:
    if not web_child.is_web_child():
        return
    expected = _CURRENT.get()
    current = profile(profile_id, folder_id, instance)
    if expected is None or current != expected:
        raise Denied(403, "The profile assignment or your role changed before execution.")
    from src.web.profile_ownership import authorize
    authorize(current)


def _text(value) -> str:
    return str(value or "").strip()


def _canonical(value) -> str:
    raw = _text(value).lower().removeprefix("act_")
    if not re.fullmatch(r"[0-9]{1,30}", raw) or not int(raw):
        return ""
    return raw.lstrip("0")


def _instance(value) -> str:
    instance = _text(value).upper() or "A"
    return instance if instance in {"A", "B", adspower.INSTANCE} else ""


def _valid_binding(value) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", _text(value)))


def _profile_id(value) -> str:
    if adspower.is_adspower(value):
        return adspower.canonical_id(value)
    raw = _text(value).lower()
    if not re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", raw):
        return ""
    parsed = UUID(raw)
    return str(parsed) if parsed.int else ""


def _named_key() -> tuple[str, str]:
    email = web_child.web_user()
    key = user_accounts.load_key()
    if not email or not key or user_accounts._email_of(key) != email:
        raise Denied(403, "Sign in to your authorized Web workspace.")
    return email, key


def scope() -> dict:
    email, key = _named_key()
    status, data = my_buyers._call(my_buyers._transport(), "GET", "/v1/operational-scope", key)
    if status in (401, 403):
        raise Denied(403, "Current Hub authorization refused this operation.")
    if status != 200 or not isinstance(data, dict):
        raise Denied(503, "Current Hub authorization is unavailable.")
    actor = data.get("actor")
    if (not isinstance(actor, dict) or actor.get("email") != email
            or actor.get("role") not in {"admin", "team_lead", "buyer"}
            or not isinstance(data.get("accounts"), list)):
        raise Denied(403, "Current Hub authorization is invalid.")
    return data


def change_assignment(body: dict) -> tuple[int, dict]:
    actor, key = _named_key()
    if "idempotency_key" not in body:
        # Existing Web callers already carry the fresh assignment_ref. A retry of the same
        # internal operation gets the same receipt, even after the assignment has changed.
        identity = json.dumps([actor, body], sort_keys=True, separators=(",", ":"))
        body = {**body, "idempotency_key": hashlib.sha256(identity.encode()).hexdigest()}
    status, data = my_buyers._call(my_buyers._transport(), "POST", "/v1/operational-assignment", key, body)
    if status not in (200, 400, 403, 409) or not isinstance(data, dict):
        raise Denied(403 if status == 401 else 503, "Current Hub assignment operation was refused or unavailable.")
    return status, data


def project_account(assignment_ref: str) -> dict:
    """Stage one current scoped Hub binding into this workspace without overwriting conflicts."""
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map, resolve_account_entry

    with user_accounts._lock:
        data = scope()
        candidates = [row for row in _rows(data) if row.get("assignment_ref") == assignment_ref]
        if len(candidates) != 1:
            raise Denied(403, "The account assignment is outside your current operational scope.")
        row = candidates[0]
        grant = _grant(data, row)
        local = load_ad_account_map(get_ad_account_map_path())
        existing = resolve_account_entry(local, grant.account)
        if existing is not None:
            _assert_projection(grant, grant.account)
            return {"ok": True, "changed": False}
        # Never create a second local row for an existing canonical account or profile.
        if any(_canonical(entry.ad_account_id) == grant.canonical_id or _profile_id(entry.profile_id) == grant.profile_id
               for entry in local.values()):
            raise Denied(409, "An existing local account binding requires review.")
        revalidate(grant, projection=False)
        result = user_accounts.merge_into_map([row], [], sync_hidden=[])
        _assert_projection(grant, grant.account)
        return {"ok": True, "changed": bool(result.get("changed"))}


def _grant(data: dict, row: dict) -> Grant:
    if (row.get("ready") is not True or not _canonical(row.get("canonical_id"))
            or _canonical(row.get("ad_account_id")) != row.get("canonical_id")
            or not _profile_id(row.get("profile_id")) or not _valid_binding(row.get("folder_id"))
            or not _instance(row.get("multilogin_instance")) or not _text(row.get("user_email"))
            or not adspower.binding_matches(row.get("profile_id"), row.get("multilogin_instance"))
            or not re.fullmatch(r"[0-9a-f]{64}", _text(row.get("assignment_ref")))):
        raise Denied(403, "The Hub account assignment needs review before operation.")
    actor = data["actor"]
    return Grant(actor["email"], actor["role"], _text(row.get("account_name")), row["user_email"],
                 row["assignment_ref"], row["canonical_id"], _profile_id(row["profile_id"]),
                 _text(row.get("folder_id")), _instance(row.get("multilogin_instance")))


def _rows(data: dict) -> list[dict]:
    return [row for row in data["accounts"] if isinstance(row, dict)]


def _assert_projection(grant: Grant, account: str) -> None:
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map, resolve_account_entry

    entry = resolve_account_entry(load_ad_account_map(get_ad_account_map_path()), account)
    if entry is None or (_canonical(entry.ad_account_id), _profile_id(entry.profile_id), _text(entry.folder_id),
                         _instance(entry.multilogin_instance)) != (
                             grant.canonical_id, grant.profile_id, grant.folder_id, grant.instance):
        raise Denied(409, "The account binding is not current in this workspace. Synchronize accounts first.")


def account(account: str, *, projection: bool = True) -> Grant | None:
    if not web_child.is_web_child():
        return None
    data = scope()
    label = _text(account)
    matches = [row for row in _rows(data) if label and account_key(row.get("account_name")) == account_key(label)]
    if len(matches) != 1:
        raise Denied(403, "This account is outside your current operational scope.")
    grant = _grant(data, matches[0])
    if projection:
        _assert_projection(grant, label)
    return grant


def profile(profile_id: str, folder_id: str, instance: str) -> Grant | None:
    if not web_child.is_web_child():
        return None
    data = scope()
    matches = [row for row in _rows(data) if _profile_id(profile_id) and _profile_id(row.get("profile_id")) == _profile_id(profile_id)]
    if len(matches) != 1:
        raise Denied(403, "This profile is outside your current operational scope.")
    grant = _grant(data, matches[0])
    if (grant.folder_id, grant.instance) != (_text(folder_id), _instance(instance)):
        raise Denied(403, "The profile binding differs from the Hub assignment.")
    return grant


def profile_view(profile_id: str) -> Grant | None:
    if not web_child.is_web_child():
        return None
    data = scope()
    matches = [row for row in _rows(data) if _profile_id(profile_id) and _profile_id(row.get("profile_id")) == _profile_id(profile_id)]
    if len(matches) != 1:
        raise Denied(403, "This profile is outside your current operational scope.")
    return _grant(data, matches[0])


def check_read(label: str) -> None:
    from fastapi import HTTPException

    try:
        account(label, projection=False)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def allowed_labels() -> set[str] | None:
    from fastapi import HTTPException

    if not web_child.is_web_child():
        return None
    try:
        return {account_key(row.get("account_name")) for row in _rows(scope()) if row.get("ready") is True}
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def picker_grants() -> dict[str, Grant] | None:
    """Current permitted operational picker. On Hub failure, expose no operational metadata."""
    if not web_child.is_web_child():
        return None
    try:
        data = scope()
    except Denied:
        return {}
    result = {}
    for row in _rows(data):
        try:
            grant = _grant(data, row)
        except Denied:
            continue
        result[account_key(grant.account)] = grant
    return result


def projection_matches(grant: Grant, entry) -> bool:
    return bool(entry is not None and (_canonical(getattr(entry, "ad_account_id", None)),
                         _profile_id(getattr(entry, "profile_id", None)), _text(getattr(entry, "folder_id", None)),
                         _instance(getattr(entry, "multilogin_instance", None))) == (
                             grant.canonical_id, grant.profile_id, grant.folder_id, grant.instance))


def scoped_projection(entries: dict, allowed: dict[str, Grant] | None) -> dict:
    if allowed is None:
        return entries
    return {name: entry for name, entry in entries.items()
            if account_key(name) in allowed and projection_matches(allowed[account_key(name)], entry)}


def builder_key_account(key: str) -> str:
    if not isinstance(key, str) or "|" not in key:
        return ""
    form_key = key.rsplit("#", 1)[0]
    return form_key.rsplit("|", 1)[-1].strip()


def scoped_builder_document(name: str, document: dict, allowed: dict[str, Grant]) -> dict:
    if not isinstance(document, dict) or not isinstance(document.get("data"), dict):
        return {}
    data = document["data"]
    if name == "ui":
        visible = {key: value for key, value in data.items() if key in {"open", "expanded"} and isinstance(value, bool)}
    elif name == "keep":
        visible = {"v": data["v"]} if isinstance(data.get("v"), (int, str)) else {}
        for name in ("forms", "removed", "lifecycle"):
            rows = data.get(name)
            if isinstance(rows, dict):
                visible[name] = {key: value for key, value in rows.items()
                                 if account_key(builder_key_account(key)) in allowed}
    else:
        # Old job snapshots are not originating typed grants. Keep files, but never return them in Web mode.
        return {}
    return {"saved_at": document.get("saved_at"), "data": visible}


def revalidate(grant: Grant | None, *, label: str | None = None, projection: bool = True) -> None:
    if not web_child.is_web_child():
        return
    if grant is None:
        raise Denied(403, "This delayed Web operation has no current assignment grant.")
    if grant.builder_only:
        from src.web import builder_access
        current = builder_access.account(label or grant.account, projection=projection)
    else:
        current = account(label or grant.account, projection=projection)
    if current != grant:
        raise Denied(403, "The account assignment or your role changed before execution.")


def run(grant: Grant | None, operation, *args, label: str | None = None, projection: bool = True, **kwargs):
    """Check immediately in the execution thread before the external operation."""
    with job_grant(grant):
        revalidate(grant, label=label, projection=projection)
        return operation(*args, **kwargs)


async def require_account(label: str, *, projection: bool = True) -> Grant | None:
    if not web_child.is_web_child():
        return None
    import asyncio
    from fastapi import HTTPException

    try:
        return await asyncio.to_thread(account, label, projection=projection)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


async def require_profile(profile_id: str, folder_id: str, instance: str) -> Grant | None:
    if not web_child.is_web_child():
        return None
    import asyncio
    from fastapi import HTTPException

    try:
        return await asyncio.to_thread(profile, profile_id, folder_id, instance)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


async def execute(grant: Grant | None, operation, *args, label: str | None = None, projection: bool = True, **kwargs):
    import asyncio
    from fastapi import HTTPException

    try:
        return await asyncio.to_thread(run, grant, operation, *args, label=label, projection=projection, **kwargs)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc
