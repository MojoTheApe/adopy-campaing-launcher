"""ACL-3246 (T8 of ACL-3163): «Мои байеры» — the team lead's picker and the admin people table.

The page never talks to the hub and never sees the user key: these functions proxy the hub routes from ACL-3242
(T1) with the key that user_accounts keeps in the machine's secret store.

- Team lead: GET /v1/company-buyers (who can be picked) + GET/POST /v1/my-watch (their own list).
- Admin: GET /api/users (one row per person, role, account count), GET/POST /api/watch?lead_email= (any lead's
  list), POST /api/users/role (Тимлид / Байер).
- Buyer: every route answers 403 and the page drops the block.

The role is learnt from the hub itself (company-buyers: 403 = buyer; my-watch: 200 = team lead, 403 = admin), so a
role the admin changes is picked up on the next read. It is cached per key between a read and the writes after it;
any 403 from the hub drops the cache. Reads happen on the page's own events (open, tab visible, a stale-list 403
elsewhere): there are no timers here.
"""
from __future__ import annotations

import hashlib
from http.client import HTTPException
import json
import logging
import threading
from urllib.parse import quote

from src.web import user_accounts

log = logging.getLogger(__name__)

LIST_MAX_ROWS = 500          # the hub's WATCH_MAX_ROWS
EDITABLE_ROLES = ("team_lead", "buyer")
HUB_DOWN = "The hub is not answering, so the list is not shown. It loads again when the page opens or the tab comes back."
HUB_OLD = "The hub does not have this list yet (it needs an update). Nothing here can change until then."
SIGNED_OUT = "This computer is signed out of the hub. Sign in again to see and change the list."

#: Hub per-row codes (watch.js writeList) → the line shown on that row.
ROW_ERRORS = {
    "bad_email": "Not an email address.",
    "self": "A team lead cannot add themselves.",
    "unknown_user": "No such person in the hub.",
    "disabled": "Removed from the company.",
    "not_a_buyer": "Not a buyer or team lead.",
}

_role_lock = threading.Lock()
_roles: dict[str, str] = {}


def _transport():
    return user_accounts._urllib_http


def _key_id(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def forget_role() -> None:
    with _role_lock:
        _roles.clear()


def _remember(key: str, role: str) -> None:
    with _role_lock:
        _roles.clear()                      # one user per machine: an old key's role is never reused
        _roles[_key_id(key)] = role


def _cached(key: str) -> str:
    with _role_lock:
        return _roles.get(_key_id(key), "")


def _call(http, method: str, path: str, key: str, body: "dict | None" = None) -> tuple:
    """(status, data). status 0 = the hub did not answer. The key goes only into the Authorization header."""
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "acl-dashboard"}
    raw = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        raw = json.dumps(body).encode("utf-8")
    url = user_accounts.hub_url() + path      # a broken hub address is a bug to see, not «hub down»
    try:
        status, _h, data = http(method, url, headers, raw)
    except (OSError, HTTPException) as exc:   # no network, DNS, timeout, connection reset
        # str(exc) carries the reason (URLError, timeout); the key is only in a header, never in it.
        log.warning("My buyers: hub did not answer %s %s: %s", method, path.split("?")[0], exc)
        return 0, None
    if status >= 500 or status in (0, 404, 405):
        log.warning("My buyers: hub answered %s to %s %s.", status, method, path.split("?")[0])
    return status, data if isinstance(data, dict) else None


def _name(row: dict) -> str:
    return str(row.get("name") or "").strip() or str(row.get("email") or "").split("@")[0]


def _watch_rows(data: "dict | None") -> list[dict]:
    rows = (data or {}).get("buyers") or []
    return [{"email": str(r.get("email") or ""), "name": _name(r), "disabled": bool(r.get("disabled")),
             "manageable": bool(r.get("manageable", True))} for r in rows if isinstance(r, dict) and r.get("email")]


