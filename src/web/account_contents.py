"""ACL-3628: campaigns, ad sets and ads of one account of the company traffic feed.

The numbers are the statistics rows the feed sums for this buyer and account (``company_traffic._launches``), here
also split by ad title, so every level adds up to the account. The viewer's own account is joined with the campaign
list saved earlier; for another buyer only campaign names are taken from the Hub build history, chosen by the rules of
Home's Duplicate. A name that is not certain is not given: the ad set goes to the campaign without a name. ``names`` says
"incomplete" when a part of the Hub's list was not loaded: only names the statistics prove by campaign id are given then.
``unsure`` marks an own saved item that can have more traffic than it shows; with no traffic of its own its numbers are
None, not 0. Traffic without an ad set or ad name stays in the unknown item and makes no other item ``unsure``.
ACL-3635: for an account of the viewer's team (``ref``, its Hub assignment) the list comes from the owner's saved data
through the gateway, which asks the Hub about the right; without it the answer is the one of any other buyer.
Only saved data is read: nothing goes to Meta, no profile is opened and nothing is written.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from datetime import date
from typing import Any, Iterable, Optional
from urllib.parse import quote, urlencode

from src.analysis_agent import account_names, bi_compare, campaign_inventory as ci, metric_columns
from src.analysis_agent import best_builds as bb
from src.analysis_agent.bi_stats import UNKNOWN
from src.analysis_agent.country_names import link_country_key
from src.web import best_builds as page
from src.web import company_traffic as ct
from src.web import home_actions as ha

log = logging.getLogger(__name__)

BAD_ACCOUNT = "Choose an account and a buyer."
FAILED = "The account could not be read. Try again in a minute."
NEVER_READ = "The campaigns of this account are not saved yet. They appear after the buyer refreshes the account."

_GONE = ("DELETED", "ARCHIVED")

HISTORY_S = 60.0            # accounts of a country are opened one after another; its history can be megabytes
HISTORY_FAILED_S = 5.0
HISTORY_KEPT = 4
HISTORY_PARTS = 10          # the Hub gives a large history in parts (ACL-3653); no more parts and no new one after
HISTORY_PARTS_S = 20.0      # this time: what was read is shown, and the answer says that the rest is not loaded
HISTORY_CHARS = 32_000_000  # JSON of all kept histories together; in memory it takes about 4 times as much
_history_lock = threading.Lock()        # of the dictionary only
_history: dict[str, tuple[float, Any, int]] = {}    # session and path -> (until, answer or None = not read, its size), the oldest first
_reading = [threading.Lock() for _ in range(16)]        # one answer is asked once; other countries do not wait for it


def read(account: str, buyer: str, country: str = "", date_from: str = "", date_to: str = "",
         span: str = "", also: Iterable[str] = (), ref: str = "") -> tuple[int, dict]:
    """(HTTP status, JSON). Blocking: call it outside the event loop.

    ``also``: other names of the account the page reads beside this one and adds up; their traffic of this buyer
    makes nothing ``unsure`` where that answer certainly shows it on the same ad set."""
    try:
        refusal = ct._refusal()  # noqa: SLF001 - the same sign-in rule as the feed
        if refusal is not None:
            return refusal
        account, buyer, country = account.strip(), buyer.strip().casefold(), country.strip()
        if not account or not buyer:
            return 400, {"error": BAD_ACCOUNT}
        date_from, date_to, span = date_from.strip(), date_to.strip(), span.strip()
        try:
            for value in (date_from, date_to):
                if value:
                    date.fromisoformat(value)
        except ValueError:
            return 400, {"error": ct.BAD_PERIOD}
        return 200, _answer(account, buyer, country, date_from, date_to, span, {a.strip() for a in also}, ref.strip())
    except Exception:  # noqa: BLE001 - a short line for the person, the reason goes to the log
        log.exception("Account contents were not read")
        return 500, {"error": FAILED}


def _known(name: str) -> bool:
    return name.casefold() not in ("", UNKNOWN.casefold())  # as ``matched`` of a feed row


def _rows(df, account: str, buyer: str, country: str, date_from: str, date_to: str,
          also: set[str]) -> tuple[list[dict], set[tuple[str, str, bool]]]:
    """(the feed's sums of this buyer and account, split by ad title; (account, ad set, read beside this one) of the
    traffic beside them: of other buyers, or under another name that can be this account)."""
    from src.web.app import _filter_by_period

    if df is None or df.empty:
        return [], set()
    # The account first: the period and the sums then work on its rows only.
    aliases, wanted = df["Account Alias"].fillna("").astype(str), account_names.account_key(account)
    df = df[aliases.map({a: a.strip() == account or account_names.account_key(a) == wanted for a in aliases.unique()})]
    df = _filter_by_period(df, date_from, date_to)
    if df.empty:
        return [], set()
    rows = [r for r in ct._launches(df, by_ad=True).to_dict("records")  # noqa: SLF001
            if not country or r["country"].strip() == country]
    shown = [r for r in rows if r["buyer"] == buyer and r["account"] == account]
    return shown, {(r["account"], r["adset"], r["buyer"] == buyer and r["account"] in also) for r in rows
                   if (r["buyer"] != buyer or r["account"] != account)
                   and _known(r["adset"]) and any(r[k] for k in ct._SUMS.values())}  # noqa: SLF001


def _answer(account: str, buyer: str, country: str, date_from: str, date_to: str, span: str, also: set[str],
            ref: str = "") -> dict:
    from src.web import cache
    from src.web.app import resolve_period
    from src.web.buyer import viewer_cm

    built = cache.cache_built_at()
    df = cache.loaded_statistics()
    date_from, date_to = resolve_period(df, date_from, date_to, span)
    available = df is not None and not df.empty
    rows, others = _rows(df, account, buyer, country, date_from, date_to, also)
    viewer = viewer_cm()  # the person, not the buyer picked in the header
    mine = buyer == (viewer or "").strip().casefold()
    adsets = dict.fromkeys(r["adset"] for r in rows if _known(r["adset"]))

    saved, snapshots, names, state = [], {}, {}, "ok"
    unsure: list[dict] = []             # saved ad sets that can have traffic not shown on them
    matched: dict[str, tuple[Any, dict]] = {}       # statistics ad set name -> (saved list, saved ad set)
    team, team_error = None, ""
    if ref and not mine:
        team, team_error = _team_list(ref, account)
    if team is not None:
        saved = [team]

        def in_team(name: str) -> list:
            wanted = ct.compared_name(name)
            return [a for a in team.adsets if _live(a) and ct.compared_name(a.get("name")) == wanted]
        for name in adsets:
            found = in_team(name)
            if len(found) == 1:
                matched[name] = (team, found[0])
            else:
                unsure += found
        for _alias, name, beside in others:
            found = in_team(name)
            if not beside or len(found) != 1:
                unsure += found
    if mine:
        listed = ct.saved_here()
        own = ct._own_names()  # noqa: SLF001
        labels, missing, _found = ct.saved_for(account, "", listed, snapshots, own)
        if not missing:                             # an unread one of several accounts: not clear which list is this
            saved = [snapshots[label] for label in labels]
        for name in adsets if saved else ():
            _labels, _missing, found = ct.saved_for(account, name, listed, snapshots, own)
            if len(found) == 1:
                matched[name] = (found[0][1], found[0][2])
            else:
                unsure += [obj for _label, _snap, obj in found]
        for alias, name, beside in others if saved else ():
            _labels, missing, found = ct.saved_for(alias, name, listed, snapshots, own)
            if not beside or missing or len(found) != 1:    # else the answer for that name shows it on this item
                unsure += [obj for _label, _snap, obj in found]
        # ACL-3652: what the own list does not know Duplicate looks for in the history of the Hub. The tab shows the
        # same campaign, and says so too when that history is cut.
        unlisted = [name for name in adsets if name not in matched and not any(
            obj.get("campaign_id") for _label, _snap, obj in ct.saved_for(account, name, listed, snapshots, own)[2])]
        try:
            names, whole = _history_names(df, account, _places(rows, unlisted)) if unlisted else ({}, True)
            state = "ok" if whole or set(unlisted) <= set(names) else "incomplete"
        except Exception as exc:  # noqa: BLE001 - only the type: a message could carry an address
            log.warning("Account contents: the build history was not read (%s)", type(exc).__name__)
            state = "unavailable"
    # As for an own account: of several saved ad sets of one name the history is not asked. Without a list of the
    # team nothing is matched, so all of them are asked for.
    elif unlisted := [name for name in adsets if name not in matched
                      and not (team is not None and any(a.get("campaign_id") for a in in_team(name)))]:
        try:
            names, whole = _history_names(df, account, _places(rows, unlisted))
            state = "ok" if whole else "incomplete"
        except Exception:  # noqa: BLE001 - the ad sets and ads are still worth showing
            log.warning("Account contents: the build history was not read", exc_info=True)
            state = "unavailable"

    tree = _Tree()
    for snap in saved:
        _add_saved(tree, snap)
    for obj in unsure:
        tree.doubt_adset(f"s:{obj.get('id')}")
    for r in rows:
        adset = r["adset"] if _known(r["adset"]) else None
        ad = r["ad"] if _known(r["ad"]) else None
        if r["adset"] in matched:
            snap, obj = matched[r["adset"]]
            parent = _saved_adset(tree, snap, obj)
            same = [] if ad is None else [
                a for a in snap.ads if str(a.get("adset_id")) == str(obj.get("id")) and _live(a)
                and ct.compared_name(a.get("name")) == ct.compared_name(ad)]
            child = _saved_ad(tree, parent, same[0]) if len(same) == 1 else tree.ad(parent, ad)
            for one in same if len(same) > 1 else ():
                tree.doubt(tree.ads, f"a:{one.get('id')}")
        else:
            name, campaign_id = names.get(r["adset"], (None, ""))
            # The saved list can have the campaign without this ad set (renamed or deleted since): one row, not two.
            known = next(((s, c) for s in saved for c in s.campaigns if campaign_id and str(c.get("id")) == campaign_id), None)
            campaign = _saved_campaign(tree, *known) if known else tree.campaign(name, campaign_id)
            parent = tree.adset(campaign, "s:unknown" if adset is None else f"s:name:{adset}", adset)
            child = tree.ad(parent, ad)
        for item in (tree.campaigns[parent["parent"]], parent, child):
            item["_rows"].append(r)

    currencies = {r["currency"] for r in rows}
    currency = "" if len(currencies) > 1 else next(iter(currencies), bi_compare.DEFAULT_SOURCE_CURRENCY)
    goals = ct._viewer_goals(viewer)  # noqa: SLF001
    goal = {c: ct.goal_for(c, goals)[0] for c in {r["country"] for r in rows}}

    def finish(items: dict) -> list[dict]:
        out = []
        for item in items.values():
            own_rows = item.pop("_rows")
            numbers = _numbers(own_rows, available and not (item["unsure"] and not own_rows))
            targets = {goal[r["country"]] for r in own_rows}
            target = targets.pop() if len(targets) == 1 else None
            judged = (item["name"] is not None and target is not None and numbers["cpa"] is not None
                      and {r["currency"] for r in own_rows} == {bi_compare.DEFAULT_SOURCE_CURRENCY})
            used = {r["currency"] for r in own_rows}
            out.append({**item, "currency": currency if not used else "" if len(used) > 1 else used.pop(), **numbers,
                        "goal": target if judged else None,         # ACL-3631: the suggested raise is decided by it
                        "vs_goal_pct": round((numbers["cpa"] - target) * 100 / target, 1) if judged else None})
        # The most spend first, what has no name last.
        return sorted(out, key=lambda i: (i["name"] is None, -(i["spend"] or 0), str(i["name"]).casefold(), i["key"]))

    campaigns, adsets_shown, ads = finish(tree.campaigns), finish(tree.adsets), finish(tree.ads)
    if mine or team is not None:
        _mark_changes(campaigns, adsets_shown, ads, {"account": account} if mine else {"assignment_ref": ref})
    read_at = [t for t in (getattr(s, "finished_at_utc", "") or getattr(s, "finished_at", "") for s in saved) if t]
    return {"period": {"from": date_from, "to": date_to}, "account": account, "buyer": buyer, "mine": mine,
            "team": team is not None, "team_error": team_error,
            **({"listed": bool(saved)} if mine else {}),    # ACL-3759: False - the page says "not read yet"
            "stats_available": available,
            # which report the numbers are of, as in the feed; "changed" when it did while they were being read
            "stats_time": None if df is None else built if built == cache.cache_built_at() else "changed", "currency": currency, "totals": _numbers(rows, available),
            "names": state, "saved_at": min(read_at, default=None),
            "saved_partial": any(getattr(s, "state", "") == "partial" for s in saved),
            "campaigns": campaigns, "adsets": adsets_shown, "ads": ads}


def _mark_changes(campaigns: list[dict], adsets: list[dict], ads: list[dict], which: dict) -> None:
    """ACL-3656: ``changed`` = {by, at} on a row whose last change, here or below it, was made by another person than
    the viewer and the owner of the opened assignment."""
    from src.web import team_accounts, web_child

    if not any(item["id"] for item in (*campaigns, *adsets, *ads)):
        return
    last: dict[str, dict] = {}
    for change in sorted(team_accounts.changes(**which) or [], key=lambda c: str(c.get("created_at") or "")):
        last.update(dict.fromkeys(change.get("saved") or [], change))
    if not last:
        return
    me = web_child.user_namespace()
    below: dict[str, list[dict]] = {}           # key of a row -> the last changes under it
    for item in (*ads, *adsets, *campaigns):    # children first
        found = below.get(item["key"], []) + ([last[str(item["id"])]] if str(item["id"]) in last else [])
        if not found:
            continue
        latest = max(found, key=lambda c: str(c.get("created_at") or ""))
        below.setdefault(item["parent"], []).append(latest)
        if latest.get("by") != me and not latest.get("owner") and latest.get("name"):
            item["changed"] = {"by": latest["name"], "at": latest.get("created_at")}


def _team_list(ref: str, account: str) -> tuple[Any, str]:
    """(the saved list of a member's account or None, why it is not here)."""
    from src.web import operational_auth, team_accounts

    try:
        snap = team_accounts.saved_list(ref, account)
    except operational_auth.Denied as exc:
        return None, str(exc)
    return snap, "" if snap is not None else NEVER_READ


def _places(rows: list[dict], adsets: Iterable[str]) -> dict[str, set[str]]:
    return {name: {r["country"] for r in rows if r["adset"] == name} for name in adsets}


def _numbers(rows: list[dict], available: bool) -> dict:
    """The number fields of a feed row. Different currencies are never added up; without statistics nothing is known."""
    if not available:
        return dict.fromkeys(("spend", "leads", "ftds", "net", "cpl", "cpa"))
    one = len({r["currency"] for r in rows}) <= 1
    spend = sum(float(r["spend"]) for r in rows) if one else None
    leads = sum(int(round(r["leads"])) for r in rows)
    ftds = sum(int(round(r["ftds"])) for r in rows)
    ratios = metric_columns.ratios(spend, leads, ftds) if spend and spend > 0 else {}
    return {"spend": spend, "leads": leads, "ftds": ftds,
            "net": sum(float(r["net"]) for r in rows) if one else None,
            "cpl": ratios.get("cpl"), "cpa": ratios.get("cpa")}


# -- the three lists ----------------------------------------------------------

class _Tree:
    def __init__(self) -> None:
        self.campaigns: dict[str, dict] = {}
        self.adsets: dict[str, dict] = {}
        self.ads: dict[str, dict] = {}

    @staticmethod
    def _put(items: dict, key: str, parent: Optional[str], name: Optional[str], **more: Any) -> dict:
        if key not in items:
            items[key] = {"key": key, "parent": parent, "name": name, "id": None, "status": None,
                          "effective_status": None, "unsure": False, **more, "_rows": []}
        return items[key]

    @staticmethod
    def doubt(items: dict, key: Optional[str]) -> None:
        if key in items:
            items[key]["unsure"] = True

    def doubt_adset(self, key: str) -> None:
        """An ad set with possible traffic elsewhere, so its campaign and its ads as well."""
        self.doubt(self.adsets, key)
        self.doubt(self.campaigns, self.adsets.get(key, {}).get("parent"))
        for ad in self.ads.values():
            if ad["parent"] == key:
                ad["unsure"] = True

    def campaign(self, name: Optional[str], campaign_id: str = "") -> dict:
        """A campaign known by name only; None is the one for ad sets whose campaign is not known. Campaigns of one name
        stay apart by the id; the page gets only a short hash of it, the same for every period."""
        if not name:
            return self._put(self.campaigns, "c:unknown", None, None, unknown=True, budget=None)
        mark = hashlib.sha256(f"campaign\n{campaign_id}".encode("utf-8")).hexdigest()[:12]
        return self._put(self.campaigns, f"c:name:{mark}", None, name, unknown=False, budget=None)

    def adset(self, campaign: dict, key: str, name: Optional[str]) -> dict:
        return self._put(self.adsets, key, campaign["key"], name, budget=None)

    def ad(self, adset: dict, name: Optional[str]) -> dict:
        key = f"{adset['key']}/unknown" if name is None else f"{adset['key']}/name:{name}"
        return self._put(self.ads, key, adset["key"], name)


def _live(obj: dict) -> bool:
    return obj.get("effective_status") not in _GONE


def _fields(obj: dict) -> dict:
    return {"id": str(obj.get("id")), "status": obj.get("status"), "effective_status": obj.get("effective_status")}


def _money(snap: Any, obj: dict, level: str, parent: Optional[dict]) -> dict:
    return {**ci._budget(obj, level, snap.currency, parent), "currency": snap.currency}  # noqa: SLF001


def _parent_of(snap: Any, obj: dict) -> Optional[dict]:
    return next((c for c in snap.campaigns if str(c.get("id")) == str(obj.get("campaign_id"))), None)


def _saved_campaign(tree: _Tree, snap: Any, obj: dict) -> dict:
    item = tree._put(tree.campaigns, f"c:{obj.get('id')}", None, str(obj.get("name") or "") or None,  # noqa: SLF001
                     unknown=False, budget=_money(snap, obj, "campaign", None))
    item.update(_fields(obj), account=snap.account)
    return item


def _saved_adset(tree: _Tree, snap: Any, obj: dict) -> dict:
    parent = _parent_of(snap, obj)
    campaign = tree.campaign(None) if parent is None else _saved_campaign(tree, snap, parent)
    item = tree.adset(campaign, f"s:{obj.get('id')}", str(obj.get("name") or "") or None)
    item.update(_fields(obj), account=snap.account, budget=_money(snap, obj, "adset", parent))
    return item


def _saved_ad(tree: _Tree, adset: dict, obj: dict) -> dict:
    item = tree._put(tree.ads, f"a:{obj.get('id')}", adset["key"], str(obj.get("name") or "") or None)  # noqa: SLF001
    item.update(_fields(obj), account=adset["account"])         # ACL-3631: commands go to this saved list
    return item


def _add_saved(tree: _Tree, snap: Any) -> None:
    """Everything of the saved list that still exists, with or without traffic."""
    for campaign in filter(_live, snap.campaigns):
        _saved_campaign(tree, snap, campaign)
    for adset in filter(_live, snap.adsets):
        parent = _parent_of(snap, adset)
        if parent is not None and not _live(parent):
            continue
        item = _saved_adset(tree, snap, adset)
        for ad in filter(_live, snap.ads):
            if str(ad.get("adset_id")) == str(adset.get("id")):
                _saved_ad(tree, item, ad)


# -- campaign names of another buyer ------------------------------------------

def forget() -> None:
    with _history_lock:
        _history.clear()


def country_history(country: str, key: str, again: bool = False) -> dict:
    """The build history of a country, one answer for the tabs of its accounts and for Duplicate (ACL-3652).
    Raises ``home_actions._Unread`` when the Hub did not answer; ``again``: a person asks, so a failure kept from
    a moment ago is not repeated."""
    names = dict.fromkeys([country.casefold(), link_country_key(country).casefold()])
    return _country_history("/v1/build-history?" + urlencode(
        [("country", n) for n in names] + [("from", "2024-01-01"), ("to", "2099-12-31"), ("cursor", "")]), key, again)


def _size(answer: dict) -> int:
    return len(json.dumps(answer, ensure_ascii=False))


def _in_parts(path: str, key: str) -> tuple[dict, bool, int]:
    """(the Hub answer with the lists of all its parts, whether a part failed, its size as JSON).
    ``path`` ends with an empty ``cursor``;
    a Hub that does not know it gives one part. ``truncated`` stays true when a part is missing."""
    until = time.monotonic() + HISTORY_PARTS_S
    data = dict(ha._hub(path, key))  # noqa: SLF001
    size = _size(data)
    place = data.pop("next", None)
    for _ in range(HISTORY_PARTS - 1):
        if not place or size >= HISTORY_CHARS or time.monotonic() >= until:
            break
        try:
            part = ha._hub(path + quote(str(place), safe=""), key)  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001 - only the type: a message could carry an address
            log.warning("Account contents: a part of the build history did not answer (%s)", type(exc).__name__)
            return {**data, "truncated": True}, True, size
        size += _size(part)
        for name in ("records", "specs"):
            data[name] = [*(data.get(name) or []), *(part.get(name) or [])]
        data["truncated"], place = part.get("truncated"), part.get("next")
    if place:
        log.warning("Account contents: the build history is longer than what is read at once")
    return data, False, size


def _country_history(path: str, key: str, again: bool = False) -> dict:
    """The Hub answer, kept for a minute. Requests of one country wait for each other, so opening all accounts asks once."""
    kept = hashlib.sha256(f"{key}\n{path}".encode("utf-8")).hexdigest()
    with _history_lock:
        before = _history.get(kept)
    with _reading[int(kept[:8], 16) % len(_reading)]:
        with _history_lock:
            entry = _history.get(kept)
        until, data, _kept_size = entry or (0.0, None, 0)
        # ``again``: a failure from before this request is not its answer, one read while it waited here is: several
        # ticked rows ask a silent Hub once, not one after another.
        if time.monotonic() >= until or again and data is None and entry is before:
            cut, size = False, 0
            try:
                data, cut, size = _in_parts(path, key)
            except Exception as exc:  # noqa: BLE001 - only the type: a message could carry an address
                log.warning("Account contents: the build history did not answer (%s)", type(exc).__name__)
                data = None
            now = time.monotonic()
            with _history_lock:
                for old in [k for k, (end, _data, _old_size) in _history.items() if k == kept or end <= now]:
                    del _history[old]
                _history[kept] = (now + (HISTORY_S if data is not None and not cut else HISTORY_FAILED_S), data, size)
                while len(_history) > HISTORY_KEPT or len(_history) > 1 and sum(s for _t, _d, s in _history.values()) > HISTORY_CHARS:
                    del _history[next(iter(_history))]
    if data is None:
        raise ha._Unread("/v1/build-history")  # noqa: SLF001
    return data


def _history_names(df, account: str, places: dict[str, set[str]]) -> tuple[dict[str, tuple[str, str]], bool]:
    """({ad set of the statistics: (name, id) of its campaign} where exactly one campaign of the build history fits it,
    whether the Hub gave the whole history). ``places``: the countries each ad set has rows in.
    Raises when the history was not read."""
    from src.web import user_accounts

    key = user_accounts.load_key()
    email = user_accounts._email_of(key)  # noqa: SLF001
    local = page._own_records(email)  # noqa: SLF001
    wanted = account_names.account_key(account)
    aliases = df["Account Alias"].fillna("").astype(str)
    of_account = aliases.map({a: account_names.account_key(a) == wanted for a in aliases.unique()})
    ids = next((c for c in page._ID_COLUMNS if c in df.columns), None)  # noqa: SLF001

    history: dict[str, tuple[list[bb.Launch], list[bb.Row], bool]] = {}
    for code, country in {link_country_key(c): c.strip() for found in places.values() for c in sorted(found)}.items():
        data = country_history(country, key)
        launches = page._launches(data, local, email, code)  # noqa: SLF001
        # Only rows that can decide: of this account, or with the id of one of these campaigns.
        keep = of_account if ids is None else of_account | df[ids].astype(str).isin({x.campaign_id for x in launches})
        rows = page.rows_of(df[keep], code)
        history[code] = bb.merge(launches, rows), rows, data.get("truncated") is True

    out: dict[str, tuple[str, str]] = {}
    for adset, countries in places.items():
        name = ci.norm_name(adset)
        fits: dict[str, Optional[bb.Launch]] = {}
        for code in {link_country_key(c) for c in countries}:
            launches, rows, cut = history[code]
            standing = [x for x in launches if account_names.account_key(x.account) == wanted
                        and any(ci.norm_name(s.name) == name for s in x.adsets)]
            certain = len(standing) == 1 and ha._the_only_campaign(standing[0], account, adset, False, rows)  # noqa: SLF001
            if certain and cut:         # a newer campaign can be missing in the list: only the statistics can prove it
                certain = ha._proven(standing[0], account, adset, False, rows)  # noqa: SLF001
            fits[code] = standing[0] if certain else None
        # The same one campaign in every country the ad set ran in.
        if all(fits.values()) and len({x.campaign_id for x in fits.values()}) == 1:
            found = next(iter(fits.values()))
            if found.name.strip():
                out[adset] = found.name.strip(), found.campaign_id
    return out, not any(cut for _launches, _rows, cut in history.values())
