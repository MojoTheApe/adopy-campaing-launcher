"""ACL-3556: teams and buyers for the company traffic filter.

``read()`` -> ``{"available": bool, "teams": [{id, name}], "buyers": [{name, team_ids}]}``.

The hub answers with ``match`` = sha256("acl-company-teams:" + email) instead of an
email. The statistics name a buyer through the web BI mapping (email -> CM_ID ->
label), and the hub name can differ or be empty, so the label is picked here; the
``match`` value stays in this process. A buyer the mapping does not know keeps the
hub name. ``available`` False (old or silent hub, signed out, unusable mapping)
means "teams are not available", never "the company is empty".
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
_cached: "tuple[str, float, dict | None] | None" = None   # (key id, until, hub answer or None)


def forget() -> None:
    global _cached
    with _lock:
        _cached = None


def _match(email: str) -> str:
    return hashlib.sha256(f"acl-company-teams:{email.lower()}".encode("utf-8")).hexdigest()


def _fetch(http, key: str) -> "dict | None":
    status, data = my_buyers._call(http, "GET", "/v1/company-teams", key)
    if (status != 200 or not isinstance(data, dict)
            or not isinstance(data.get("teams"), list) or not isinstance(data.get("buyers"), list)):
        return None
    return data


def _hub_answer(http, key: str) -> "dict | None":
    """The hub answer for this session, kept for CACHE_S; a failure is kept too."""
    global _cached
    key_id = hashlib.sha256(key.encode("utf-8")).hexdigest()
    with _lock:
        if _cached and _cached[0] == key_id and time.monotonic() < _cached[1]:
            return _cached[2]
    data = _fetch(http, key)
    with _lock:
        _cached = (key_id, time.monotonic() + CACHE_S, data)
    return data


def _statistics_names() -> dict[str, str]:
    """Hub match value -> the name the statistics use for that buyer."""
    names = cm_map.load_cm_map()
    return {_match(email): names[code] for email, code in buyer_feed._codes().items() if code in names}


def _result(data: dict, labels: dict[str, str]) -> dict:
    claimed = {label.casefold() for label in labels.values()}
    teams = [{"id": str(t["id"]), "name": str(t.get("name") or "")}
             for t in data["teams"] if isinstance(t, dict) and t.get("id")]
    buyers = []
    for row in data["buyers"]:
        if not isinstance(row, dict):
            continue
        name = labels.get(row.get("match"), "")
        if not name:
            name = str(row.get("name") or "").strip()
            # Another buyer's statistics name must not pull that buyer's traffic here.
            if name.casefold() in claimed:
                continue
        if name:
            buyers.append({"name": name, "team_ids": [str(t) for t in row.get("team_ids") or []]})
    buyers.sort(key=lambda b: b["name"].casefold())
    return {"available": True, "teams": teams, "buyers": buyers}


def read(http=None) -> dict:
    unavailable = {"available": False, "teams": [], "buyers": []}
    try:
        key = user_accounts.load_key()
        if not key:
            return unavailable
        data = _hub_answer(http or my_buyers._transport(), key)
        return unavailable if data is None else _result(data, _statistics_names())
    except Exception as exc:  # noqa: BLE001 - the filter is optional, the page must still load
        # Only the type: a message could carry an address or a key.
        log.warning("Company teams are not available: %s", type(exc).__name__)
        return unavailable
