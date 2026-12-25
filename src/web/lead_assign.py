"""ACL-3251 (T4 of ACL-3163): a team lead adds, removes and transfers accounts for the buyers he watches.

The owner's «Assign accounts to…» block (ACL-2900) needs the hub owner key and is left as it is. This module is
the same work for a machine without that key: it uses the person's own user key (from the secret store, see
user_accounts), and the hub decides with canManage (ACL-3242) what that person may touch. On a machine with the
owner key the same routes use the owner key, so the admin table's «Open» works there too.

- team lead: targets = himself + the active buyers on his list (GET /v1/my-watch);
- admin (user key) or the owner key: targets = every active person (GET /api/users);
- buyer: every route answers 403 and the page drops the block.

The page never sees a key: it talks to /api/lead-assign/*, and these functions talk to the hub. Like T8, the role
is learnt from the hub on each state read (my-watch 200 = lead, 403 then /api/users 200 = admin, 403 = buyer).
"""
from __future__ import annotations

import json
import logging
from http.client import HTTPException
from typing import Callable
from urllib.parse import quote

from src.web import user_accounts, user_assign, web_child

log = logging.getLogger(__name__)

HUB_DOWN = "The hub is not answering. Try again in a moment."
SIGNED_OUT = "This computer is signed out of the hub. Sign in again to change accounts."
OWNER_REFUSED = "The hub refused the owner key. Check ACL_HUB_OWNER_KEY on this computer."
TAKEN_RACE = "The hub refused these accounts again: someone changed them just now. Check and send again."
FORBIDDEN = "Only a team lead or an admin can change other people's accounts."

#: (method, url, headers, body) -> (status, headers, data); the same shape as user_accounts._urllib_http.
Http = Callable[[str, str, dict, "bytes | None"], tuple]


def _transport() -> Http:
    return user_accounts._urllib_http


def credentials() -> tuple[str, str]:
    """(key, mode): the owner key wins ("owner"), else this machine's user key ("user"), else ("", "")."""
    owner = user_assign.owner_key()
    if owner:
        return owner, "owner"
    key = user_accounts.load_key()
    return (key, "user") if key else ("", "")


def _call(http: Http, method: str, path: str, key: str, body: "dict | None" = None) -> tuple:
    """(status, data). status 0 = the hub did not answer. The key goes only into the Authorization header."""
    headers = {"Authorization": f"Bearer {key}", "User-Agent": user_assign.USER_AGENT}
    raw = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    try:
        status, _h, data = http(method, user_accounts.hub_url() + path, headers, raw)
    except (OSError, HTTPException) as exc:   # no network, DNS, timeout, reset; the key is never in exc
        log.warning("Lead assign: hub did not answer %s %s: %s", method, path.split("?")[0], exc)
        return 0, None
    if status >= 500 or status in (0, 404, 405):
        log.warning("Lead assign: hub answered %s to %s %s.", status, method, path.split("?")[0])
    return status, data if isinstance(data, dict) else None


def _name(row: dict) -> str:
    return str(row.get("name") or "").strip() or str(row.get("email") or "").split("@")[0]


def _fail(reason: str, message: str, status: int = 200, **extra) -> tuple[int, dict]:
    return status, {"ok": False, "reason": reason, "message": message, **extra}


def _hub_problem(status: int, data: "dict | None", who: str = "") -> tuple[int, dict]:
    """Common hub refusals → an answer for the page. 403 not_on_your_list keeps its own reason (the page re-reads)."""
    err = str((data or {}).get("error") or "")
    if status == 401:
        return _fail("signed_out", OWNER_REFUSED if credentials()[1] == "owner" else SIGNED_OUT)
    if status == 403 and err == "not_on_your_list":
        return _fail("not_on_your_list", f"{who or 'This buyer'} is no longer on your list.")
    if status == 403:
        return _fail("forbidden", FORBIDDEN, 403)
    if status == 0 or status >= 500:
        return _fail("hub_down", HUB_DOWN)
    return _fail("hub_error", f"The hub answered HTTP {status}" + (f": {err}" if err else "."))


