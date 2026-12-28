"""ACL-2091 part A: one owner of "why is this profile paused".

A *hold* is a stop that needs a person: a Facebook checkpoint, a login page, a Meta policy block
(368 and the 1404078/2859015/1404163 family) and a frozen Ads Manager tab whose one replacement is
already spent. A hold has no timer, survives a dashboard restart (``account_holds.json`` next to
``warm_sessions.json``) and ends only through :func:`clear`. Timed stops (rate limit, token-only
logged out, the first frozen tab) stay in ``account_spend_api._COOLDOWN``; this module only keeps
their action/label beside them so the refusal can say what happened.

The block belongs to the physical profile (``physical_profile_key``), so every label that shares the
profile shows it. Nothing here talks to Meta, opens a window or touches a tab.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger(__name__)

#: Kinds that become a hold (no timer). `logged_out` only with page evidence.
HOLD_KINDS = ("checkpoint", "logged_out", "policy_block", "page_unresponsive")
#: Codes of a Meta block that mean "stop and let a person look" (368 is POLICY_CODES in graph.py).
POLICY_CODES = (368, 1404078, 2859015, 1404163)
ACCOUNT_BLOCKED_CODE = "account_blocked"
#: ACL-2595: Graph code of "Please authenticate your account" (31/3858385) kept on a checkpoint-kind hold.
AUTH_REQUIRED_CODE = 31
HOLDS_FILE = "account_holds.json"

_LOCK = threading.RLock()
#: Test seam: a path that replaces the file in the local config dir.
_PATH_OVERRIDE: Path | None = None
#: key -> (action, label) of the timed stop kept in `_COOLDOWN` (not persisted).
_TIMED_META: dict[str, tuple[str, str, float]] = {}
#: A remembered action/label older than this is not quoted (the longest timed pause is far shorter).
_TIMED_META_TTL_S = 3600.0

# ───────────────────────── action of the stop ─────────────────────────

_ACTION: contextvars.ContextVar[str] = contextvars.ContextVar("acl_problem_action", default="")
#: True when an entry point named the action itself (not a `only_if_unset` default). The var lives in the
#: thread that runs the operation: the queued dispatcher runs each read (and sets this) in that read's own thread.
_EXPLICIT: contextvars.ContextVar[bool] = contextvars.ContextVar("acl_problem_action_explicit", default=False)
#: Actions a person starts on purpose; only these may probe a held profile (and lift the hold).
#: ACL-2668 (решение 15): Publish, команды по кампаниям и Check plan — тоже действие человека и работают
#: как Retry. Автоматические чтения (`schedule`, `attention`, `action`) сюда не входят и держат паузу.
#: ACL-2668/2847: the profile whose tab was found on a login/checkpoint page by this action's own tab look.
_LOCK_SEEN: contextvars.ContextVar[str] = contextvars.ContextVar("acl_problem_lock_seen", default="")
BUYER_ACTIONS = ("retry", "read", "open", "publish", "command", "check_plan")

ACTION_TEXT = {
    "schedule": "a scheduled read",
    "attention": "a background read",
    "action": "a refresh after your action",
    "retry": "Retry",
    "open": "Open profile",
    "read": "Read",
    "check_plan": "Check with Meta",
    "publish": "Publish",
    "command": "a campaign change",
}
_FALLBACK_ACTION = "a read"


@contextlib.contextmanager
def problem_action(action: str, *, only_if_unset: bool = False) -> Iterator[None]:
    """Name the action running in this context. The innermost caller wins, except with `only_if_unset`
    (a default for code that may run under a caller that already named the real action)."""
    keep = (only_if_unset and _ACTION.get()) or not action
    token = _ACTION.set(_ACTION.get() if keep else str(action))
    etoken = _EXPLICIT.set(_EXPLICIT.get() or (not keep and not only_if_unset))
    stoken = _LOCK_SEEN.set("") if not keep else None      # a new action starts without a lock seen
    try:
        yield
    finally:
        if stoken is not None:
            _LOCK_SEEN.reset(stoken)
        _EXPLICIT.reset(etoken)
        _ACTION.reset(token)


def buyer_started() -> bool:
    """Did a person start the running action (Retry, Read, Publish, a campaign command, Check plan)?
    Schedules, background reads, refreshes after an action and a defaulted `a read` are not."""
    return bool(_EXPLICIT.get()) and _ACTION.get() in BUYER_ACTIONS


def lock_seen_now(key: str) -> bool:
    """ACL-2668: this action's own tab look just found the profile on a login/checkpoint page: that look is the
    probe's answer, so the hold stands and its text is shown (no second probe through a session)."""
    return bool(key) and _LOCK_SEEN.get() == key


