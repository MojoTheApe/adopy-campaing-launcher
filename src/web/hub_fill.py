"""ACL-3603: connection fields this computer knows and the Hub row of the same person does not have.

Runs before the Hub list is merged into the map, through the existing `POST /v1/my-accounts/binding`. Only fields that
are empty in the Hub are sent. ACL-3639: a folder and a slot nobody has filled are read from the profile's data
on this computer. A row whose profile or ad account differs from the Hub is another connection: nothing of
it is sent. The Hub writes a shared account for everybody at once, so a value a visible colleague already has differently
is not sent either; for a colleague this person cannot see, the Hub itself refuses.
"""
from __future__ import annotations

import csv
import json
import logging
import os
from pathlib import Path

from config import signed_in
from src.web import account_move, mlx_slots, user_accounts as ua

log = logging.getLogger(__name__)

STATE_FILE = "hub_fill.json"
#: One connection: these fields belong together and are common to everybody who has the account.
SHARED = ("profile_id", "folder_id", "multilogin_instance", "ad_account_id")
LABELS = {"profile_id": "Multilogin profile", "folder_id": "Multilogin folder", "multilogin_instance": "Multilogin slot",
          "ad_account_id": "ad account", "page_id": "page", "page_name": "page name", "country": "country"}


def _same(field: str, a: object, b: object) -> bool:
    a, b = ua._ident(field, a), ua._ident(field, b)
    return a == b if field == "page_id" else a.casefold() == b.casefold()


def _map_path() -> Path:
    from config.paths import get_ad_account_map_path

    return Path(get_ad_account_map_path())


def _stamp() -> list:
    try:
        st = os.stat(_map_path())
        return [st.st_mtime_ns, st.st_size]
    except OSError:
        return []


def map_changed() -> bool:
    """The map was written after the last comparison, or a profile that lacked data now has it (ACL-3639), so an
    unchanged Hub list has to be compared again."""
    state = ua._load_json(ua._own(STATE_FILE))
    return state.get("map") != _stamp() or any(
        list(mlx_slots.profile_binding(p, current=True)) != seen for p, seen in (state.get("unfinished") or {}).items())


def remember_map() -> None:
    state = ua._load_json(ua._own(STATE_FILE))
    if state.get("map") != _stamp():
        _save({**state, "map": _stamp()})


def _save(state: dict) -> None:
    from config.paths import _atomic_write

    _atomic_write(ua._own(STATE_FILE), json.dumps(state, ensure_ascii=False).encode("utf-8"))


def _pairs(accounts: list) -> list[tuple[dict, dict]]:
    """(row here, active row in the Hub) of the same account; an unclear pair is left out."""
    try:
        with open(_map_path(), encoding="utf-8-sig", newline="") as f:
            rows = [r for r in csv.DictReader(f) if (r.get("account_name") or "").strip()]
    except OSError:
        rows = []
    hub = {str(a.get("account_name") or "").strip(): a for a in accounts
           if isinstance(a, dict) and str(a.get("account_name") or "").strip() and not a.get("removed_at")}
    found: dict[str, list[dict]] = {}
    for row in rows:
        if name := ua.hub_name(hub, row["account_name"]):
            found.setdefault(name, []).append(row)
    out = []
    for name, here in found.items():
        own = [r for r in here if ua._name_key(r["account_name"]) == ua._name_key(name)] or here
        if len(own) == 1:
            out.append((own[0], hub[name]))
    # ACL-3639: a Hub row this computer has no map row for yet can still be completed from its profile.
    return out + [({"account_name": name}, row) for name, row in hub.items() if name not in found]


def _from_profile(here: dict, there: dict, fields: dict) -> bool:
    """Add the folder and slot that are empty here and in the Hub. False - the Hub row stays without one of them."""
    profile = there["profile_id"] or here["profile_id"]
    if not profile or (there["folder_id"] and there["multilogin_instance"]):
        return True
    folder, slot = mlx_slots.profile_binding(profile, current=True)
    filled = there["multilogin_instance"] or here["multilogin_instance"]
    if slot and filled and not _same("multilogin_instance", slot, filled):
        # The filled slot contradicts the profile data: nothing is replaced, and nothing makes the row usable.
        if not there["multilogin_instance"]:
            fields.pop("multilogin_instance", None)
        if not there["folder_id"]:
            fields.pop("folder_id", None)
        return False
    if slot and not filled:
        fields["multilogin_instance"] = slot
    # The Hub reads an empty slot as A, so a folder never goes alone: without a slot the row must stay not ready.
    if folder and not there["folder_id"] and not here["folder_id"] and (filled or slot):
        fields["folder_id"] = folder
    return bool((there["folder_id"] or fields.get("folder_id"))
                and (there["multilogin_instance"] or fields.get("multilogin_instance")))