def _int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _down(status: int) -> tuple[int, dict]:
    if status in (404, 405):
        return 200, {"ok": False, "reason": "hub_old", "status": status, "message": HUB_OLD}
    return 200, {"ok": False, "reason": "hub_down", "status": status, "message": HUB_DOWN}


def _signed_out() -> tuple[int, dict]:
    return 200, {"ok": False, "reason": "signed_out", "message": SIGNED_OUT}


def _probe(http, key: str) -> tuple[str, "tuple[int, dict] | None", dict]:
    """(role, early answer or None, data). Reads company-buyers and, for a lead or admin, my-watch."""
    status, company = _call(http, "GET", "/v1/company-buyers", key)
    if status == 401:
        return "", _signed_out(), {}
    if status == 403:
        _remember(key, "buyer")
        return "buyer", (403, {"ok": False, "role": "buyer", "error": "forbidden"}), {}
    if status != 200 or company is None:
        return "", _down(status), {}
    status, watch = _call(http, "GET", "/v1/my-watch", key)
    if status == 200 and watch is not None:
        _remember(key, "team_lead")
        return "team_lead", None, {"company": company, "watch": watch}
    if status == 403:
        _remember(key, "admin")
        return "admin", None, {"company": company}
    if status == 401:
        return "", _signed_out(), {}
    return "", _down(status), {}


def _admin_state(http, key: str) -> tuple[int, dict]:
    status, data = _call(http, "GET", "/api/users", key)
    if status == 403:
        forget_role()
        return 403, {"ok": False, "error": "forbidden"}
    if status == 401:
        return _signed_out()
    if status != 200 or data is None:
        return _down(status)
    users = [u for u in data.get("users") or [] if isinstance(u, dict) and u.get("email")]
    names = {str(u["email"]): _name(u) for u in users}
    people = []
    for u in users:
        if u.get("disabled"):
            continue
        people.append({"email": str(u["email"]), "name": _name(u), "role": str(u.get("role") or ""),
                       "accounts": _int(u.get("active_accounts")), "watch": None, "watch_error": "",
                       "watched_by": []})
    by_email = {p["email"]: p for p in people}
    for p in people:
        if p["role"] != "team_lead":
            continue
        st, wd = _call(http, "GET", "/api/watch?lead_email=" + quote(p["email"], safe="@"), key)
        if st != 200 or wd is None:
            p["watch_error"] = "Could not read this list from the hub."
            continue
        p["watch"] = _watch_rows(wd)
        for w in p["watch"]:
            if w["email"] in by_email:
                by_email[w["email"]]["watched_by"].append(names.get(p["email"], p["email"]))
    for p in people:
        p["watched_by"].sort(key=str.casefold)
    people.sort(key=lambda p: (p["name"].casefold(), p["email"]))
    candidates = [{"email": p["email"], "name": p["name"]} for p in people if p["role"] in EDITABLE_ROLES]
    return 200, {"ok": True, "role": "admin", "people": people, "candidates": candidates}


def read_state(http=None) -> tuple[int, dict]:
    """What the block shows. 403 for a buyer; ok False with a reason when signed out or the hub is down."""
    http = http or _transport()
    key = user_accounts.load_key()
    if not key:
        return 200, {"ok": False, "reason": "signed_out"}
    role, early, data = _probe(http, key)
    if early:
        return early
    if role == "admin":
        return _admin_state(http, key)
    me = user_accounts._email_of(key)
    company = [{"email": str(r.get("email") or ""), "name": _name(r)}
               for r in (data["company"].get("buyers") or []) if isinstance(r, dict) and r.get("email")]
    company = [c for c in company if c["email"].lower() != me]
    return 200, {"ok": True, "role": "team_lead", "me": me, "company": company, "watch": _watch_rows(data["watch"])}