def reset_lock_seen() -> None:
    """Each tab look starts clean: a checkpoint the person fixed is not refused on a later look of the same action."""
    _LOCK_SEEN.set("")


def lift_after_probe(key: str) -> bool:
    """ACL-2668: the page of a held profile answered a person's own action: the hold is over.

    Called right after the tab came up healthy (no checkpoint, no login page, a Graph session). Does nothing
    outside a buyer-started action. If the problem is still there, the next stop sets the hold again and the
    row shows its reason, as after Retry.
    """
    if not buyer_started():
        return False
    if _ACTION.get() in ("publish", "command", "check_plan") and is_auth_hold(key):
        return False        # ACL-2652: a person's write clears the code-31 hold only after Meta answered (settle/_finish_open)
    return clear(key, _ACTION.get() or "retry")


def current_action() -> str:
    """Human text of the running action (`a read` when no entry point named it)."""
    raw = _ACTION.get()
    return ACTION_TEXT.get(raw, raw) or _FALLBACK_ACTION


def action_for_trigger(trigger: str) -> str:
    """Map a read trigger (`schedule`, `attention`, `action`, `retry`, `button`...) to an action name."""
    trig = str(trigger or "").strip().lower()
    if trig in ("schedule", "attention", "action", "retry", "open"):
        return trig     # ACL-2653: `open` is the person's Open button: it may probe a held profile
    return "read"


# ───────────────────────── persisted holds ─────────────────────────

def _path() -> Path:
    if _PATH_OVERRIDE is not None:
        return _PATH_OVERRIDE
    from config.paths import get_local_config_dir

    return Path(get_local_config_dir()) / HOLDS_FILE


def _load() -> dict[str, dict[str, Any]]:
    """Read the file on every call (a second dashboard on the same config dir sees it). Fails open."""
    try:
        raw = _path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        log.warning("account holds unreadable (%s); using the timers only", type(exc).__name__)
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        log.warning("account holds file is corrupt; using the timers only")
        return {}
    if not isinstance(data, dict):
        log.warning("account holds file has an unexpected shape; using the timers only")
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict) and v.get("kind") in HOLD_KINDS}


