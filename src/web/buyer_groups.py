"""ACL-3252 (T7 of ACL-3163): a team lead's watched buyers under each country on Home (variant 1, both layouts).

The page never talks to the hub and never sees the user key. These functions proxy T5's read routes
(deploy/acl-hub/src/team.js) with the key that user_accounts keeps in the machine's secret store:

- GET /v1/team/overview?from=&to= — the lead's watched buyers, their accounts by country and per-buyer counters.
- GET /v1/team/campaigns?user_email= — the latest run per (account, campaign) of one buyer; feeds a row's ▸.

Only a team lead gets groups. The role comes from the T8 probe (my_buyers: company-buyers 403 = buyer, my-watch
200 = team lead, 403 = admin) and is cached per key, so a buyer's Home never calls the overview. Nothing here writes
the local map: buyers' accounts live only in this answer. Reads happen on the page's own events (open, tab visible,
period change, a list change): there are no timers here.
"""
from __future__ import annotations

import re
from urllib.parse import quote, urlencode

from src.web import my_buyers, user_accounts

UNAVAILABLE = "Buyers' accounts unavailable."
NOT_ON_LIST = "No longer on your list."
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STATES = ("active", "issue", "dead", "new", "unknown")
BUYER_KEYS = ("email", "name", "initial", "color_key")
#: Open (POST /mlx-profile-open) needs the profile, its folder and the Multilogin instance.
TEXT_KEYS = ("account_name", "ad_account_id", "profile_id", "folder_id", "multilogin_instance", "state_reason",
             "snapshot_at")
COUNTER_KEYS = ("accounts", "active", "issue", "dead", "new", "unknown", "spend", "leads", "ftd")
TOTAL_KEYS = ("accounts", "active", "issue", "dead", "spend", "leads")
CAMPAIGN_KEYS = ("account_name", "campaign", "campaign_id", "outcome", "finished_at", "country", "daily_budget",
                 "n_ads")


def _unavailable(reason: str, status: int = 0, lead: bool = False) -> tuple[int, dict]:
    """ok False. `lead` says the caller is known to be a team lead: only then does the page show the quiet line;
    a buyer, a machine without a key and an unknown role (e.g. after a restart with the hub down) see today's Home."""
    if reason == "signed_out":
        return 200, {"ok": False, "reason": "signed_out", "lead": False}
    out = {"ok": False, "reason": reason, "message": UNAVAILABLE, "lead": bool(lead)}
    if status:
        out["status"] = status
    return 200, out


def _num(value) -> float:
    try:
        n = float(value or 0)
    except (TypeError, ValueError):
        return 0
    return int(n) if n == int(n) else round(n, 2)


def _str(value) -> "str | None":
    return None if value is None else str(value)


def _account(row) -> "dict | None":
    if not isinstance(row, dict) or not str(row.get("account_name") or "").strip():
        return None
    out = {k: _str(row.get(k)) for k in TEXT_KEYS}
    out["state"] = row.get("state") if row.get("state") in STATES else "unknown"
    for k in ("spend", "leads", "ftd"):
        out[k] = _num(row.get(k))
    return out


def _clean(data: dict) -> dict:
    """Only the fields the page draws; anything else the hub might add (proxy, tracking) never reaches the page."""
    buyers = [{k: _str(b.get(k)) or "" for k in BUYER_KEYS} for b in data.get("buyers") or []
              if isinstance(b, dict) and "@" in str(b.get("email") or "")]
    countries = {}
    for cc, block in (data.get("countries") or {}).items():
        if not isinstance(block, dict):
            continue
        groups = []
        for g in block.get("buyers") or []:
            if not isinstance(g, dict) or "@" not in str(g.get("buyer_email") or ""):
                continue
            rows = [a for a in map(_account, g.get("accounts") or []) if a]
            c = g.get("counters") if isinstance(g.get("counters"), dict) else {}
            groups.append({"buyer_email": str(g["buyer_email"]), "counters": {k: _num(c.get(k)) for k in COUNTER_KEYS},
                           "accounts": rows})
        t = block.get("totals") if isinstance(block.get("totals"), dict) else {}
        countries[str(cc)] = {"totals": {k: _num(t.get(k)) for k in TOTAL_KEYS}, "buyers": groups}
    rng = data.get("range") if isinstance(data.get("range"), dict) else {}
    return {"range": {"from": _str(rng.get("from")), "to": _str(rng.get("to"))}, "buyers": buyers,
            "countries": countries}


def _role(http, key: str) -> "tuple[str, tuple[int, dict] | None]":
    role = my_buyers._cached(key)
    if role:
        return role, None
    role, early, _data = my_buyers._probe(http, key)
    if early and role != "buyer":
        status, data = early
        return "", _unavailable(data.get("reason") or "hub_down", data.get("status") or 0, lead=False)
    return role, None


def read_overview(date_from: str, date_to: str, http=None) -> tuple[int, dict]:
    """What the buyer groups show. 200 with ok False when the hub cannot answer (Home keeps its own rows)."""
    date_from, date_to = (date_from or "").strip(), (date_to or "").strip()
    if bool(date_from) != bool(date_to) or any(d and not DAY_RE.match(d) for d in (date_from, date_to)) \
            or (date_from and date_from > date_to):
        return 400, {"ok": False, "error": "from and to are YYYY-MM-DD, together, from ≤ to"}
    http = http or my_buyers._transport()
    key = user_accounts.load_key()
    if not key:
        return _unavailable("signed_out")
    role, early = _role(http, key)
    if early:
        return early
    if role != "team_lead":
        return 200, {"ok": True, "groups": False, "role": role}
    path = "/v1/team/overview" + ("?" + urlencode({"from": date_from, "to": date_to}) if date_from else "")
    status, data = my_buyers._call(http, "GET", path, key)
    if status == 403:                       # no longer a team lead: the next read asks the hub again
        my_buyers.forget_role()
        return 200, {"ok": True, "groups": False, "role": ""}
    if status == 401:
        return _unavailable("signed_out")
    if status in (404, 405):
        return _unavailable("hub_old", status, lead=True)
    if status != 200 or data is None:
        return _unavailable("hub_down", status, lead=True)
    body = _clean(data)
    return 200, {"ok": True, "groups": bool(body["buyers"]), "role": "team_lead",
                 "me": user_accounts._email_of(key), **body}


def read_campaigns(user_email: str, http=None) -> tuple[int, dict]:
    """One buyer's published campaigns (T5). 403 not_on_your_list passes through, so the page re-reads the list."""
    email = (user_email or "").strip().lower()
    if "@" not in email:
        return 400, {"ok": False, "error": "user_email required"}
    http = http or my_buyers._transport()
    key = user_accounts.load_key()
    if not key:
        return 401, {"ok": False, "error": "signed_out", "message": my_buyers.SIGNED_OUT}
    status, data = my_buyers._call(http, "GET", "/v1/team/campaigns?user_email=" + quote(email, safe="@"), key)
    if status == 403:
        return 403, {"ok": False, "error": "not_on_your_list", "message": NOT_ON_LIST}
    if status == 401:
        return 401, {"ok": False, "error": "signed_out", "message": my_buyers.SIGNED_OUT}
    if status != 200 or data is None:
        return 502, {"ok": False, "error": "hub_down", "message": "Campaigns could not be read from the hub."}
    rows = [{k: r.get(k) for k in CAMPAIGN_KEYS} for r in data.get("campaigns") or [] if isinstance(r, dict)]
    return 200, {"ok": True, "user_email": email, "truncated": bool(data.get("truncated")), "campaigns": rows}
