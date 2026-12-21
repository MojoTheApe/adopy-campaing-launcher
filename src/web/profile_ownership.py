"""ACL-3375: client-side fence at Web execution boundaries.

The central coordinator is authoritative once explicitly enabled for Web Staging.
Legacy Web installations cannot grant a new managed device ownership until the
coordinator and the local-device integration are deployed. Desktop keeps its
existing same-host lease; ACL-3376 will supply the authenticated device bridge.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from http.client import HTTPException
import json
import os
import re
import time
from uuid import UUID

from src.web import web_child, user_accounts


@dataclass(frozen=True)
class Fence:
    profile_id: str
    assignment: str
    epoch: int
    owner: str


_FENCE: ContextVar[Fence | None] = ContextVar("profile_owner_fence", default=None)
_DEPTH: ContextVar[int] = ContextVar("profile_owner_depth", default=0)


_MANAGED = ContextVar("profile_managed_intent", default=False)


@contextmanager
def managed_intent(requested: bool):
    token = _MANAGED.set(requested)
    try:
        yield
    finally:
        _MANAGED.reset(token)


def enabled() -> bool:
    return web_child.is_web_child() and os.environ.get("ACL_PROFILE_COORDINATION") == "1"


def _denied(message: str, status: int = 409):
    from src.web.operational_auth import Denied
    raise Denied(status, message)


@contextmanager
def operation():
    depth = _DEPTH.get()
    depth_token = _DEPTH.set(depth + 1)
    fence_token = _FENCE.set(None) if depth == 0 else None
    try:
        yield
    finally:
        if fence_token is not None:
            _FENCE.reset(fence_token)
        _DEPTH.reset(depth_token)


def _owner() -> str:
    name = os.environ.get("ACL_PROFILE_SERVER_ID", "").strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{1,80}", name):
        _denied("Execution profile ownership is not configured.", 503)
    return "server:" + name


def _call(grant, operation_name: str, *, owner: str | None = None, epoch: int | None = None,
          target: str | None = None, confirmed_closed: bool = False) -> dict:
    from src.web.operational_auth import _named_key

    service = os.environ.get("ACL_PROFILE_COORDINATOR_KEY", "").strip()
    if not service:
        _denied("Execution profile ownership is unavailable.", 503)
    actor, key = _named_key()
    document = {"assignment_ref": grant.assignment, "operation": operation_name}
    if owner is not None:
        document["owner"] = owner
    if epoch is not None:
        document["epoch"] = epoch
    if target is not None:
        document["target"] = target
    if operation_name == "finish" and _MANAGED.get():
        document["managed"] = True
    if confirmed_closed:
        document["confirmed_closed"] = True
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
               "X-ACL-Profile-Coordinator": service, "User-Agent": "acl-dashboard"}
    url = user_accounts.hub_url()
    if getattr(grant, "builder_only", False):
        from src.web import builder_access
        if actor != grant.actor or operation_name not in ("inspect", "bootstrap", "check", "renew"):
            _denied("Builder cannot transfer a profile.", 403)
        purpose = f"builder-lease:{operation_name}:{grant.assignment}"
        url, proof = builder_access.proof_headers(actor, purpose)
        headers.update(proof)
    try:
        status, _, data = user_accounts._urllib_http(
            "POST", url + "/v1/profile-ownership", headers,
            json.dumps(document).encode("utf-8"))
    except (OSError, HTTPException, ValueError):
        _denied("Execution profile ownership is unavailable.", 503)
    if status != 200 or not isinstance(data, dict):
        _denied("Execution profile ownership is unavailable or changed.",
                403 if status in (401, 403) else 409 if status == 409 else 503)
    return data


def _closed_here(grant) -> bool:
    # First enablement has no managed local device owner. The same-host ACL-3173
    # hold must already be clear, and the execution launcher's status must
    # confirm closure. This is not evidence that a previous remote owner closed.
    from src.fb_api.warm import _default_lock_state
    from src.web import buyer_holds
    try:
        return buyer_holds.get(grant.profile_id) is None and (
            _default_lock_state(grant.profile_id, grant.instance) == "stopped")
    except Exception:
        return False


def _require_owned(data: dict, owner: str, epoch: int | None = None) -> int:
    actual = data.get("epoch")
    if (data.get("phase") != "owned" or data.get("owner") != owner
            or type(actual) is not int or actual <= 0 or (epoch is not None and actual != epoch)):
        _denied("The profile is held by another device or needs owner reconciliation.")
    return actual


def authorize(grant) -> Fence | None:
    """Use one captured epoch throughout a named operation, including retries."""
    if not enabled():
        return None
    if grant is None or _DEPTH.get() <= 0:
        _denied("The profile operation has no current execution ownership grant.", 403)
    owner = _owner()
    fence = _FENCE.get()
    if fence is None:
        snapshot = _call(grant, "inspect")
        if snapshot.get("phase") == "uninitialized":
            if not _closed_here(grant):
                _denied("Initial profile closure is not confirmed; reconcile before opening.")
            snapshot = _call(grant, "bootstrap", owner=owner, epoch=0, confirmed_closed=True)
        epoch = _require_owned(snapshot, owner)
        fence = Fence(grant.profile_id, grant.assignment, epoch, owner)
        _FENCE.set(fence)
    if (fence.profile_id, fence.assignment, fence.owner) != (grant.profile_id, grant.assignment, owner):
        _denied("The profile binding changed within the execution operation.", 403)
    current = _call(grant, "check", owner=owner, epoch=fence.epoch)
    _require_owned(current, owner, fence.epoch)
    expires = current.get("expires_at")
    if type(expires) is int and expires < time.time() * 1000 + 60 * 60 * 1000:
        _require_owned(_call(grant, "renew", owner=owner, epoch=fence.epoch), owner, fence.epoch)
    return fence


def require_dispatch_lease(profile_id: str) -> None:
    if not enabled():
        return
    from src.fb_ads_rpa.profile_lease import require_profile_lease, ProfileLeaseError
    try:
        require_profile_lease(profile_id)
    except ProfileLeaseError:
        _denied("The operation cannot dispatch without its local execution lease.")


def check_profile(key: str) -> None:
    if not enabled():
        return
    from src.web.operational_auth import current_grant

    grant = current_grant()
    try:
        parsed = str(UUID(key))
    except (ValueError, AttributeError):
        _denied("The profile is outside the coordinated Multilogin scope.", 403)
    if grant is None or parsed != grant.profile_id:
        _denied("The profile differs from the current execution ownership grant.", 403)
    authorize(grant)

def begin_handoff(grant, target: str) -> int:
    """Trusted server bridge, called while local lease and slot checks are held."""
    if not enabled() or not re.fullmatch(r"device:[a-z0-9_-]{1,80}", target):
        _denied("An authenticated recipient device is required.")
    fence = authorize(grant)
    assert fence is not None
    data = _call(grant, "begin", owner=fence.owner, epoch=fence.epoch, target=target)
    if (data.get("phase"), data.get("owner"), data.get("target"), data.get("epoch")) != (
            "closing", fence.owner, target, fence.epoch + 1):
        _denied("The profile handoff could not establish its closing fence.")
    return fence.epoch + 1


def confirm_server_close(grant, closing_epoch: int, target: str) -> int:
    """Called only after the execution machine has confirmed the physical stop."""
    data = _call(grant, "finish", owner=_owner(), epoch=closing_epoch, confirmed_closed=True)
    return _require_owned(data, target, closing_epoch + 1)

def release_returned_hold(grant, epoch: int) -> bool:
    """Trusted bridge: clear the same-host hold after a confirmed central return.

    ACL-3376 supplies the authenticated local device closure and the resulting
    central server epoch. A client-provided boolean is never a return receipt.
    """
    from src.web import buyer_holds
    from src.fb_ads_rpa.profile_lease import profile_lock

    if not enabled():
        _denied("Coordinated profile return is unavailable.", 503)
    owner = _owner()
    lease = profile_lock(grant.profile_id)
    with buyer_holds.bypass():
        if not lease.acquire(blocking=False):
            _denied("The execution profile still has an active operation.")
    try:
        _require_owned(_call(grant, "check", owner=owner, epoch=epoch), owner, epoch)
        hold = buyer_holds.get(grant.profile_id)
        if hold is None:
            return False
        if hold.damaged or hold.by_email != grant.owner:
            _denied("The local profile hold requires manual reconciliation.")
        buyer_holds.delete(grant.profile_id)
        buyer_holds.audit("return", hold=hold, returned_by=grant.actor, ownership_epoch=epoch)
        return True
    finally:
        lease.release()