def _targets(http: Http, key: str, mode: str) -> tuple[str, str, "list[dict] | None", "tuple[int, dict] | None"]:
    """(role, me, targets, early answer). Targets: [{email, name, self?}] the caller may assign to."""
    if mode == "user":
        status, watch = _call(http, "GET", "/v1/my-watch", key)
        if status == 200 and watch is not None:
            me = user_accounts._email_of(key)
            rows = [r for r in watch.get("buyers") or [] if isinstance(r, dict) and r.get("email")]
            out = [{"email": me, "name": "Me", "self": True}] if me else []
            out += [{"email": str(r["email"]), "name": _name(r)} for r in rows
                    if not r.get("disabled") and r.get("manageable", True) and str(r["email"]) != me]
            return "team_lead", me, out, None
        if status not in (403, 404, 405):      # 404/405: a hub without lead lists yet — an admin still works
            return "", "", None, _hub_problem(status, watch)
    status, data = _call(http, "GET", "/api/users", key)
    if status == 403:
        return "buyer", "", None, _fail("forbidden", FORBIDDEN, 403, role="buyer")
    if status != 200 or data is None:
        return "", "", None, _hub_problem(status, data)
    users = [u for u in data.get("users") or [] if isinstance(u, dict) and u.get("email") and not u.get("disabled")]
    me = user_accounts._email_of(key) if mode == "user" else ""
    out = [{"email": str(u["email"]), "name": _name(u), **({"self": True} if str(u["email"]) == me else {})}
           for u in users]
    out.sort(key=lambda t: (not t.get("self"), t["name"].casefold(), t["email"]))
    return "admin", me, out, None


def read_state(http: "Http | None" = None) -> tuple[int, dict]:
    key, mode = credentials()
    if not key:
        return _fail("signed_out", SIGNED_OUT)
    role, me, targets, early = _targets(http or _transport(), key, mode)
    if early is not None:
        return early
    return 200, {"ok": True, "role": role, "me": me, "owner": mode == "owner", "targets": targets}


def _email(value) -> str:
    return user_assign.clean_email(str(value or ""))


def read_accounts(email: str, http: "Http | None" = None) -> tuple[int, dict]:
    """Active hub accounts of one person; the hub refuses people the caller cannot manage."""
    email = _email(email)
    if not email:
        return _fail("bad_request", "No person is selected.", 400)
    key, _mode = credentials()
    if not key:
        return _fail("signed_out", SIGNED_OUT)
    status, data = _call(http or _transport(), "GET", "/api/assignments?user_email=" + quote(email, safe="@"), key)
    if status == 404 and str((data or {}).get("error") or "") == "unknown user":
        return _fail("unknown_user", f"{email} is not on the hub yet.")
    if status != 200 or data is None:
        return _hub_problem(status, data, email)
    accounts = [{"account_name": str(a.get("account_name") or ""), "country": str(a.get("country") or ""),
                 "ad_account_id": str(a.get("ad_account_id") or "")}
                for a in data.get("accounts") or [] if isinstance(a, dict) and a.get("account_name")
                and not a.get("removed_at")]
    return 200, {"ok": True, "user_email": email, "name": str(data.get("name") or ""), "accounts": accounts}


# ── lines → rows, with the country prefill of acl:assign-open ─────────────────

def _own_code(line: str) -> bool:
    """True when the line carries its own country («name, PE»); such a line keeps its code."""
    add = user_assign.parse_add_line(line)
    return bool(add and add.get("code"))


def _prefill_code(country: str) -> str:
    """A 2-letter code for the prefill, from a code or a country name ("" when unknown)."""
    value = (country or "").strip()
    if len(value) == 2 and value.isalpha():
        return value.upper()
    from src.analysis_agent.country_names import COUNTRY_CODES

    return str(COUNTRY_CODES.get(value.lower()) or "").upper()


def resolve(text: str, country: str, resolver: Callable[[str], list[dict]]) -> list[dict]:
    """Resolve pasted lines (resolver = the dashboard's own map lookup). With a country prefill, a line without its own
    country gets that country: a found account is sent with it, and a name not in the map becomes «name, CODE»."""
    results = resolver(text)
    country = (country or "").strip()
    if not country:
        return results
    code = _prefill_code(country)
    if len(country) == 2 and code:   # a code from the event → the country's name, as the map writes countries
        country = user_assign.country_name_for(code, {}) or country
    redo = []
    for r in results:
        line = str(r.get("input") or "")
        if _own_code(line):
            # «name, CL» keeps its own country, also for an account the map already has (the map's country loses).
            own = user_assign.country_name_for(user_assign.parse_add_line(line)["code"].upper(), {})
            if r.get("state") == "found" and r.get("row") and own:
                r["row"]["country"] = own
                r["country"] = own
            continue
        if r.get("state") == "found" and r.get("row"):
            r["row"]["country"] = country
            r["country"] = country
        elif r.get("state") == "not_found" and code and "," not in line and "\t" not in line \
                and not user_assign.looks_like_id(line):
            redo.append(r)
    if redo:
        again = resolver("\n".join(f"{r['input']}, {code}" for r in redo))
        for r, new in zip(redo, again):
            if new.get("state") == "add":
                new["input"] = r["input"]
                r.clear()
                r.update(new)
    return results


