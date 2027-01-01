"""ACL-3556: teams and buyers for the company traffic filter.

``read()`` -> ``{"available": bool, "teams": [{id, name}], "buyers": [{name, team_ids}]}``.

The hub answers with ``match`` = sha256("acl-company-teams:" + email) instead of an
email. The statistics name a buyer through the web BI mapping (email -> CM_ID ->
label), and the hub name can differ or be empty, so the label is picked here; the
``match`` value stays in this process. A buyer the mapping does not know keeps the
hub name. ``available`` False (old or silent hub, signed out, unusable mapping)
means "teams are not available", never "the company is empty".

ACL-3633: ``read_accounts()`` -> ``{"available": bool, "accounts": [{buyer, account, country, mapped}],
"mapped_names": [name]}``, the accounts assigned to the buyers in the hub, with buyers named by the same rules.
``mapped`` False = the mapping does not know this buyer, ``buyer`` is the hub name. ``mapped_names`` are the
statistics names that belong to a known person.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time

from src.analysis_agent import cm_map
from src.web import buyer_feed, my_buyers, user_accounts

log = logging.getLogger(__name__)

CACHE_S = 60.0
_lock = threading.Lock()
_cached: "dict[str, tuple[str, float, dict | None]]" = {}   # path -> (key id, until, hub answer or None)


def forget() -> None:
    with _lock:
        _cached.clear()


def _match(email: str) -> str:
    return hashlib.sha256(f"acl-company-teams:{email.lower()}".encode("utf-8")).hexdigest()


def _fetch(http, key: str, path: str, lists: tuple) -> "dict | None":
    status, data = my_buyers._call(http, "GET", path, key)
    if status != 200 or not isinstance(data, dict) or not all(isinstance(data.get(n), list) for n in lists):
        return None
    return data


def _hub_answer(http, key: str, path: str, lists: tuple) -> "dict | None":
    """The hub answer for this session, kept for CACHE_S; a failure is kept too."""
    key_id = hashlib.sha256(key.encode("utf-8")).hexdigest()
    with _lock:
        kept = _cached.get(path)
        if kept and kept[0] == key_id and time.monotonic() < kept[1]:
            return kept[2]
    data = _fetch(http, key, path, lists)
    with _lock:
        _cached[path] = (key_id, time.monotonic() + CACHE_S, data)
    return data


def _statistics_names() -> dict[str, str]:
    """Hub match value -> the name the statistics use for that buyer."""
    names = cm_map.load_cm_map()
    return {_match(email): names[code] for email, code in buyer_feed._codes().items() if code in names}


def _claimed(labels: dict[str, str]) -> set[str]:
    return {label.casefold() for label in labels.values()}


def _buyer_name(row: dict, labels: dict[str, str], claimed: set[str]) -> str:
    """The statistics name of a hub row, else its hub name; "" = the row cannot be named."""
    name = labels.get(row.get("match"), "")
    if not name:
        name = str(row.get("name") or "").strip()
        # Another buyer's statistics name must not pull that buyer's traffic here.
        if name.casefold() in claimed:
            return ""
    return name


def _result(data: dict, labels: dict[str, str]) -> dict:
    claimed = _claimed(labels)
    teams = [{"id": str(t["id"]), "name": str(t.get("name") or "")}
             for t in data["teams"] if isinstance(t, dict) and t.get("id")]
    buyers = []
    for row in data["buyers"]:
        if not isinstance(row, dict):
            continue
        name = _buyer_name(row, labels, claimed)
        if name:
            buyers.append({"name": name, "team_ids": [str(t) for t in row.get("team_ids") or []]})
    buyers.sort(key=lambda b: b["name"].casefold())
    return {"available": True, "teams": teams, "buyers": buyers}


def _accounts_result(data: dict, labels: dict[str, str]) -> dict:
    claimed = _claimed(labels)
    accounts = []
    for row in data["accounts"]:
        if not isinstance(row, dict):
            continue
        buyer = _buyer_name(row, labels, claimed)
        account = str(row.get("account") or "").strip()
        if buyer and account and "@" not in account:
            accounts.append({"buyer": buyer, "account": account, "country": str(row.get("country") or "").strip(),
                             "mapped": bool(labels.get(row.get("match")))})
    return {"available": True, "accounts": accounts, "mapped_names": sorted(claimed)}


def _read(http, path: str, lists: tuple, result, unavailable: dict, what: str) -> dict:
    try:
        key = user_accounts.load_key()
        if not key:
            return unavailable
        data = _hub_answer(http or my_buyers._transport(), key, path, lists)
        return unavailable if data is None else result(data, _statistics_names())
    except Exception as exc:  # noqa: BLE001 - this part is optional, the page must still load
        # Only the type: a message could carry an address or a key.
        log.warning("%s are not available: %s", what, type(exc).__name__)
        return unavailable


def read(http=None) -> dict:
    return _read(http, "/v1/company-teams", ("teams", "buyers"), _result,
                 {"available": False, "teams": [], "buyers": []}, "Company teams")


def buyer_keys(emails, http=None) -> dict[str, str]:
    """ACL-3635: email -> the buyer key of the feed, by the same naming rules; an email nobody can name is left out."""
    try:
        labels = _statistics_names()
        key = user_accounts.load_key()
        data = _hub_answer(http or my_buyers._transport(), key, "/v1/company-teams", ("teams", "buyers")) if key else None
        rows = {row.get("match"): row for row in (data or {}).get("buyers") or [] if isinstance(row, dict)}
        claimed, out = _claimed(labels), {}
        for email in emails:
            name = _buyer_name(rows.get(_match(email)) or {"match": _match(email)}, labels, claimed)
            if name:
                out[email] = name.casefold()
        return out
    except Exception as exc:  # noqa: BLE001 - without names no account is shown as a team one
        log.warning("Buyers of team accounts were not named: %s", type(exc).__name__)
        return {}


def name_of(email: str, computer: str = "", http=None) -> str:
    """ACL-3620: the name of the signed-in person; "" = nothing is theirs.

    The name the statistics use for the sign-in comes first. Otherwise ``computer`` (the name set on the computer,
    given only for the person whose files the settings folder holds) unless it is another known buyer's, and then the
    Hub name."""
    try:
        labels, match = _statistics_names(), _match(email)
        if match in labels:
            return labels[match]
        key = user_accounts.load_key()
        data = None
        if user_accounts._email_of(key) == email:  # noqa: SLF001
            data = _hub_answer(http or my_buyers._transport(), key, "/v1/company-teams", ("teams", "buyers"))
        rows = [r for r in (data or {}).get("buyers") or [] if isinstance(r, dict)]
        claimed = _claimed(labels)
        own = next((_buyer_name(r, labels, claimed) for r in rows if r.get("match") == match), "")
        if own.casefold() in {n.casefold() for n in cm_map.load_cm_map().values()}:
            return own
        others = claimed | {_buyer_name(r, labels, claimed).casefold() for r in rows if r.get("match") != match}
        return computer if computer and computer.casefold() not in others else own
    except Exception as exc:  # noqa: BLE001 - nobody else is known here, so the name of the computer stays
        log.warning("The signed-in buyer was not named: %s", type(exc).__name__)
        return computer


def read_accounts(http=None) -> dict:
    return _read(http, "/v1/company-accounts", ("accounts",), _accounts_result,
                 {"available": False, "accounts": [], "mapped_names": []}, "Company accounts")
