"""Fresh named-user authorization for Web operational accounts and profiles.

The desktop contract is unchanged. The Hub decides scope and binding; a local
projection can only be used when its complete execution identity agrees.
"""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from contextvars import ContextVar
import re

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


_CURRENT: ContextVar[Grant | None] = ContextVar("web_operational_grant", default=None)


@contextmanager
def job_grant(grant: Grant | None):
    token = _CURRENT.set(grant)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def revalidate_job(label: str) -> None:
    revalidate(_CURRENT.get(), label=label)


def revalidate_profile_job(profile_id: str, folder_id: str, instance: str) -> None:
    if not web_child.is_web_child():
        return
    expected = _CURRENT.get()
    current = profile(profile_id, folder_id, instance)
    if expected is None or current != expected:
        raise Denied(403, "The profile assignment or your role changed before execution.")


def _text(value) -> str:
    return str(value or "").strip()


def _canonical(value) -> str:
    raw = _text(value).lower().removeprefix("act_")
    if not re.fullmatch(r"[0-9]{1,30}", raw) or not int(raw):
        return ""
    return raw.lstrip("0")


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
    _, key = _named_key()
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
        if any(_canonical(entry.ad_account_id) == grant.canonical_id or _text(entry.profile_id) == grant.profile_id
               for entry in local.values()):
            raise Denied(409, "An existing local account binding requires review.")
        revalidate(grant, projection=False)
        result = user_accounts.merge_into_map([row], [], sync_hidden=[])
        _assert_projection(grant, grant.account)
        return {"ok": True, "changed": bool(result.get("changed"))}


def _grant(data: dict, row: dict) -> Grant:
    if (row.get("ready") is not True or not _canonical(row.get("canonical_id"))
            or _canonical(row.get("ad_account_id")) != row.get("canonical_id")
            or not _text(row.get("profile_id")) or not _text(row.get("user_email"))
            or not re.fullmatch(r"[0-9a-f]{64}", _text(row.get("assignment_ref")))):
        raise Denied(403, "The Hub account assignment needs review before operation.")
    actor = data["actor"]
    return Grant(actor["email"], actor["role"], _text(row.get("account_name")), row["user_email"],
                 row["assignment_ref"], row["canonical_id"], _text(row["profile_id"]),
                 _text(row.get("folder_id")), _text(row.get("multilogin_instance")) or "A")


def _rows(data: dict) -> list[dict]:
    return [row for row in data["accounts"] if isinstance(row, dict)]


def _assert_projection(grant: Grant, account: str) -> None:
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map, resolve_account_entry

    entry = resolve_account_entry(load_ad_account_map(get_ad_account_map_path()), account)
    if entry is None or (_canonical(entry.ad_account_id), _text(entry.profile_id), _text(entry.folder_id),
                         _text(entry.multilogin_instance) or "A") != (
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
    matches = [row for row in _rows(data) if _text(profile_id) and _text(row.get("profile_id")) == _text(profile_id)]
    if len(matches) != 1:
        raise Denied(403, "This profile is outside your current operational scope.")
    grant = _grant(data, matches[0])
    if (grant.folder_id, grant.instance) != (_text(folder_id), _text(instance) or "A"):
        raise Denied(403, "The profile binding differs from the Hub assignment.")
    return grant


def profile_view(profile_id: str) -> Grant | None:
    if not web_child.is_web_child():
        return None
    data = scope()
    matches = [row for row in _rows(data) if _text(profile_id) and _text(row.get("profile_id")) == _text(profile_id)]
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


def revalidate(grant: Grant | None, *, label: str | None = None, projection: bool = True) -> None:
    if not web_child.is_web_child():
        return
    if grant is None:
        raise Denied(403, "This delayed Web operation has no current assignment grant.")
    current = account(label or grant.account, projection=projection)
    if current != grant:
        raise Denied(403, "The account assignment or your role changed before execution.")


def run(grant: Grant | None, operation, *args, label: str | None = None, projection: bool = True, **kwargs):
    """Check immediately in the execution thread before the external operation."""
    with job_grant(grant):
        revalidate(grant, label=label, projection=projection)
        return operation(*args, **kwargs)


async def require_account(label: str, *, projection: bool = True) -> Grant | None:
    import asyncio
    from fastapi import HTTPException

    try:
        return await asyncio.to_thread(account, label, projection=projection)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


async def require_profile(profile_id: str, folder_id: str, instance: str) -> Grant | None:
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
