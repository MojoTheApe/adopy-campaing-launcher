"""Role-scoped BI reporting. This view never reads or writes an operational account map."""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from config.paths import get_local_config_dir
from src.analysis_agent import bi_stats, connection_settings
from src.web import my_buyers, user_accounts, web_child

MAP_FILE = "buyer_feed_bi_map.json"
MAX_DAYS = 31
FEED_ROLES = {"admin", "team_lead"}


def _codes() -> dict[str, str]:
    from src.analysis_agent import web_bi_mapping
    central = web_bi_mapping.load()
    if central is not None:
        return central.emails
    shared = os.environ.get("ACL_SHARED_ENV", "").strip() if web_child.is_web_child() else ""
    folder = Path(shared).parent if shared else Path(get_local_config_dir())
    try:
        rows = json.loads((folder / MAP_FILE).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(rows, dict):
        raise ValueError("Expected a BI buyer map object")
    entries = [(email.strip().lower(), str(code).strip()) for email, code in rows.items()
               if "@" in email and re.fullmatch(r"[0-9]{1,8}", str(code).strip())]
    emails = Counter(email for email, _ in entries)
    codes = Counter(code for _, code in entries)
    return {email: code for email, code in entries if emails[email] == 1 and codes[code] == 1}


def _period(start: str, end: str) -> tuple[date, date]:
    if not start and not end:
        end_date = date.today()
        return end_date - timedelta(days=6), end_date
    if not all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) for day in (start, end)):
        raise ValueError("Use two dates in YYYY-MM-DD format.")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if not 0 <= (last - first).days < MAX_DAYS:
        raise ValueError("Choose a period of up to 31 days.")
    return first, last


def _identity():
    key = user_accounts.load_key()
    email = user_accounts._email_of(key)
    if not email:
        return "", ""
    # The child guard has already authenticated the request and checked the workspace.
    # On desktop do not accept a retained Hub key after Google sign-out or account change.
    current = web_child.web_user() or connection_settings._fetch_email().strip().lower()
    return (email, key) if current == email else ("", "")


def _web_scope(http, key: str) -> tuple[str, list[dict], int]:
    status, data = my_buyers._call(http, "GET", "/v1/teams", key)
    if status != 200 or not isinstance(data, dict):
        return "", [], 401 if status == 401 else 503
    email = web_child.web_user()
    roster = data.get("users")
    if not isinstance(roster, list) or not isinstance(data.get("teams"), list):
        return "", [], 503
    actor = next((user for user in roster if isinstance(user, dict) and user.get("email") == email), None)
    if actor is None or actor.get("active") is not True or actor.get("role") not in {"admin", "team_lead", "buyer"}:
        return "", [], 401
    role = actor["role"]
    if role == "admin":
        return role, [user for user in roster if isinstance(user, dict) and user.get("active") is True], 200
    if role == "buyer":
        return role, [], 200
    people = []
    for team in data["teams"]:
        if not isinstance(team, dict) or team.get("archived_at") or not isinstance(team.get("members"), list):
            continue
        members = [member for member in team["members"] if isinstance(member, dict) and member.get("active") is True]
        if any(member.get("email") == email and member.get("team_role") == "lead" for member in members):
            people.extend({**member, "manageable": True} for member in members if member.get("role") in {"buyer", "team_lead"})
    return role, people, 200


def _scope(key: str) -> tuple[str, list[dict], int]:
    http = my_buyers._transport()
    # Web First reporting follows explicit Hub membership even when its BI
    # map is missing. The legacy watch-list remains a Desktop contract.
    if web_child.is_web_child():
        return _web_scope(http, key)
    status, data = my_buyers._call(http, "GET", "/v1/my-watch", key)
    if status == 200 and data is not None:
        return "team_lead", data.get("buyers") or [], 200
    if status != 403:
        return "", [], 401 if status == 401 else 503
    # A 403 on my-watch proves neither administrator status nor all-buyer access.
    status, data = my_buyers._call(http, "GET", "/api/users", key)
    if status == 200 and data is not None:
        return "admin", data.get("users") or [], 200
    if status == 403:
        return "buyer", [], 200
    return "", [], 401 if status == 401 else 503


def _audience(email: str, role: str, people: list[dict]) -> list[dict]:
    rows = {}
    for person in people:
        if not isinstance(person, dict):
            continue
        target = str(person.get("email") or "").strip().lower()
        if "@" not in target or person.get("disabled"):
            continue
        if role == "admin" and person.get("role") not in {"buyer", "team_lead"}:
            continue
        if role == "team_lead" and (target == email or person.get("manageable") is not True):
            continue
        rows[target] = {"email": target, "name": str(person.get("name") or target)}
    return sorted(rows.values(), key=lambda person: (person["name"].casefold(), person["email"]))


def read(buyer: str, start: str, end: str, *, identity_only: bool = False) -> tuple[int, dict]:
    email, key = _identity()
    sign_in = {"google_connections": not web_child.is_web_child()}
    if not key:
        return 401, {**sign_in, "error": "signed_out"}
    # Always ask Hub for the current role and watch list before any BI read.
    role, people, status = _scope(key)
    if status != 200:
        return status, {**sign_in, "error": "signed_out" if status == 401 else "identity_unavailable"}
    identity = {"email": email, "role": role}
    buyer = buyer.strip().lower()
    if role not in FEED_ROLES:
        return (403, {"error": "out_of_scope"}) if buyer else (200, {**sign_in, "identity": identity})

    buyers = _audience(email, role, people)
    selected = [person for person in buyers if not buyer or person["email"] == buyer]
    if buyer and not selected:
        return 403, {"error": "out_of_scope"}
    if identity_only:
        return 200, {**sign_in, "identity": identity}
    try:
        first, last = _period(start, end)
    except ValueError as exc:
        return 400, {"error": "invalid_period", "message": str(exc)}

    result = {**sign_in, "identity": identity, "buyers": buyers, "from": first.isoformat(), "to": last.isoformat()}
    try:
        mapping = _codes()
        codes = {mapping[person["email"]] for person in selected if person["email"] in mapping}
        by_code = bi_stats.read_feed(sorted(codes), first, last) if codes else {}
    except (OSError, ValueError, bi_stats.FeedUnavailable):
        return 503, {**result, "error": "bi_unavailable"}
    result["groups"] = [{**person, "mapped": person["email"] in mapping,
                         "accounts": by_code.get(mapping.get(person["email"]), [])} for person in selected]
    return 200, result