def _holder_email(now_at: str, targets: list[dict]) -> str:
    """The email behind a hub `now_at` (a name, or an email when the name is empty), only if it is unambiguous."""
    now_at = (now_at or "").strip()
    if not now_at:
        return ""
    hits = [t["email"] for t in targets if t["email"] == now_at.lower() or t["name"].casefold() == now_at.casefold()]
    return hits[0] if len(hits) == 1 else ""


def send(body: dict, resolver: Callable[[str], list[dict]], http: "Http | None" = None) -> tuple[int, dict]:
    """Assign the pasted lines to `target`. An account active at someone else (hub 409 taken) stays on its row as
    «at <name>» (with the holder's email when the caller may move it) and the free rows are sent on their own."""
    target = _email(body.get("target"))
    if not target:
        return _fail("bad_request", "No person is selected.", 400)
    key, mode = credentials()
    if not key:
        return _fail("signed_out", SIGNED_OUT)
    http = http or _transport()
    results = resolve(str(body.get("text") or ""), str(body.get("country") or ""), resolver)
    pending = [r for r in results if r.get("state") in ("found", "add") and r.get("row")]
    if not pending:
        return 200, {"ok": False, "reason": "nothing", "message": "Nothing to assign: no line matched an account.",
                     "results": results}
    targets: "list[dict] | None" = None
    sent: list[str] = []
    for attempt in (1, 2):
        status, data = _call(http, "POST", "/api/assignments", key,
                             {"user_email": target, "rows": [r["row"] for r in pending],
                              **({"share": True} if web_child.is_web_child() else {})})
        if status == 200:
            for r in pending:
                r["sent"] = True
                sent.append(r["row"]["account_name"])
            break
        if status != 409 or (data or {}).get("error") != "taken":
            code, answer = _hub_problem(status, data, target)
            return code, {**answer, "results": results, "assigned": sent,
                          "changed": [target] if sent else []}
        if targets is None:
            _r, _m, targets, _e = _targets(http, key, mode)
            targets = targets or []
        listed = [t for t in (data or {}).get("taken") or [] if isinstance(t, dict)]
        if not listed and (data or {}).get("account_name"):          # an older reply: only the first account
            listed = [{"account_name": data["account_name"], "now_at": data.get("now_at")}]
        taken = {str(t.get("account_name") or "").casefold(): t for t in listed}
        for r in pending:
            hit = taken.get(r["row"]["account_name"].casefold())
            if hit is None:
                continue
            now_at = str(hit.get("now_at") or "")
            holder = _holder_email(now_at, targets)
            r.update(state="taken", now_at=now_at, from_email=holder)
        before = len(pending)
        pending = [r for r in pending if r.get("state") != "taken"]
        if not pending:
            break
        if attempt == 2 or len(pending) == before:
            # Refused again (a race), or the reply named none of our rows: say so, never «Assigned 0» as a success.
            return 200, {"ok": False, "reason": "taken_race", "message": TAKEN_RACE, "results": results,
                         "assigned": sent, "changed": [target] if sent else []}
    return 200, {"ok": True, "results": results, "assigned": sent, "user_email": target,
                 "changed": [target] if sent else []}


def remove(body: dict, http: "Http | None" = None) -> tuple[int, dict]:
    email = _email(body.get("user_email"))
    names = [str(n).strip() for n in body.get("account_names") or [] if str(n).strip()]
    if not email or not names:
        return _fail("bad_request", "A person and at least one account name are required.", 400)
    key, _mode = credentials()
    if not key:
        return _fail("signed_out", SIGNED_OUT)
    status, data = _call(http or _transport(), "POST", "/api/assignments/remove", key,
                         {"user_email": email, "account_names": names})
    if status != 200:
        return _hub_problem(status, data, email)
    return 200, {"ok": True, "removed": names, "changed": [email]}


def transfer(body: dict, http: "Http | None" = None) -> tuple[int, dict]:
    """One hub call (T9). 409 moved → «already moved to <name>», nothing else changes."""
    name = str(body.get("account_name") or "").strip()
    src, dst = _email(body.get("from_email")), _email(body.get("to_email"))
    if not name or not src or not dst or src == dst:
        return _fail("bad_request", "An account, its current owner and a different new owner are required.", 400)
    key, _mode = credentials()
    if not key:
        return _fail("signed_out", SIGNED_OUT)
    status, data = _call(http or _transport(), "POST", "/api/assignments/transfer", key,
                         {"account_name": name, "from_email": src, "to_email": dst})
    if status == 200:
        return 200, {"ok": True, "account_name": str((data or {}).get("account_name") or name),
                     "changed": [src, dst]}
    if status == 409 and (data or {}).get("error") == "moved":
        now_at = str((data or {}).get("now_at") or "")
        where = f"already moved to {now_at}" if now_at else "already moved to another buyer"
        return _fail("moved", f"{name}: {where}.", now_at=now_at, account_name=name)
    return _hub_problem(status, data, f"{src} or {dst}")
