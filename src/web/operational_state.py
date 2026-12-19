"""Emit sanitized observations from actual named Web execution workers.

The Hub is authoritative; the local caches and desktop producers stay intact.
A failed submission leaves the existing good observation untouched.
"""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
import hashlib
import json
import logging
import re
import threading

from src.web import my_buyers, operational_auth, user_accounts, web_child

log = logging.getLogger(__name__)
_SENT: OrderedDict[str, None] = OrderedDict()
_SENT_LOCK = threading.Lock()
_SENT_LIMIT = 2048
_STATES = frozenset({"ACTIVE", "PAUSED", "DELETED", "ARCHIVED", "IN_PROCESS",
                     "DISAPPROVED", "PREAPPROVED", "PENDING_REVIEW", "PENDING_BILLING_INFO",
                     "WITH_ISSUES", "CAMPAIGN_PAUSED", "ADSET_PAUSED", "UNKNOWN"})


def _source_time(value: str | None = None) -> str | None:
    try:
        moment = datetime.fromisoformat(value) if value else datetime.now(timezone.utc)
        if moment.tzinfo is None:
            return None
        return moment.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (TypeError, ValueError):
        return None


def _emit(grant, kind: str, correlation: str, revision: int, source_at: str | None, payload: dict) -> bool:
    if not web_child.is_web_child() or grant is None or not source_at:
        return False
    try:
        email = web_child.web_user()
        key = user_accounts.load_key()
        if grant.actor != email or not key or user_accounts._email_of(key) != email:
            return False
        # Hub checks the originating grant's exact current actor-scoped assignment
        # reference again at its transactional write boundary.
        body = {"assignment_ref": grant.assignment, "kind": kind, "correlation_id": correlation,
                "revision": revision, "source_at": source_at, "payload": payload}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()
        with _SENT_LOCK:
            if digest in _SENT:
                _SENT.move_to_end(digest)
                return True
        status, _ = my_buyers._call(my_buyers._transport(), "POST", "/v1/operational-state/events", key, body)
        if status == 200:
            with _SENT_LOCK:
                _SENT[digest] = None
                if len(_SENT) > _SENT_LIMIT:
                    _SENT.popitem(last=False)
            return True
        return False
    except Exception:
        log.warning("An operational observation could not be submitted")
        return False


def _campaign(row: dict) -> dict | None:
    identity = str(row.get("id") or "")
    status = row.get("status")
    effective = row.get("effective_status")
    if not re.fullmatch(r"[0-9]{1,30}", identity) or status not in _STATES or effective not in _STATES:
        return None
    return {"id": identity, "status": status, "effective_status": effective}


def publish_job(grant, snapshot: dict) -> None:
    """Use the actual job snapshot and verified result, never a browser counter."""
    if grant is None or not web_child.is_web_child() or snapshot.get("fb_backend") != "api":
        return
    from src.analysis_agent.account_names import account_key

    if account_key(snapshot.get("account_label")) != account_key(grant.account):
        return
    job_id = str(snapshot.get("job_id") or "")
    revision = snapshot.get("status_revision")
    if not job_id or type(revision) is not int or revision < 1:
        return
    status = snapshot.get("status")
    results = snapshot.get("results") or []
    phase = status
    if status == "cancelling":
        phase = "running"
    elif status == "done":
        expected = int(snapshot.get("total") or 0)
        failed = (expected <= 0 or snapshot.get("errors") or len(results) != expected
                  or any(r.get("success") is not True
                         or not snapshot.get("dry_run") and r.get("publishable") is not True for r in results))
        if failed:
            phase = "failed"
    elif status in ("pending", "queued", "running") and snapshot.get("dry_run"):
        phase = "verifying"
    if phase not in {"pending", "queued", "running", "verifying", "done", "failed", "cancelled"}:
        return
    source_at = _source_time(snapshot.get("operational_source_at"))
    _emit(grant, "job", job_id, revision, source_at, {"phase": phase})
    if snapshot.get("dry_run"):
        return
    for result in results:
        if (result.get("backend") != "api" or result.get("success") is not True
                or result.get("publishable") is not True or result.get("status") != "PAUSED"):
            continue
        readback = result.get("readback") or {}
        if readback.get("ok") is not True or readback.get("mismatches"):
            continue
        if not any(isinstance(check, dict) and check.get("object") == "campaign"
                   and check.get("field") == "status" and check.get("expected") == "PAUSED"
                   and check.get("actual") == "PAUSED" and check.get("ok") is True
                   for check in readback.get("checks") or []):
            continue
        identity = str(result.get("campaign_id") or "")
        checked = _campaign({"id": identity, "status": "PAUSED", "effective_status": "UNKNOWN"})
        result_time = _source_time(result.get("ts")) if result.get("ts") else None
        if checked is not None and result_time:
            _emit(grant, "campaign", f"{job_id}:{identity}", 1, result_time, {**checked, "desired_status": "PAUSED"})


