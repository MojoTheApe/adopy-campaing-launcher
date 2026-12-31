"""ACL-3173: routes of «Открыть у себя» / «Вернуть на сервер» (web mode only; 404 on the desktop).

Who asks comes from the web child itself: the email is the child's own (`ACL_WEB_USER`, which the guard
has already matched to the gateway's `x-acl-web-user`), the role is the gateway's `x-acl-web-role`.
Nothing about the caller is read from the body. Mutations are POST, so the gateway's CSRF check applies.
Both admin routes check the role here; `return-any` is also in `web_child.ADMIN_ONLY` (that table lists
changes only, so the admin list `GET /all` is checked here alone).
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from src.web import buyer_holds, operational_auth, web_child

router = APIRouter()

UNKNOWN_ACCOUNT = "This account is not in your account list."
MAX_ACCOUNTS = 200


def _not_web() -> JSONResponse | None:
    if not web_child.is_web_child():
        return JSONResponse({"error": "Not found"}, status_code=404)
    return None


def _role(request: Request) -> str:
    return str(request.headers.get("x-acl-web-role") or "").strip().lower()


async def _body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _team_key(row: Any) -> str:
    """ACL-3635: the profile of a member's account, which is not in the lead's map, by its Hub assignment."""
    from src.fb_ads_rpa.profile_lease import ProfileLeaseError, physical_profile_key

    try:
        return physical_profile_key(str(row.get("profile_id") or "").strip()) if row else ""
    except ProfileLeaseError:
        return ""


def account_state(account: str, team_row: Any = None) -> dict[str, Any]:
    """One account: held (by whom, until when, what was left) or on the server."""
    from src.web import profile_ownership, publish_jobs

    if profile_ownership.enabled():
        # Legacy holds do not prove a managed launch or safe expiry.
        return {"account": account, "known": False, "coordinated": True}
    key = publish_jobs.account_profile_key(account) or _team_key(team_row)
    if not key:
        return {"account": account, "known": False, "held": False}
    hold = buyer_holds.get(key)
    if hold is None:
        return {"account": account, "known": True, "held": False}
    out = {**hold.public(), "account": account, "known": True, "mine": hold.by_email == web_child.web_user()}
    out["skips"] = buyer_holds.skips(hold)
    return out


def _taken(account: str) -> Any:
    """This person's own hold of an account that is not in their map (ACL-3635: a member's account)."""
    return next((h for h in buyer_holds.by_email(web_child.web_user())
                 if operational_auth.account_key(h.account) == operational_auth.account_key(account)), None)


def _transfers() -> dict[str, dict[str, Any]]:
    """With central coordination: the current note and buttons of each account. Nothing to press when it is unread."""
    from src.web import feed_handoff, profile_ownership

    if not profile_ownership.enabled():
        return {}
    try:
        return feed_handoff.slots()
    except operational_auth.Denied:
        return {}


@router.get("/api/buyer-holds")
async def holds_state(request: Request) -> JSONResponse:
    refused = _not_web()
    if refused:
        return refused
    raw = request.query_params.get("accounts") or request.query_params.get("account") or ""
    names = [a.strip() for a in raw.split(",") if a.strip()][:MAX_ACCOUNTS]
    allowed = await asyncio.to_thread(operational_auth.allowed_labels) or set()
    transfers = await asyncio.to_thread(_transfers)

    def member(account: str) -> Any:
        row = allowed.get(operational_auth.account_key(account)) if _role(request) == "team_lead" else None
        return row if isinstance(row, dict) and row.get("user_email") != web_child.web_user() else None
    # An account outside the scope answers exactly like an unknown one.
    states = await asyncio.to_thread(lambda: {
        a: (account_state(a, row) if (row := member(a)) else account_state(a)) | transfers.get(operational_auth.account_key(a), {})
        if operational_auth.account_key(a) in allowed
        else {"account": a, "known": False, "held": False} for a in names})
    return JSONResponse({"accounts": states})


@router.post("/api/buyer-holds/take")
async def take(request: Request) -> JSONResponse:
    refused = _not_web()
    if refused:
        return refused
    from src.web import publish_jobs

    body = await _body(request)
    account = str(body.get("account") or "").strip()
    grant = await operational_auth.require_account(account)
    status, out = await operational_auth.execute(
        grant, publish_jobs.take_over, account, email=web_child.web_user(), role=_role(request),
        job_id=str(body.get("job_id") or ""))
    return JSONResponse(out, status_code=status)


@router.post("/api/buyer-holds/return")
async def give_back(request: Request) -> JSONResponse:
    refused = _not_web()
    if refused:
        return refused
    from src.web import publish_jobs

    account = str((await _body(request)).get("account") or "").strip()
    key = await asyncio.to_thread(publish_jobs.account_profile_key, account)
    hold = await asyncio.to_thread(buyer_holds.get, key) if key else await asyncio.to_thread(_taken, account)
    if hold is None or hold.by_email != web_child.web_user():
        # The person who took the profile can always give it back, also after the account went to somebody else.
        grant = await operational_auth.require_account(account)
        key = key or await operational_auth.execute(grant, publish_jobs.account_profile_key, account)
    key = key or hold.profile_key
    if not key:
        return JSONResponse({"ok": False, "code": "unknown", "error": UNKNOWN_ACCOUNT}, status_code=404)
    status, out = await asyncio.to_thread(publish_jobs.return_hold, key, email=web_child.web_user(),
                                          role=_role(request))
    return JSONResponse(out, status_code=status)


def _admin(request: Request) -> JSONResponse | None:
    if _role(request) != web_child.ADMIN_ROLE:
        return JSONResponse({"error": web_child.ADMIN_ONLY_MESSAGE}, status_code=403)
    return None


@router.get("/api/buyer-holds/all")
async def all_holds(request: Request) -> JSONResponse:
    refused = _not_web() or _admin(request)
    if refused:
        return refused
    holds = await asyncio.to_thread(buyer_holds.active)
    problem = await asyncio.to_thread(buyer_holds.store_problem)
    return JSONResponse({"holds": [{**h.public(), "profile_key": h.profile_key, "hold_id": h.file_id} for h in holds],
                         "problem": problem})


@router.post("/api/buyer-holds/return-any")
async def return_any(request: Request) -> JSONResponse:
    refused = _not_web() or _admin(request)
    if refused:
        return refused
    from src.fb_ads_rpa.profile_lease import ProfileLeaseError, physical_profile_key
    from src.web import publish_jobs

    body = await _body(request)
    if body.get("hold_id") and not body.get("profile_key"):
        # A damaged hold has no readable profile key: the admin removes it by its id from the list.
        try:
            done = await asyncio.to_thread(buyer_holds.delete_damaged, str(body.get("hold_id")))
        except TimeoutError:
            return JSONResponse({"ok": False, "code": "busy", "error": publish_jobs.TAKE_BUSY}, status_code=409)
        if not done:
            return JSONResponse({"ok": False, "code": "bad_request",
                                 "error": "Only a damaged hold is removed by its id."}, status_code=400)
        return JSONResponse({"ok": True, "held": False})
    try:
        key = physical_profile_key(str(body.get("profile_key") or ""))
    except ProfileLeaseError:
        return JSONResponse({"ok": False, "code": "bad_request", "error": "Unknown profile."}, status_code=400)
    status, out = await asyncio.to_thread(publish_jobs.return_hold, key, email=web_child.web_user(),
                                          role=_role(request), any_holder=True)
    return JSONResponse(out, status_code=status)