def _role_for_write(http, key: str) -> "tuple[str, tuple[int, dict] | None]":
    """(role, None) or ("", answer) when the hub could not tell: signed out → 401, down → 502 (never «forbidden»)."""
    role = _cached(key)
    if role:
        return role, None
    role, early, _data = _probe(http, key)
    if role:
        return role, None
    reason = (early or (200, {}))[1].get("reason")
    if reason == "signed_out":
        return "", (401, {"ok": False, "error": SIGNED_OUT})
    return "", (502, {"ok": False, "error": (early or (200, {}))[1].get("message") or HUB_DOWN})


def _email_list(value) -> "list[str] | None":
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    return [v.strip().lower() for v in value]


def _hub_failure(status: int, data: "dict | None") -> tuple[int, dict]:
    if status == 401:
        return 401, {"ok": False, "error": SIGNED_OUT}
    if status == 403:
        forget_role()
        return 403, {"ok": False, "error": str((data or {}).get("error") or "forbidden")}
    if status in (400, 404):
        return status, {"ok": False, "error": str((data or {}).get("error") or "refused")}
    return 502, {"ok": False, "error": "The hub did not save it (" + (f"status {status}" if status else "no answer")
                 + "). Nothing changed; try again."}


def write_watch(body, http=None) -> tuple[int, dict]:
    """{add, remove[, lead_email]} → the hub as is. A lead edits only their own list; the admin names the lead."""
    http = http or _transport()
    if not isinstance(body, dict) or set(body) - {"add", "remove", "lead_email"}:
        return 400, {"ok": False, "error": "bad body"}
    add, remove = _email_list(body.get("add")), _email_list(body.get("remove"))
    if add is None or remove is None:
        return 400, {"ok": False, "error": "add and remove must be lists of emails"}
    if not add and not remove:
        return 400, {"ok": False, "error": "nothing to save"}
    if len(add) + len(remove) > LIST_MAX_ROWS:
        return 400, {"ok": False, "error": "too many rows"}
    key = user_accounts.load_key()
    if not key:
        return 403, {"ok": False, "error": "not signed in to the hub"}
    role, early = _role_for_write(http, key)
    if early:
        return early
    lead = str(body.get("lead_email") or "").strip().lower()
    payload = {"add": add, "remove": remove}
    if role == "team_lead":
        if lead and lead != user_accounts._email_of(key):
            return 403, {"ok": False, "error": "forbidden"}
        status, data = _call(http, "POST", "/v1/my-watch", key, payload)
    elif role == "admin":
        if "@" not in lead:
            return 400, {"ok": False, "error": "lead_email required"}
        status, data = _call(http, "POST", "/api/watch?lead_email=" + quote(lead, safe="@"), key, payload)
    else:
        return 403, {"ok": False, "error": "forbidden"}
    if status != 200 or data is None:
        return _hub_failure(status, data)
    errors = [{"email": str(e.get("email") or ""), "error": str(e.get("error") or ""),
               "message": ROW_ERRORS.get(str(e.get("error") or ""), "The hub refused this row.")}
              for e in data.get("errors") or [] if isinstance(e, dict)]
    return 200, {"ok": True, "added": int(data.get("added") or 0), "removed": int(data.get("removed") or 0),
                 "errors": errors}


def set_role(body, http=None) -> tuple[int, dict]:
    """Admin only: {email, role} with role Тимлид (team_lead) or Байер (buyer)."""
    http = http or _transport()
    if not isinstance(body, dict):
        return 400, {"ok": False, "error": "bad body"}
    email = str(body.get("email") or "").strip().lower()
    role = body.get("role")
    if "@" not in email or role not in EDITABLE_ROLES:
        return 400, {"ok": False, "error": "email and role (team_lead or buyer) required"}
    key = user_accounts.load_key()
    if not key:
        return 403, {"ok": False, "error": "forbidden"}
    actor_role, early = _role_for_write(http, key)
    if early:
        return early
    if actor_role != "admin":
        return 403, {"ok": False, "error": "forbidden"}
    status, data = _call(http, "POST", "/api/users/role", key, {"email": email, "role": role})
    if status != 200:
        return _hub_failure(status, data)
    return 200, {"ok": True}