def _save(holds: dict[str, dict[str, Any]]) -> bool:
    path = _path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(holds, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError as exc:
        log.warning("account holds not saved (%s)", type(exc).__name__)
        return False


def _event(name: str, **fields: Any) -> None:
    try:
        from src.fb_ads_rpa import run_telemetry as _rt

        _rt.record(name, None, diag={"source": "account_blocks", **fields})
    except Exception:  # noqa: BLE001 — telemetry never breaks a stop
        pass


# ───────────────────────── classification ─────────────────────────

def _code_of(stop: Any) -> int | None:
    code, sub = getattr(stop, "code", None), getattr(stop, "subcode", None)
    for value in (sub, code):
        if value in POLICY_CODES:
            return int(value)
    return int(code) if isinstance(code, int) else None


def is_hold_stop(stop: Any, *, replacement_spent: bool = True) -> bool:
    """Does this stop become a hold? Token-only `LoggedOut` (no page evidence) never does."""
    kind = getattr(stop, "kind", "")
    if kind in ("checkpoint", "policy_block"):
        return True
    if kind == "logged_out":
        return bool(getattr(stop, "page_seen", False))
    if kind == "page_unresponsive":
        return bool(replacement_spent)
    return False


def note_stop(key: str, label: str, stop: Any, action: str = "", *, replacement_spent: bool = True,
              page: str = "", title: str = "") -> bool:
    """Record a stop. Returns True when a persisted hold was set (False: timed or ignored).

    `action` defaults to the one named by the entry point (`problem_action`). Timed kinds only remember
    their action/label here; the caller keeps the timer.
    """
    kind = getattr(stop, "kind", "")
    action = action or current_action()
    if not key:
        return False
    if not is_hold_stop(stop, replacement_spent=replacement_spent):
        if kind in ("rate_limited", "logged_out", "page_unresponsive"):
            with _LOCK:
                _TIMED_META[key] = (action, str(label or ""), time.monotonic())
            _event("profile_block_set", kind=kind, code=getattr(stop, "code", None), action=action, timed=True,
                   page_seen=bool(getattr(stop, "page_seen", False)), signal=_signal_of(stop))
        return False
    with _LOCK:
        holds = _load()
        now = time.time()
        old = holds.get(key) or {}
        # ACL-2653: the same stop found again keeps its first-seen date; only `seen` moves.
        again = old.get("kind") == kind and old.get("code") == _code_of(stop)
        holds[key] = {"kind": kind, "code": _code_of(stop), "label": str(label or ""), "action": action,
                      "at": old.get("at", now) if again else now, "target_id": str(getattr(stop, "target_id", "") or "")}
        # ACL-2841: the tab it was seen on (`login`) and Meta's own page title, shown on the row.
        if page:
            holds[key]["page"] = page
        if title:
            holds[key]["title"] = title
        # ACL-3106: what the stop was seen on; the same stop found again keeps the first signal it had.
        signal = (old.get("signal") if again else "") or _signal_of(stop)
        if signal:
            holds[key]["signal"] = signal
        if again:
            holds[key]["seen"] = now
        if not _save(holds):
            return False        # fail open: the caller keeps its timer
    _event("profile_block_set", kind=kind, code=_code_of(stop), action=action, timed=False,
           page_seen=bool(getattr(stop, "page_seen", False)), signal=signal)
    return True


def _signal_of(stop: Any) -> str:
    """ACL-3106: the stop's own sanitized signal (`graph.stop_signal` / "Graph <code>/<sub>"), bounded."""
    return str(getattr(stop, "signal", "") or "")[:80]


def is_person_lock(held: dict[str, Any] | None) -> bool:
    """ACL-2653: a Facebook user lock / security check of the person (not "confirm this account", code 31)."""
    return bool(held) and held.get("kind") == "checkpoint" and held.get("code") != AUTH_REQUIRED_CODE


def _clean_title(title: str) -> str:
    """ACL-2841: the tab title as Meta wrote it: one line, no control characters, bounded."""
    return " ".join(str(title or "").split())[:200]


def note_person_lock(key: str, label: str, action: str = "", *, page: str = "", title: str = "",
                     signal: str = "") -> bool:
    """Record a person-level Facebook lock (no Graph code). Keeps the original `at` of a hold that already exists.

    `page="login"`: the tab is on the Facebook login page (the profile is logged out). `title`: Meta's page title.
    Returns True when a new hold was written. Nothing here talks to Meta; only a person's Retry clears it.
    ACL-3106: `signal` is the sanitized address (`graph.stop_signal`) the lock was seen on.
    """
    if not key:
        return False
    title = _clean_title(title)
    if is_held(key):
        _touch_seen(key, title, signal)
        return False
    from src.fb_api.graph import Checkpoint

    text = "the profile is logged out of Facebook" if page == "login" else "the profile is on a Facebook checkpoint"
    return note_stop(key, label, Checkpoint(text, signal=signal), action or current_action(), page=page, title=title)


def _touch_seen(key: str, title: str = "", signal: str = "") -> None:
    """The time the lock was last seen (read time of the refusal); the first date `at` stays.

    ACL-3106: a checkpoint hold without a signal (an older build wrote it) takes the one seen now; one it has stays."""
    with _LOCK:
        holds = _load()
        if key in holds:
            holds[key]["seen"] = time.time()
            if title and holds[key].get("kind") == "checkpoint":
                holds[key]["title"] = title
            if signal and holds[key].get("kind") == "checkpoint" and not holds[key].get("signal"):
                holds[key]["signal"] = str(signal)[:80]
            _save(holds)


def note_tab_url(key: str, label: str, url: str, action: str = "", title: str = "") -> bool:
    """ACL-2653: a profile tab on facebook.com/checkpoint/... is a Facebook lock: record the hold (once) and say so.

    ACL-2841: the login/recover page counts too (the profile is logged out); `title` is the tab title, Meta's own text.
    No Graph call, only the address. True when the address is a lock.
    ACL-3106: a lock is read by host and first path segment (`graph.classify_stop_url`); a settings or verification
    page (Accounts Center two-factor, a 2FA setup page) is not one. Such a page that an older build read as a lock is
    only noted in telemetry (`profile_lock_ignored`). The hold keeps the sanitized address as its `signal`."""
    import urllib.parse

    from src.fb_api import graph

    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if not (host == "facebook.com" or host.endswith(".facebook.com")):
        return False
    where = graph.classify_stop_url(parts.path, host)
    if where not in ("checkpoint", "login"):
        if graph._legacy_stop_kind(parts.path) == "checkpoint":  # noqa: SLF001 - telemetry of the narrowed rule
            _event("profile_lock_ignored", signal=graph.stop_signal(url))
        return False
    _LOCK_SEEN.set(key)
    note_person_lock(key, label, action, page="login" if where == "login" else "", title=title,
                     signal=graph.stop_signal(url))    # keeps the `at` of an existing hold
    return True


def is_held(key: str) -> bool:
    """Is this physical profile waiting for a person? Builder prep and background reads must ask first."""
    return bool(key) and key in _load()


def hold_of(key: str) -> dict[str, Any] | None:
    held = _load().get(key) if key else None
    return dict(held) if held else None


def clear(key: str, by: str = "retry", *, kind: str = "") -> bool:
    """Lift the hold of a profile (`kind` limits it to one kind). Returns True when one was removed."""
    if not key:
        return False
    with _LOCK:
        holds = _load()
        held = holds.get(key)
        if not held or (kind and held.get("kind") != kind):
            return False
        del holds[key]
        _save(holds)
        _TIMED_META.pop(key, None)
    _event("profile_block_cleared", kind=held.get("kind"), by=by,
           held_s=max(0, int(time.time() - float(held.get("at") or time.time()))))
    return True


def lift_auth_hold(key: str, by: str = "publish") -> bool:
    """ACL-2595/2652: a person-started Publish, budget/status edit or shut-off lifts the "Meta asks to confirm this account" hold (code 31) and goes on.

    Only that kind of hold: every other checkpoint still clears through Retry. If the check is still pending, Meta
    answers 31/3858385 again, the sticky `AuthRequired` stop sets the hold again after at most one refused call.
    """
    held = hold_of(key)
    if not held or held.get("kind") != "checkpoint" or held.get("code") != AUTH_REQUIRED_CODE:
        return False
    return clear(key, by, kind="checkpoint")


_PERSON_EDIT: contextvars.ContextVar[bool] = contextvars.ContextVar("acl_person_edit", default=False)


@contextlib.contextmanager
def person_edit() -> Iterator[None]:
    """ACL-2652: the running action is a person's own write (budget/status edit, shut-off). Only inside it may
    a session pass a code-31 hold; the file is cleared afterwards, and only once Meta has answered (`settle_person_probe`)."""
    token = _PERSON_EDIT.set(True)
    try:
        yield
    finally:
        _PERSON_EDIT.reset(token)


@contextlib.contextmanager
def background_action() -> Iterator[None]:
    """ACL-3559: a follow-up that runs in the context of a person's action but is not that action: it may not
    probe or touch a held profile."""
    token = _PERSON_EDIT.set(False)
    try:
        with problem_action("attention"):
            yield
    finally:
        _PERSON_EDIT.reset(token)


#: key -> monotonic time of a person's "Open profile" press whose one status read is still to run.
_PERSON_OPEN: dict[str, float] = {}
_PERSON_OPEN_TTL_S = 600.0


def mark_person_open(key: str) -> None:
    """ACL-2652: a person pressed Open profile (single or `open_many`); its one status read may pass a code-31 hold."""
    if key:
        with _LOCK:
            _PERSON_OPEN[key] = time.monotonic()


def person_open_pending(key: str) -> bool:
    with _LOCK:
        at = _PERSON_OPEN.get(key)
        if at is not None and time.monotonic() - at > _PERSON_OPEN_TTL_S:
            _PERSON_OPEN.pop(key, None)
            at = None
    return at is not None


def consume_person_open(key: str) -> bool:
    """True once for each pressed Open: the status read that follows it runs as the person's own."""
    pending = person_open_pending(key)
    if pending:
        with _LOCK:
            _PERSON_OPEN.pop(key, None)
    return pending


def is_auth_hold(key: str) -> bool:
    held = hold_of(key)
    return bool(held and held.get("kind") == "checkpoint" and held.get("code") == AUTH_REQUIRED_CODE)


def person_auth_probe(key: str) -> bool:
    """A person-started write meets an auth-required hold: it may make its one attempt."""
    return _PERSON_EDIT.get() and is_auth_hold(key)


def clear_auth_hold(key: str, by: str = "command") -> bool:
    """Clear the code-31 hold after Meta answered without a stop. Other holds are never cleared here."""
    return is_auth_hold(key) and clear(key, by, kind="checkpoint")


def settle_person_probe(key: str, client: Any, by: str = "command") -> bool:
    """End of a person's write session: no Graph call, or a stop, keeps (a stop re-notes) the hold; a clean answer ends it."""
    if not _PERSON_EDIT.get() or client is None or getattr(client, "stopped", None) is not None:
        return False
    if not int(getattr(client, "calls", 0) or 0):
        return False
    return clear_auth_hold(key, by)


def lift_frozen_hold(key: str, by: str = "open") -> bool:
    """ACL-2652: the owner reopened the profile (Open profile) or its tab answered: a persisted "tab stopped answering"
    hold ends. Only that kind; a still-frozen tab sets the hold again on the very next read."""
    return clear(key, by, kind="page_unresponsive")


def forget_timed(key: str) -> None:
    """Drop the action/label kept beside a timer (called when the timer ends or is replaced)."""
    with _LOCK:
        _TIMED_META.pop(key, None)


# ───────────────────────── texts ─────────────────────────

def _reason(kind: str, label: str, action: str, code: int | None, same_profile: bool, signal: str = "") -> str:
    who = f"{label} (same profile)" if same_profile else (label or "the profile")
    if kind == "checkpoint" and code == AUTH_REQUIRED_CODE:
        return "Meta asks to confirm this account (security check)."
    if kind == "checkpoint":
        # ACL-3106: the signal that set the hold (a page address or a Graph answer); old holds have none.
        return (f"Facebook security check on {who}, found during {action} ({signal})." if signal
                else f"Facebook security check on {who}, found during {action}.")
    if kind == "logged_out":
        return f"{who} is logged out of Facebook, found during {action}."
    if kind == "policy_block":
        return f"Meta blocked {action} on {who} as suspicious (error {code or 368})."
    if kind == "page_unresponsive":
        return f"The Ads Manager tab of {who} stopped answering during {action}."
    if kind == "token_expired":
        return f"The Ads Manager session of {who} expired during {action}."
    if kind == "rate_limited":
        return f"Meta rate limit on {who}, reached during {action}."
    return f"{who} was stopped during {action}."


def _next_step(kind: str, code: int | None, *, mins: int = 0, replaceable: bool = False) -> str:
    if kind == "checkpoint" and code == AUTH_REQUIRED_CODE:
        return ("Open Ads Manager in this profile and complete the check, then press Retry on this profile. "
                "Existing ads keep running.")
    if kind == "checkpoint":
        return "Solve the checkpoint in the open profile window, then press Retry."
    if kind == "logged_out":
        return "Log in in the open profile window, then press Retry."
    if kind == "policy_block":
        if code == 1404163:
            try:
                from src.fb_api.error_catalog import explain

                step = explain(1404163).action_en
            except Exception:  # noqa: BLE001
                step = ""
            if step:
                return step
        return "Check the account and its Business Manager. Retrying soon risks a checkpoint or a ban."
    if kind == "page_unresponsive":
        return "The next action opens a fresh tab." if replaceable else "Press Retry to open a fresh tab."
    return f"Waiting about {max(1, mins)} min."


#: ACL-2847: the one text of a profile that is logged out of Facebook (a login-page tab or a Graph logout).
LOGIN_REASON = "Logged out of Facebook."
LOGIN_NEXT = "Open the profile, log in to Ads Manager, then publish again."


def is_login_hold(held: dict[str, Any] | None) -> bool:
    """ACL-2847: a hold of a profile that is logged out (login-page tab, or a Graph answer that said so)."""
    return bool(held) and (held.get("kind") == "logged_out"
                           or (held.get("kind") == "checkpoint" and held.get("page") == "login"))


def _suffix(verb: str) -> str:
    return {"publish": " Nothing was created.", "read": " Nothing was called."}.get(verb, "")


def describe(kind: str, label: str, action: str, code: int | None = None, *, same_profile: bool = False,
             left_s: float = 0.0, replaceable: bool = False, signal: str = "") -> tuple[str, str]:
    """`(reason line, next step)` for one stop. `kind` may be `token_expired` for a token-only logout.

    ACL-3106: `signal` (the hold's `signal`) is named only by a Facebook security-check sentence."""
    mins = int(left_s // 60) + 1 if left_s and left_s != float("inf") else 0
    step_kind = "rate_limited" if kind == "token_expired" else kind
    return (_reason(kind, label, action, code, same_profile, str(signal or "")),
            _next_step(step_kind, code, mins=mins, replaceable=replaceable))


def refusal(key: str, label: str, verb: str = "", *, timed: tuple[float, str] | None = None,
            replaceable: bool = False) -> tuple[str, str] | None:
    """`(message, "account_blocked")` when the profile must not be touched, else None.

    A persisted hold wins. `timed=(left_s, kind)` describes the in-memory cooldown of the caller; it is
    explained with the same texts (the old "waiting about 10 min" lines are gone).
    """
    held = _load().get(key) if key else None
    # ACL-2847: Publish and Check plan quote the one text; a read keeps its own wording for a Graph logout.
    if is_login_hold(held) and (held.get("kind") != "logged_out" or verb == "publish" or _ACTION.get() == "check_plan"):
        _event("profile_block_refused", kind=held["kind"], verb=verb, action_of_block=held.get("action"))
        return f"{LOGIN_REASON} {LOGIN_NEXT}", ACCOUNT_BLOCKED_CODE     # ACL-2847: the same words everywhere, no suffix
    if held:
        reason, step = describe(held["kind"], held.get("label") or label, held.get("action") or _FALLBACK_ACTION,
                                held.get("code"), same_profile=bool(label and held.get("label") not in ("", label)),
                                signal=held.get("signal") or "")
        _event("profile_block_refused", kind=held["kind"], verb=verb, action_of_block=held.get("action"))
        # ACL-2652: a frozen tab is not a problem of the account; its code stays the tab's own.
        code_out = "page_unresponsive" if held["kind"] == "page_unresponsive" else ACCOUNT_BLOCKED_CODE
        return f"{reason} {step}{_suffix(verb)}", code_out
    if timed is not None and timed[0] > 0:
        left, kind = timed
        with _LOCK:
            action, owner, at = _TIMED_META.get(key, (_FALLBACK_ACTION, "", 0.0))
            if at and time.monotonic() - at > _TIMED_META_TTL_S:
                _TIMED_META.pop(key, None)
                action, owner = _FALLBACK_ACTION, ""
        if kind == "logged_out":
            kind = "token_expired"
        reason, step = describe(kind, owner or label, action, None, same_profile=bool(owner and label and owner != label),
                                left_s=left, replaceable=replaceable)
        _event("profile_block_refused", kind=kind, verb=verb, action_of_block=action)
        return f"{reason} {step}{_suffix(verb)}", ACCOUNT_BLOCKED_CODE
    return None


def view(labels: dict[str, str] | list[str]) -> dict[str, dict[str, Any]]:
    """Block of every label that has one. `labels` is `{label: key}` or a list of labels (keys resolved here)."""
    if not isinstance(labels, dict):
        labels = {lab: _key_of(lab) for lab in labels}
    holds = _load()
    out: dict[str, dict[str, Any]] = {}
    for label, key in labels.items():
        held = holds.get(key) if key else None
        if not held:
            continue
        reason, step = describe(held["kind"], held.get("label") or label, held.get("action") or _FALLBACK_ACTION,
                                held.get("code"), same_profile=held.get("label") not in ("", label),
                                signal=held.get("signal") or "")
        login = is_login_hold(held)
        if login:
            reason, step = LOGIN_REASON, LOGIN_NEXT
        out[label] = {"kind": held["kind"], "code": held.get("code"), "reason": reason, "next": step,
                      "action": held.get("action") or "", "at": held.get("at"), "left_s": None,
                      "window_open": None, "can_retry": True, "needs_confirm": held["kind"] == "policy_block",
                      "person_lock": is_person_lock(held) or login, "seen": held.get("seen") or held.get("at"),
                      "page": "login" if login else (held.get("page") or ""), "title": held.get("title") or ""}
    return out


def _key_of(label: str) -> str:
    try:
        from src.analysis_agent import account_spend as _as

        return _as._profile_key(label)
    except Exception:  # noqa: BLE001 — unknown account: no block to show
        return ""
