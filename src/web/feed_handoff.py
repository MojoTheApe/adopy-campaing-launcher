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
    if hold and not hold.damaged and not held and phase in ("local", "returning", "server"):
        # A shared account: a colleague has the profile. Nothing is wrong and nothing can be pressed here.
        row.update(locked=True, status="held_locally", handoff="colleague")
        row["actions"]["open_profile"] = False
        return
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


_NOTES = {
    "unavailable": "Manual device not enrolled. Contact your administrator.",
    "taking": "Server closure pending. Do not open locally.",
    "local": "Held on a local device.",
    "colleague": "A colleague works with this profile on their PC. It opens here after they return it. "
                 "If they no longer have this account, ask your administrator.",
    "returning": "Waiting for trusted device closure. If offline, ask your administrator to verify the stop.",
    "receipt": "Server receipt available. Verify return before use.",
    "attention": "Transfer interrupted or expired. Do not reopen. Ask an administrator to reconcile.",
}
_DEVICE_NOTES = {
    "opened": "Launch confirmed by your enrolled PC. Close the profile there before returning it.",
    "pending": "Reserved. Waiting for launch confirmation. Do not start a second copy.",
    "failed": "Local launch failed. Check Multilogin on the enrolled PC and request a verified return before retrying.",
    "offline": "Agent offline. Launch unconfirmed. Reconnect the enrolled PC. Do not open another copy.",
    "closed": "Device reported closure. Request return and wait for server confirmation.",
    "closing": "Waiting for confirmed closure on your enrolled PC.",
}
UNCERTAIN = "Local status uncertain. Do not reopen. Ask your administrator to verify ownership."


def slot(row, *, available=True):
    """What the ordinary account control shows for an annotated row: one note and the allowed buttons."""
    phase, device, actions = row.get("handoff"), row.get("managed_launch"), row.get("actions") or {}
    on_server = phase in ("server", "uninitialized")
    if not available or not phase:
        return {"handoff": phase, "note": "Device status unavailable. Wait for a fresh check.", "buttons": []}
    note = _NOTES.get(phase, "")
    if phase == "local" and actions.get("send_back"):
        note = ("Reserved for manual use on your enrolled PC. No automatic launch. Close Multilogin there before returning."
                if device is None else _DEVICE_NOTES.get(device, UNCERTAIN))
    elif on_server and device == "offline":
        note = "Agent offline. Manual reservation only. Wait for server stop confirmation."
    elif on_server and device not in (None, "available"):
        note = UNCERTAIN
    buttons = []
    if actions.get("take") and on_server and device in (None, "available", "offline"):
        buttons.append({"action": "take", "managed": device == "available",
                        "label": "Open on my PC" if device == "available" else "Open on my PC (manual)"})
    if actions.get("send_back"):
        buttons.append({"action": "send_back", "label": "Request return to server"})
    if actions.get("verify"):
        buttons.append({"action": "verify", "label": "Verify return"})
    return {"handoff": phase, "note": note, "buttons": buttons, "assignment_ref": row["assignment_ref"],
            "epoch": (row.get("transfer") or {}).get("epoch", 0)}


def slots():
    """{account key: slot} of everything the person sees; their own row wins when several people share the account."""
    from datetime import date

    from src.web import operational_feed

    today = date.today().isoformat()
    status, data = operational_feed.read(today, today)
    if status != 200:
        return {}
    me, available, best = data["actor"]["email"], data["sync"]["state_available"], {}
    for group in data["groups"]:
        for person in group["people"]:
            for row in person["accounts"]:
                key = auth.account_key(row.get("account_name"))
                if key not in best or row.get("user_email") == me:
                    best[key] = row
    return auth.Names({key: slot(row, available=available) for key, row in best.items()})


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
