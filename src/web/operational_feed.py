"""Current named Web account hierarchy; optional observations are binding-scoped."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import hashlib
import json
from urllib.parse import urlencode

from src.web import my_buyers, operational_auth, web_child, feed_handoff

STATES = {"ready", "running", "needs_attention", "held_locally", "verifying", "unknown"}
LOCKED = {"running", "held_locally", "verifying"}


def _binding(row):
    return (operational_auth._canonical(row.get("canonical_id")),
            operational_auth._profile_id(row.get("profile_id")),
            str(row.get("folder_id") or "").strip(),
            operational_auth._instance(row.get("multilogin_instance")),
            str(row.get("user_email") or "").strip().lower(),
            str(row.get("assigned_at") or ""))


def _observations(http, key):
    status, data = my_buyers._call(http, "GET", "/v1/operational-state", key)
    if status in (401, 403):
        raise operational_auth.Denied(403, "Current Hub authorization was refused.")
    # ACL-3372 is independently delivered. A state outage must not invent readiness.
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("observations"), list):
        return {}, False
    result = {}
    for row in data["observations"]:
        if not isinstance(row, dict) or row.get("status") not in STATES:
            continue
        binding = _binding(row)
        if all(binding):
            result[binding] = row if binding not in result else None
    return result, True


def _unknown_reason(observation, available):
    """Describe the evidence without inferring an account or job status."""
    if not available:
        return "state_unavailable"
    if not observation:
        return "no_unique_match"
    attempt = observation.get("latest_attempt")
    if attempt in ("partial", "failed"):
        return attempt
    if not observation.get("observed_at"):
        return "no_confirmation"
    if observation.get("stale") is True:
        return "stale"
    return "unresolved"


def _state(row, observations, state_available):
    ready = row.get("ready") is True
    observation = observations.get(_binding(row)) if ready else None
    if observation and observation.get("binding_ref") != row.get("key"):
        observation = None
    row["status"] = (observation or {}).get("status", "unknown") if ready else "pending"
    row["observed_at"] = str(observation.get("observed_at") or "") if observation else ""
    row["state_version"] = observation.get("version") if observation else None
    row["state_accepted_at"] = observation.get("accepted_at") if observation else None
    row["stale"] = observation.get("stale") is True if observation else False
    if row["status"] == "unknown":
        row["status_reason"] = _unknown_reason(observation, state_available)
        attempted = (observation or {}).get("latest_attempt_at")
        if isinstance(attempted, str):
            try:
                stamp = datetime.fromisoformat(attempted)
            except ValueError:
                pass
            else:
                if stamp.tzinfo:
                    row["latest_attempt_at"] = stamp.isoformat()
    row["locked"] = not ready or row["status"] in LOCKED
    actions = row.get("actions") or {}
    row["actions"] = {"prepare": ready and actions.get("prepare") is True,
                      "open_profile": ready and not row["locked"] and actions.get("open_profile") is True}


def read(date_from: str, date_to: str) -> tuple[int, dict]:
    if not web_child.is_web_child():
        return 403, {"error": "Web workspace required."}
    email, key = operational_auth._named_key()
    http = my_buyers._transport()
    # Read optional state first. The later current, revision-fenced Feed alone
    # establishes visible accounts; an earlier observation can only annotate
    # a matching immutable binding, never retain a revoked account.
    observations, state_available = _observations(http, key)
    path = "/v1/operational-feed" + "?" + urlencode({"from": date_from, "to": date_to})
    status, data = my_buyers._call(http, "GET", path, key)
    if status in (401, 403):
        return 403, {"error": "Current Hub authorization was refused."}
    if status == 409:
        return 409, {"error": "Account assignments changed. Refresh the Feed."}
    if status == 400:
        return 400, {"error": "Choose a valid period of up to 31 days."}
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        return 503, {"error": "Operational Feed is unavailable."}
    actor = data.get("actor") or {}
    if (not isinstance(actor, dict) or actor.get("email") != email
            or actor.get("role") not in {"admin", "team_lead", "buyer"}):
        return 403, {"error": "Current Hub authorization was refused."}
    total = Counter()
    for group in data["groups"]:
        group_status = Counter()
        for person in group["people"]:
            for row in person["accounts"]:
                _state(row, observations, state_available)
                feed_handoff.annotate(row, actor)
                if not state_available:
                    row["actions"] = {"prepare": False, "open_profile": False}
            person["summary"]["statuses"] = dict(Counter(row["status"] for row in person["accounts"]))
            group_status.update(person["summary"]["statuses"])
        group["summary"]["statuses"] = dict(group_status)
        total.update(group_status)
    data["summary"]["statuses"] = dict(total)
    data["sync"] = {"state_available": state_available}
    return 200, data


def validator(data: dict) -> str:
    """Opaque representation validator of the fresh, complete actor-scoped projection."""
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return 'W/"' + hashlib.sha256(canonical.encode()).hexdigest() + '"'