def read_started(grant, correlation: str) -> None:
    _emit(grant, "job", correlation, 1, _source_time(), {"phase": "verifying"})


def read_finished(grant, correlation: str, snapshot) -> None:
    stamp_actual_observation(snapshot, grant=grant)
    observed_inventory(snapshot, grant=grant)
    phase = "failed" if snapshot.state == "failed" else "done"
    _emit(grant, "job", correlation, 2, _source_time(), {"phase": phase})


def stamp_actual_observation(snapshot, *, grant=None) -> None:
    """Capture the source time and hold state once, at actual worker completion.

    Keep the established timestamp field, using full UTC precision for Web
    observations. Existing machine/local snapshot readers accept this format.
    Hold metadata is intentionally transient; replaying a copied observation
    must not probe a different physical hold or create a new hold event.
    """
    grant = grant or operational_auth.current_grant()
    if grant is None or not web_child.is_web_child() or getattr(snapshot, "_operational_stamped", False):
        return
    from src.analysis_agent.account_names import account_key

    if account_key(snapshot.account) != account_key(grant.account) or not snapshot.finished_at_utc:
        return
    snapshot.finished_at_utc = _source_time()
    snapshot._operational_stamped = True
    try:
        from src.analysis_agent.account_spend import _profile_key
        from src.web import buyer_holds

        hold = buyer_holds.get(_profile_key(snapshot.account))
        if hold is None or not hold.damaged:
            until = _source_time(hold.expires_at) if hold is not None else None
            if hold is None or until is not None:
                snapshot._operational_hold = {"held_until": until}
    except Exception:
        log.warning("The current operational hold could not be observed")


def observed_inventory(snapshot, *, grant=None) -> None:
    """Publish an actual completed read; partial or failed reads never replace good."""
    grant = grant or operational_auth.current_grant()
    if grant is None or not web_child.is_web_child() or not snapshot.finished_at_utc:
        return
    from src.analysis_agent.account_names import account_key

    if account_key(snapshot.account) != account_key(grant.account):
        return
    from src.fb_api.account_status import STATUS_MAP

    status = snapshot.account_status if type(snapshot.account_status) is int and snapshot.account_status in STATUS_MAP else None
    campaigns = [_campaign(row) if isinstance(row, dict) else None for row in snapshot.campaigns]
    complete = (snapshot.source == "api" and snapshot.state in ("ok", "empty")
                and not snapshot.stop and not snapshot.error and not snapshot.error_code
                and snapshot.steps.get("campaigns") == "ok" and len(campaigns) <= 500
                and all(row is not None for row in campaigns)
                and len({row["id"] for row in campaigns if row is not None}) == len(campaigns))
    outcome = "complete" if complete else ("failed" if snapshot.state == "failed" else "partial")
    body = {"outcome": outcome, "account_status": status}
    if complete:
        body["campaigns"] = sorted(campaigns, key=lambda row: row["id"])
    source_at = _source_time(snapshot.finished_at_utc)
    if source_at is None:
        return
    # This receipt comes from original observed time and normalized observed
    # facts, even if the same durable snapshot is reconstructed on another call.
    # A retry never generates a fresh correlation or changes the source time.
    receipt = hashlib.sha256(json.dumps([source_at, body], sort_keys=True).encode("utf-8")).hexdigest()[:32]
    _emit(grant, "observation", receipt, 1, source_at, body)
    hold = getattr(snapshot, "_operational_hold", None)
    if hold is not None:
        _emit(grant, "hold", receipt, 1, source_at, hold)