def run(http: ua.Http, key: str, accounts: list, *, report: bool = False) -> bool:
    """Send what the Hub lacks. False - some of it still has to be sent. `report` - tell the person about differences."""
    email = ua._email_of(key)
    mark = next(ua._order)      # ACL-3733: before the map and the queue are read
    state = ua._load_json(ua._own(STATE_FILE))
    settled = {k: v for k, v in (state.get("settled") or {}).items() if isinstance(v, dict)}
    listed = [str(a.get("account_name") or "").strip() for a in accounts
              if isinstance(a, dict) and not a.get("removed_at")]
    # ACL-3720: a waiting change and a settled value belong to one spelling, never to a twin.
    waiting = {ua._exact(ua.listed_as(listed, r["account_name"].strip()) or "") for r in ua.load_pending(email)}
    email_id, aside = signed_in.person_id(email), []
    notes, todo, before = [], [], json.dumps(settled, sort_keys=True)
    unfinished: dict[str, list[str]] = {}
    for row, hub in _pairs(accounts):
        name = ua._exact(row["account_name"])
        if ua._exact(hub.get("account_name")) in waiting:
            continue                             # its own change is in the queue
        here = {f: str(row.get(f) or "").strip() for f in ua.SERVER_FIELDS}
        there = {f: str(hub.get(f) or "").strip() for f in ua.SERVER_FIELDS}
        differ = [f for f in ua.SERVER_FIELDS if here[f] and there[f] and not _same(f, here[f], there[f])]
        fields = {f: here[f] for f in ua.SERVER_FIELDS if here[f] and not there[f]}
        if not here["profile_id"]:
            fields.pop("folder_id", None)        # a slot or a folder says nothing without its profile
            fields.pop("multilogin_instance", None)
        if not any(f in SHARED for f in differ) and not _from_profile(here, there, fields):
            profile = there["profile_id"] or here["profile_id"]
            unfinished[profile] = list(mlx_slots.profile_binding(profile, current=True))
        known = settled.get(name) or settled.get(ua._name_key(name)) or {}      # the key of the previous version
        fields = {f: v for f, v in fields.items() if known.get(f) != v}
        if report and differ:
            notes.append({"account_name": row["account_name"], "reason": "differs", "error": "; ".join(
                f"{LABELS[f]}: {here[f]} here, {there[f]} in the hub" for f in differ)})
            aside.append({"person": email_id, "reason": "differs", "row": row})
        if any(f in SHARED for f in differ):
            if fields:                           # values of another connection: never sent for this one
                settled[name] = {**settled.get(name, {}), **fields}
            continue
        if fields:
            todo.append((row, str(hub["account_name"]).strip(), fields))
    if aside:
        account_move.set_aside(aside)            # the Hub value replaces these in the map
    complete = _send(http, key, email, todo, settled, notes, mark) if todo else True
    ua.add_notes(email, notes)
    if json.dumps(settled, sort_keys=True) != before or (state.get("unfinished") or {}) != unfinished:
        _save({**state, "settled": settled, "unfinished": unfinished})
    return complete


def _send(http: ua.Http, key: str, email: str, todo: list, settled: dict, notes: list, mark: int) -> bool:
    others = _colleagues(http, key, email)
    if others is None:
        return False
    complete = True
    for row, hub_name, fields in todo:
        name = ua._exact(row["account_name"])
        theirs = [o for o in others if ua.hub_name([str(o.get("account_name") or "")], hub_name)]
        differ = [f for f in SHARED if fields.get(f) and any(
            str(o.get(f) or "").strip() and not _same(f, o[f], fields[f]) for o in theirs)]
        if differ:
            kept = {f: v for f, v in fields.items() if f in SHARED}
            settled[name] = {**settled.get(name, {}), **kept}
            fields = {f: v for f, v in fields.items() if f not in SHARED}
            notes.append({"account_name": row["account_name"], "reason": "not_filled", "error":
                          "another person has it with a different " + ", ".join(LABELS[f] for f in differ)})
        parts = [fields] if fields else []
        while parts:
            part = parts.pop(0)
            answer = ua.edit_in_hub({"account_name": hub_name, **part}, http, mark=mark)
            if answer["status"] == "ok":
                continue
            if answer["status"] != "refused":    # no answer, or the row changed at the same moment
                complete = False
                break
            if len(part) > 1 and part is fields:  # one unreadable value refuses all: the connection, then the rest
                shared = {f: v for f, v in part.items() if f in SHARED and f != "ad_account_id"}
                parts = [p for p in (shared, *({f: v} for f, v in part.items() if f not in shared)) if p]
                if len(parts) > 1:
                    continue
                parts = []
            settled[name] = {**settled.get(name, {}), **part}
            notes.append({"account_name": row["account_name"], "reason": "not_filled", "error":
                          f"{', '.join(LABELS[f] for f in part)}: {answer.get('error') or 'refused'}"})
    return complete


def _colleagues(http: ua.Http, key: str, email: str) -> "list[dict] | None":
    """Accounts of the other people this person can change (a team lead, an admin); None - the Hub did not say."""
    try:
        status, _h, data = http("GET", ua.hub_url() + "/v1/operational-scope",
                                {"Authorization": f"Bearer {key}", "User-Agent": "acl-dashboard"}, None)
    except Exception:  # noqa: BLE001 - no network: the next sync sends it
        return None
    rows = data.get("accounts") if status == 200 and isinstance(data, dict) else None
    if not isinstance(rows, list):
        log.info("Hub fill: the scope is not available (HTTP %s); missing fields wait.", status)
        return None
    return [r for r in rows if isinstance(r, dict) and str(r.get("user_email") or "").lower() != email]
