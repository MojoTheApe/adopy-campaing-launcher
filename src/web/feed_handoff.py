"""Owner-only manual transfer. Browser requests never attest device closure."""
from __future__ import annotations

import json
import os
import re

from src.web import buyer_holds, operational_auth as auth, profile_ownership as ownership


def _recipient(email):
    # Trusted operator enrollment for the manual pilot, never a browser input.
    try:
        registry = json.loads(os.environ.get("ACL_MANUAL_PROFILE_DEVICES", "{}"))
    except ValueError:
        return None
    if not isinstance(registry, dict):
        return None
    name = registry.get(email)
    if (isinstance(name, str) and re.fullmatch(r"[a-z0-9_-]{1,80}", name)
            and list(registry.values()).count(name) == 1):
        return "device:" + name
    return None


def annotate(row, actor):
    if not ownership.enabled() or row.get("ready") is not True:
        return
    data = row.get("transfer") or {}
    phase = data.get("phase", "attention")
    mine = row["user_email"] == actor["email"]
    enrolled = mine and bool(_recipient(actor["email"]))
    hold = buyer_holds.get(row["profile_id"])
    held = hold and not hold.damaged and hold.by_email == row["user_email"]
    if phase == "local" and enrolled:
        # A newly enrolled machine must not inherit the previous device grant.
        try:
            grant = auth.account(row["account_name"], projection=False)
            if grant.owner != actor["email"] or grant.assignment != row["assignment_ref"]:
                phase = "attention"
            else:
                ownership._require_owned(ownership._call(grant, "inspect"),
                                         _recipient(grant.owner), data.get("epoch"))
        except auth.Denied:
            phase = "attention"
    if phase == "server" and held:
        phase = "receipt"
    elif (phase == "local" and not held) or (hold and phase in ("uninitialized", "server")):
        phase = "attention"
    if phase in ("server", "uninitialized"):
        if enrolled:
            row["actions"]["take"] = not row["locked"]
        elif mine:
            phase = "unavailable"
    else:
        row["locked"] = True
        row["actions"]["open_profile"] = False
        row["status"] = {"local": "held_locally", "taking": "verifying", "returning": "verifying",
                         "receipt": "verifying"}.get(phase, "needs_attention")
        if enrolled and phase == "local":
            row["actions"]["send_back"] = True
        if mine and phase == "receipt":
            row["actions"]["verify"] = True
    row["handoff"] = phase
    if enrolled and (phase in {"local", "returning", "receipt"} or os.getenv("ACL_MANAGED_PROFILE_AGENT") == "1"):
        try:
            grant = auth.account(row["account_name"], projection=False)
            if grant.actor != grant.owner or grant.assignment != row["assignment_ref"]:
                raise auth.Denied(403,"Stale grant")
            info = ownership._call(grant, "device", owner=_recipient(grant.actor), epoch=data["epoch"])
            state = info.get("state", "attention")
            if phase == "attention":
                state = "attention"
            elif phase == "receipt":
                state = "closed"
            if state:
                row["managed_launch"] = state
        except (auth.Denied, KeyError):
            row["managed_launch"] = "attention"



def perform(body):
    from src.web import publish_jobs

    if not ownership.enabled():
        raise auth.Denied(403, "Profile coordination is unavailable.")
    managed = isinstance(body, dict) and body.get("managed") is True
    if managed:
        if body.get("action") != "take" or os.getenv("ACL_MANAGED_PROFILE_AGENT") != "1":
            raise auth.Denied(409, "Managed local launch unavailable.")
        body = {k:v for k,v in body.items() if k != "managed"}
    if (not isinstance(body, dict) or set(body) != {"account", "assignment_ref", "action", "epoch"}
            or not isinstance(body["account"], str) or type(body["epoch"]) is not int
            or body["epoch"] < 0 or body["action"] not in ("take", "send_back", "verify")):
        raise auth.Denied(400, "Invalid handoff request.")
    grant = auth.account(body["account"])
    if grant is None or grant.actor != grant.owner or grant.assignment != body["assignment_ref"]:
        raise auth.Denied(403, "Only the current assigned owner may transfer this profile.")
    with auth.job_grant(grant):
        auth.revalidate(grant)
        record = ownership._call(grant, "inspect")
        epoch = body["epoch"]
        if record.get("epoch", 0) != epoch:
            raise auth.Denied(409, "The transfer changed. Refresh before trying again.")
        if body["action"] == "verify":
            # release_returned_hold checks a current server receipt under the physical lease.
            ownership.release_returned_hold(grant, epoch)
            return 200, {"ok": True, "message": "Return verified. Server ownership restored."}
        recipient = _recipient(grant.actor)
        if not recipient:
            raise auth.Denied(409, "No enrolled manual device. Contact your administrator.")
        if body["action"] == "take":
            if managed and ownership._call(grant, "device", owner=recipient, epoch=epoch).get("state") != "available":
                raise auth.Denied(409, "The enrolled device is unavailable. Refresh before trying again.")
            fence = ownership.authorize(grant)
            if not fence or fence.epoch != (epoch or 1):
                raise auth.Denied(409, "The profile owner changed.")
            with ownership.managed_intent(managed):
                status, result = publish_jobs.take_over(grant.account, email=grant.actor,
                                                       role=grant.role, trusted_device_owner=recipient)
            if status != 200 or not result.get("ownership_epoch"):
                raise auth.Denied(status if status >= 400 else 409,
                                  "Transfer not confirmed. Do not open locally. Refresh and check ownership.")
            if managed:
                return 200, {"ok": True, "message": "Reserved. Waiting for device confirmation."}
            return 200, {"ok": True, "message": "Server stopped. Check the current local reservation before opening."}
        ownership._require_owned(record, recipient, epoch)
        hold = buyer_holds.get(grant.profile_id)
        if not hold or hold.damaged or hold.by_email != grant.actor:
            raise auth.Denied(409, "The local hold requires reconciliation.")
        target = ownership._owner()
        closing = ownership._call(grant, "begin", owner=recipient, target=target, epoch=epoch)
        if (closing.get("phase"), closing.get("owner"), closing.get("target"), closing.get("epoch")) != (
                "closing", recipient, target, epoch + 1):
            raise auth.Denied(409, "Unable to confirm the return request.")
        return 200, {"ok": True, "message": "Return pending. Trusted device closure confirmation is required."}
