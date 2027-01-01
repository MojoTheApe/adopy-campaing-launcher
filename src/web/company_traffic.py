"""ACL-3553: traffic of the whole company for Home, one row per launch, with raise/stop/check advice.

Reads only what the dashboard already has in memory: the statistics of all mapped buyers
(``cache.loaded_statistics``), the viewer's CPA goals and the country benchmarks. Nothing goes to Meta.
The statistics have no campaign id or name, so a row is named by its ad set (``row_named_by``).

The same code serves Desktop and Web. The Hub confirms on every request that the signed-in person
is active; any role gets the same rows. Emails, keys and paths are never part of the answer.

Money: rows of different currencies are never added up (a total is ``None`` then), and advice is
given only for rows in the default statistics currency, the one goals and benchmarks are set in.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any, Iterable, Optional

from config.benchmarks import get_benchmark
from src.analysis_agent import bi_compare, metric_columns
from src.analysis_agent.bi_stats import UNKNOWN
from src.analysis_agent.country_names import COUNTRY_CODES, link_country_key
from src.fb_api.form_locale import LATAM
from src.web.goals import COUNTRY_INFO

log = logging.getLogger(__name__)

# Advice limits (GitHub issues 2553 and 2626; the CPL limit of a country is in config/benchmarks.json).
MIN_SPEND_IN_GOALS = 2          # spend below this many goal CPAs: neither raise nor stop
STOP_ABOVE_GOAL_PCT = 30        # CPA more than this far above the goal: stop
RAISE_MIN_FTDS = 3              # CPA at or below the goal with at least this many FTDs: raise

SIGN_IN = "Sign in to see company traffic."
NO_ACCESS = "You do not have access to company traffic."
HUB_DOWN = "Could not check your access. Try again in a minute."
BAD_PERIOD = "Check the dates."
FAILED = "Company traffic could not be read. Try again in a minute."

_ROLES = ("buyer", "team_lead", "admin")
_FULL_NAMES = {link_country_key(name): name.title() for name in COUNTRY_INFO}    # as benchmarks spell them
_CODE_NAMES = {code: name.title() for name, code in reversed(COUNTRY_CODES.items())}   # the first name of a code wins
_GCC = frozenset(link_country_key(name) for name, (_code, market) in COUNTRY_INFO.items() if market == "GCC")
_LATAM = LATAM | {"BR"}    # form_locale.LATAM is the Spanish-speaking set
_SUMS = {"$ Spend": "spend", "# Leads": "leads", "# FTDs": "ftds", "$ Net": "net"}
_EMPTY_TOTALS = {"spend": None, "leads": None, "ftds": None, "cpl": None, "cpa": None}


# -- pure functions -----------------------------------------------------------

def advice(spend: float, leads: int, ftds: int, goal: Optional[float], max_cpl: Optional[float]) -> Optional[str]:
    """"stop", "raise", "check" (CPL above the country's limit) or None. Compares money to the cent, without dividing."""
    spend = round(float(spend), 2)
    if goal is not None and spend >= MIN_SPEND_IN_GOALS * goal:
        if ftds <= 0 or spend * 100 > goal * (100 + STOP_ABOVE_GOAL_PCT) * ftds:
            return "stop"
        if ftds >= RAISE_MIN_FTDS and spend <= round(goal * ftds, 2):
            return "raise"
    if max_cpl is not None and leads > 0 and spend > round(max_cpl * leads, 2):
        return "check"
    return None


def market_of(country: str) -> tuple[str, str]:
    """(two-letter code or "", "Latam" | "GCC" | "Other"). Latam: ``_LATAM``; GCC: ``goals.COUNTRY_INFO``."""
    key = link_country_key(country)
    code = key if key in COUNTRY_CODES.values() else ""
    return code, "Latam" if key in _LATAM else "GCC" if key in _GCC else "Other"


def goal_for(country: str, goals: Optional[Iterable[dict]]) -> tuple[Optional[float], Optional[str]]:
    """(goal CPA, "mine" | "benchmark" | "unavailable" | None). ``goals`` None = unreadable: no benchmark in their place."""
    if goals is None:
        return None, "unavailable"
    key = link_country_key(country)
    for goal in goals:
        if link_country_key(goal.get("country")) == key and (goal.get("cpa") or 0) > 0:
            return float(goal["cpa"]), "mine"
    cap = _limit(country, "max_cpa")
    return (cap, "benchmark") if cap else (None, None)


def _limit(country: str, field: str) -> Optional[float]:
    """A limit of the country in the benchmarks file, by its name or its full spelling."""
    for name in (country, _FULL_NAMES.get(link_country_key(country), "")):
        cap = get_benchmark(name).get(field)
        if cap and float(cap) > 0:
            return float(cap)
    return None


def _launches(df, by_ad: bool = False):
    """The period rows summed by country, buyer, account, ad set (``by_ad``: and ad title) and currency."""
    import pandas as pd

    country = df["Country Final"].fillna("").astype(str)
    # The report leaves rows without a country out of its totals; so do these.
    keep = country.str.strip().ne("") & country.str.lower().ne("nan")
    df, country = df[keep], country[keep]

    def text(column: str):
        return df[column].fillna("").astype(str).str.strip()

    name = text("CM").replace("", UNKNOWN)
    currency = pd.Series("", index=df.index)
    column = bi_compare.METADATA_COLUMNS["currency_code"]
    if column in df.columns:
        raw = df[column].fillna("").astype(str)
        currency = raw.map({v: bi_compare.currency_code(v) for v in raw.unique()})
    keys = pd.DataFrame({
        "country": country, "buyer": name.str.casefold(), "account": text("Account Alias"),
        "adset": text("Adset Name"), "currency": currency.replace("", bi_compare.DEFAULT_SOURCE_CURRENCY),
        "name": name,
    }, index=df.index)
    if by_ad:
        keys["ad"] = text("Ad Title") if "Ad Title" in df.columns else ""
    frame = pd.concat([keys, df[list(_SUMS)].rename(columns=_SUMS)], axis=1)
    by = ["country", "buyer", "account", "adset", "currency", *(["ad"] if by_ad else [])]
    how = {"name": "first", "spend": "sum", "leads": "sum", "ftds": "sum", "net": "sum"}
    return frame.groupby(by, sort=False, as_index=False).agg(how).sort_values(
        ["spend", "country", "buyer", "account", "adset"], ascending=[False, True, True, True, True])


def _sums(rows: list[dict], one_currency: bool) -> dict:
    return {
        "spend": sum(r["spend"] for r in rows) if one_currency else None,
        "leads": sum(r["leads"] for r in rows),
        "ftds": sum(r["ftds"] for r in rows),
    }


def build(df, goals: Optional[list[dict]], mapped: Iterable[str], viewer: str) -> dict:
    """The answer for the rows of one period. ``df`` None or empty = statistics are missing."""
    names = {n.casefold(): n for n in mapped if n}
    me = (viewer or "").strip().casefold()
    grouped = None if df is None or df.empty else _launches(df)
    available = grouped is not None and not grouped.empty

    rows: list[dict] = []
    countries: dict[str, dict] = {}
    for item in grouped.to_dict("records") if available else []:
        country = item["country"]
        if country not in countries:
            code, market = market_of(country)
            goal, source = goal_for(country, goals)
            countries[country] = {"name": country, "code": code, "market": market,
                                  "goal": goal, "goal_source": source, "max_cpl": _limit(country, "max_cpl")}
        goal, max_cpl = countries[country]["goal"], countries[country]["max_cpl"]
        spend, leads, ftds = float(item["spend"]), int(round(item["leads"])), int(round(item["ftds"]))
        ratios = metric_columns.ratios(spend, leads, ftds)
        cpl, cpa = (ratios[k] if spend > 0 else None for k in ("cpl", "cpa"))
        matched = item["adset"].casefold() not in ("", UNKNOWN.casefold())
        comparable = matched and item["currency"] == bi_compare.DEFAULT_SOURCE_CURRENCY
        judged = comparable and goal is not None
        names.setdefault(item["buyer"], item["name"])
        rows.append({
            "country": country, "buyer": item["buyer"], "account": item["account"], "adset": item["adset"],
            "currency": item["currency"], "spend": spend, "leads": leads, "ftds": ftds, "cpl": cpl, "cpa": cpa,
            "net": float(item["net"]),
            "advice": advice(spend, leads, ftds, goal, max_cpl) if comparable else None,
            # Compared with the CPA goal, and below the spend that raise and stop need: card colour and My campaigns.
            "judged": judged, "early": judged and round(spend, 2) < MIN_SPEND_IN_GOALS * goal,
            "vs_goal_pct": round((cpa - goal) * 100 / goal, 1) if judged and cpa is not None else None,
            "mine": item["buyer"] == me, "matched": matched,
        })

    currencies = {r["currency"] for r in rows}
    own: dict[str, list[dict]] = {}
    for r in rows:
        own.setdefault(r["buyer"], []).append(r)

    buyers = []
    for key, name in sorted(names.items()):
        theirs = own.get(key, [])
        sums = (_sums(theirs, len({r["currency"] for r in theirs}) <= 1) if available
                else {"spend": None, "leads": None, "ftds": None})
        buyers.append({"key": key, "name": name, "me": key == me, **sums})

    totals = dict(_EMPTY_TOTALS)
    if available:
        totals.update(_sums(rows, len(currencies) == 1))
        if totals["spend"]:
            ratios = metric_columns.ratios(totals["spend"], totals["leads"], totals["ftds"])
            totals.update(cpl=ratios["cpl"], cpa=ratios["cpa"])
    return {
        "stats_available": available,
        "currency": "" if len(currencies) > 1 else next(iter(currencies), bi_compare.DEFAULT_SOURCE_CURRENCY),
        "row_named_by": "adset",
        "countries": sorted(countries.values(), key=lambda c: (c["market"], c["name"])),
        "buyers": buyers,
        "rows": rows,
        "totals": totals,
    }


# -- teams and own budgets (ACL-3554) -----------------------------------------

def _add_buyer(answer: dict, known: set, key: str, name: str) -> None:
    """A buyer the statistics do not know still gets a buyer row, so that filters can apply."""
    if key in known:
        return
    known.add(key)
    nothing = 0 if answer["stats_available"] else None
    answer["buyers"].append({"key": key, "name": name, "me": False,
                             "spend": nothing, "leads": nothing, "ftds": nothing})


def join_teams(answer: dict, teams: dict) -> None:
    """Add ``teams`` to the answer: ids, names and who is in them, by buyer key.

    A team member the statistics do not know still gets a buyer row, so the screen can show
    that person without spend.
    """
    members: dict[str, list[str]] = {}
    known = {b["key"] for b in answer["buyers"]}
    for person in teams["buyers"] if teams.get("available") else []:
        key = person["name"].casefold()
        members[key] = sorted(set(members.get(key, []) + list(person["team_ids"])))
        _add_buyer(answer, known, key, person["name"])
    answer["teams"] = {"available": bool(teams.get("available")),
                       "items": [{"id": t["id"], "name": t["name"]} for t in teams.get("teams") or []],
                       "members": members}


# -- accounts without spend (ACL-3633) ----------------------------------------

def _name_parts(account: str) -> tuple[str, str]:
    """(the key of the account's own name, what stands after that name)."""
    from src.analysis_agent import account_names

    words = account.split()
    return account_names.account_key(account), " ".join(words[1:]).casefold()


def _has_row(account: str, seen: dict[str, set[str]]) -> bool:
    """One own name by the project's rules, and the same words after it or none on one side:
    "Elf191" is "Elf191 SA", but "Elf191 PE" is not."""
    key, tail = _name_parts(account)
    tails = seen.get(key)
    return bool(tails) and (not tail or tail in tails or "" in tails)


def _other_names(entries: list[dict], mapped_names: Iterable[str], seen: dict) -> dict[str, list[dict]]:
    """Traffic that belongs to a buyer the mapping does not know, under the name the statistics use.

    Such a buyer has only a Hub name, and the statistics can write another one. The account itself tells:
    its traffic under a name of nobody known is this buyer's, when no other unknown buyer has the account.
    Names are never compared by likeness.
    """
    taken = set(mapped_names) | {e["buyer"].casefold() for e in entries}
    nobody = [accounts for name, accounts in seen.items() if name not in taken]
    unknown = [(e["buyer"].casefold(), e["account"]) for e in entries
               if not e.get("mapped", True) and e["buyer"].casefold() not in seen]
    holders: dict[str, set[str]] = {}
    for buyer, account in unknown:
        holders.setdefault(_name_parts(account)[0], set()).add(buyer)
    return {account: nobody for account, buyers in holders.items() if len(buyers) == 1}


def add_accounts_without_spend(answer: dict, hub: dict, viewer: str) -> None:
    """Add ``accounts_without_spend``: the buyers' accounts that have no traffic in the period.

    Once per buyer: traffic of one buyer does not hide the account of another who has it too.
    """
    me = (viewer or "").strip().casefold()
    seen: dict[str, dict[str, set[str]]] = {}
    for row in answer["rows"]:
        if not any(row.get(k) for k in ("spend", "leads", "ftds", "net")):
            continue      # a row of zeros is not shown as traffic, so its account belongs here
        key, tail = _name_parts(row["account"])
        seen.setdefault(row["buyer"], {}).setdefault(key, set()).add(tail)
    spelled = {link_country_key(c["name"]): c["name"] for c in answer["countries"]}
    known = {b["key"] for b in answer["buyers"]}
    items: dict[tuple[str, str, str], dict] = {}
    entries = hub.get("accounts") or []
    others = _other_names(entries, hub.get("mapped_names") or [], seen)
    for entry in entries:
        buyer, account = entry["buyer"].casefold(), entry["account"]
        own = [seen.get(buyer, {})]
        if not entry.get("mapped", True) and buyer not in seen:
            own += others.get(_name_parts(account)[0], [])
        if any(_has_row(account, names) for names in own):
            continue
        stored = entry["country"]
        key = link_country_key(stored)
        country = spelled.get(key) or _FULL_NAMES.get(key) or _CODE_NAMES.get(key) or stored
        code, market = market_of(country)
        _add_buyer(answer, known, buyer, entry["buyer"])
        items.setdefault((country.casefold(), buyer, account.casefold()), {
            "country": country, "code": code, "market": market, "buyer": buyer, "account": account,
            "mine": buyer == me})
    answer["accounts_without_spend"] = {"available": bool(hub.get("available")),
                                        "items": [item for _key, item in sorted(items.items())]}


def own_accounts(amap: Optional[dict]) -> dict:
    """ACL-3627: the signed-in person's accounts of the account map view, one item per country and account.

    The map can show more: a lead's team on Web (``own`` False), another Workspace buyer on Desktop (then the
    person's own accounts are in ``own_countries``).
    The page carries them to the Company traffic feed; nothing is read here.
    ``available`` False = the accounts could not be loaded, which is not "no accounts".

    ACL-3630: what the feed's actions need — the stored country ``key`` (the shown name is not it), the note,
    whether there is a profile, and the countries of the map with what "Remove country" says about them.
    No profile ids, proxies or tokens.

    ACL-3636: ``reading`` are the countries that are not on the map, but the accounts' own saved reading has spend there.
    """
    from src.analysis_agent import account_names

    if not amap or amap.get("accounts_unavailable"):
        return {"available": False, "items": []}
    items, countries, reading, notes = [], [], [], amap.get("notes") or {}
    for block in amap.get("own_countries", amap.get("countries")) or []:
        country = block.get("country") or ""
        code, market = market_of(country)
        rows = block.get("rows") or []
        if block.get("key"):                                   # "" = shown from the statistics, not on the map
            countries.append({"country": country, "code": code, "market": market, "key": block["key"], "count": len(rows),
                              "elsewhere": block.get("elsewhere") or 0})
        elif block.get("from_reading"):
            reading.append({"country": country, "code": code, "market": market})
        for row in rows:
            if row.get("own") is False:
                continue
            account, alias = row.get("account") or "", row.get("workbook_alias") or ""
            state = row.get("state") or {}
            items.append({
                "country": country, "code": code, "market": market, "account": account, "alias": alias,
                # the keys of `data-ct-keys`: a traffic row is this account's when its key is one of them
                "keys": [account_names.account_key(account), account_names.account_key(alias or account)],
                "state": state.get("key") or "unknown",
                "status": state.get("status_line") or state.get("status_tip") or "",
                # ACL-3636: what a red or locked account says in its line; `held` = waits for "Retry"
                "why": (state.get("status_line") or state.get("reason") or "") if state.get("key") in ("issue", "dead") else "",
                "next": (state.get("status_tip") or "") if state.get("person_lock") else "",
                "held": bool(state.get("person_lock")),
                "key": block.get("key") or "",
                "note": notes.get(account.strip(), ""),
                "has_profile": bool(row.get("has_profile")),
                "act_id": row.get("act_id") or "",
                # the read time as the list below writes it: "Open" tells whether a newer read arrived
                "read_at": f"{state.get('read_at') or ''}|{state.get('tried_short') or ''}",
            })
    return {"available": True, "items": items, "countries": countries, "reading": reading,
            "choices": list(amap.get("all_accounts") or []),
            "empty": bool(amap.get("no_accounts")) and not amap.get("countries"),
            # Desktop with another Workspace buyer chosen: the server's "Remove country" acts for that buyer
            "other_buyer": "own_countries" in amap}


def add_own_budgets(rows: list[dict]) -> None:
    """The viewer's rows get ``account_key`` and ``budget_day`` (None = not known).

    ``account_key`` is the key the account map matches its statistics by. The budget comes only from
    the campaign list saved earlier on this computer (nothing is read from Meta) and is known when
    every running ad set of that name has its own daily budget.
    """
    from src.analysis_agent import account_names, campaign_inventory as ci

    mine = [r for r in rows if r["mine"]]
    if not mine:
        return
    try:
        saved = saved_here()
    except Exception:  # noqa: BLE001 - the numbers are still worth showing
        log.warning("Company traffic: the saved campaign lists were not read", exc_info=True)
        saved = []
    snapshots: dict[str, Any] = {}
    own: Optional[list[str]] = None      # read once for all rows: on Web it is a Hub request
    for r in mine:
        r["account_key"] = account_names.account_key(r["account"])
        name = r["account"]
        snap = None
        try:
            # ACL-3555: the same choice of the account as Raise budget and Stop make.
            own = _own_names() if own is None else own
            labels, missing, found = saved_for(name, r["adset"], saved, snapshots, own)
            if not missing and len(labels) == 1:
                snap = snapshots[labels[0]]
            elif not missing and len({label for label, _s, _a in found}) == 1:
                snap = snapshots[found[0][0]]
        except Exception:  # noqa: BLE001
            log.warning("Company traffic: a saved campaign list was not read", exc_info=True)
        r["budget_day"] = _saved_budget(snap, r)
        r["stopped"] = _saved_stopped(snap, r)
        if r["stopped"]:
            r["advice"] = None


def saved_here() -> list[str]:
    """Accounts with a saved campaign list that the person looking may see.

    ACL-3620: the lists are one file for the whole Desktop computer, so a second person who signs in sees only those of
    the accounts on their own map."""
    from config import signed_in
    from src.analysis_agent import campaign_inventory as ci

    saved = ci.saved_accounts()
    if not signed_in.current() or not signed_in.tag():      # Web, signed out, or the computer's own person
        return saved
    own = {name.casefold() for name in _own_names()}
    return [name for name in saved if name.casefold() in own]


def _own_names() -> list[str]:
    """Account names of the signed-in person, read or not. On Web: the names of the person's own assignments."""
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map
    from src.web import operational_auth, web_child

    try:
        if not web_child.is_web_child():
            return list(load_ad_account_map(get_ad_account_map_path()))
        data = operational_auth.scope()
        return [str(row["account_name"]) for row in data["accounts"]
                if isinstance(row, dict) and row.get("account_name") and row.get("user_email") == data["actor"]["email"]]
    except Exception:  # noqa: BLE001 - then only the saved lists are known
        log.warning("Company traffic: the account list was not read", exc_info=True)
        return []


def compared_name(value: Any) -> str:
    """An ad set name as the saved list and a fresh read of Meta are compared (both clean it, then cut at 160)."""
    from src.analysis_agent.account_spend import clean_object_name

    return clean_object_name(value)[:160].rstrip()


def _one_per_rule(labels: list[str], saved: list[str]) -> list[str]:
    """Names that an alias rule makes one account count once: those that have a saved list, else the first."""
    from src.analysis_agent import account_names

    groups: dict[Any, list[str]] = {}
    for label in labels:
        groups.setdefault(account_names.rule_split(label) or label, []).append(label)
    return [label for names in groups.values() for label in ([n for n in names if n in saved] or names[:1])]


def saved_for(account: str, adset: str, saved: list[str], snapshots: Optional[dict] = None,
              own: Optional[list[str]] = None) -> tuple[list[str], list[str], list]:
    """ACL-3555: (accounts that can be the statistics account, those of them without a saved list,
    [(account, snapshot, ad set)] of this name that still exists). An exact name wins over the shorter key."""
    from src.analysis_agent import account_names, campaign_inventory as ci

    snapshots = {} if snapshots is None else snapshots
    known = [*saved, *(n for n in (_own_names() if own is None else own) if n not in saved)]
    labels = [a for a in known if a.casefold() == account.casefold()]
    if not labels or account_names.rule_split(account) and not any(a in saved for a in labels):
        key = account_names.account_key(account)
        labels = list({a.casefold(): a for a in reversed(known) if account_names.account_key(a) == key}.values())[::-1]
    elif any(a in saved for a in labels):
        labels = [a for a in labels if a in saved]
    labels = _one_per_rule(labels, saved)
    name, found, missing = compared_name(adset), [], []
    for label in labels:
        if label not in snapshots:
            snapshots[label] = ci.get_snapshot(label) if label in saved else None
        snap = snapshots[label]
        if snap is None:
            missing.append(label)
            continue
        found += [(label, snap, a) for a in snap.adsets
                  if compared_name(a.get("name")) == name and a.get("effective_status") not in ("DELETED", "ARCHIVED")]
    return labels, missing, found


def _saved_stopped(snap: Any, row: dict) -> bool:
    """True when the saved list has ad sets of this name and every one of them is paused (ACL-3555)."""
    from src.analysis_agent import campaign_inventory as ci

    if snap is None or not row["matched"]:
        return False
    name = ci.norm_name(row["adset"])
    states = ["PAUSED" if a.get("status") == "PAUSED" else a.get("effective_status") for a in snap.adsets
              if ci.norm_name(a.get("name")) == name and a.get("effective_status") not in ("DELETED", "ARCHIVED")]
    return bool(states) and all(s in ("PAUSED", "CAMPAIGN_PAUSED", "ADSET_PAUSED") for s in states)


def _saved_budget(snap: Any, row: dict) -> Optional[float]:
    from src.analysis_agent import campaign_inventory as ci

    if snap is None or not row["matched"] or (snap.currency or "").upper() != row["currency"]:
        return None
    name = ci.norm_name(row["adset"])
    running = [a for a in snap.adsets
               if ci.norm_name(a.get("name")) == name and a.get("effective_status") == "ACTIVE"]
    budgets = [ci._budget(a, "adset", snap.currency, None) for a in running]  # noqa: SLF001
    if len(running) == 1 and budgets[0]["kind"] not in ("daily", "lifetime"):
        # ACL-3555: the campaign's own budget is this row's when the campaign has no other ad set.
        cid = str(running[0].get("campaign_id"))
        campaign = next((c for c in snap.campaigns if str(c.get("id")) == cid), None)
        if campaign is not None and sum(str(a.get("campaign_id")) == cid for a in snap.adsets) == 1:
            budgets = [ci._budget(campaign, "campaign", snap.currency, None)]  # noqa: SLF001
    if not budgets or any(b["kind"] != "daily" for b in budgets):
        return None
    return sum(b["amount"] for b in budgets)


# -- the request --------------------------------------------------------------

def _refusal(who: Optional[dict] = None) -> Optional[tuple[int, dict]]:
    """None when the Hub confirms that the signed-in person is active. ``who`` gets the confirmed ``role``."""
    from src.analysis_agent import connection_settings
    from src.web import my_buyers, user_accounts, web_child

    key = user_accounts.load_key()
    email = user_accounts._email_of(key)
    current = web_child.web_user() or connection_settings.account_email().strip().lower()
    if not email or current != email:
        return 401, {"error": SIGN_IN}
    status, data = my_buyers._call(my_buyers._transport(), "GET", "/v1/operational-scope", key)
    if status == 401:
        return 401, {"error": SIGN_IN}
    if status == 403:
        return 403, {"error": NO_ACCESS}
    if status != 200 or not isinstance(data, dict):
        return 503, {"error": HUB_DOWN}
    actor = data.get("actor")
    if not isinstance(actor, dict) or actor.get("email") != email or actor.get("role") not in _ROLES:
        return 403, {"error": NO_ACCESS}
    if who is not None:
        who["role"] = actor["role"]
    return None


def _viewer_goals(viewer: str) -> Optional[list[dict]]:
    from config import signed_in
    from src.web import goals
    from src.web.buyer import default_cm

    try:
        # ACL-3620: в своей папке второй человек мог сохранить цели под именем компьютера («Logged as» по умолчанию).
        if viewer and signed_in.tag() and not goals.has_stored(viewer) and goals.has_stored(default_cm()):
            viewer = default_cm()
        return goals.for_cm(viewer, [])
    except Exception:  # noqa: BLE001 - the numbers are still worth showing
        log.warning("Company traffic: the viewer's goals were not read", exc_info=True)
        return None


def read(date_from: str = "", date_to: str = "", span: str = "") -> tuple[int, dict]:
    """(HTTP status, JSON). Blocking: call it outside the event loop."""
    try:
        who: dict = {}
        refusal = _refusal(who)
        if refusal is not None:
            return refusal
        date_from, date_to, span = date_from.strip(), date_to.strip(), span.strip()
        try:
            for value in (date_from, date_to):
                if value:
                    date.fromisoformat(value)
        except ValueError:
            return 400, {"error": BAD_PERIOD}

        from src.analysis_agent import account_names, cm_map
        from src.web import cache, company_teams, web_child
        from src.web.app import _filter_by_period, resolve_period
        from src.web.buyer import viewer_cm

        df = cache.loaded_statistics()
        date_from, date_to = resolve_period(df, date_from, date_to, span)
        viewer = viewer_cm()  # the person, not the buyer picked in the header
        answer = build(_filter_by_period(df, date_from, date_to), _viewer_goals(viewer),
                       cm_map.load_cm_map().values(), viewer)
        join_teams(answer, company_teams.read())
        add_accounts_without_spend(answer, company_teams.read_accounts(), viewer)
        add_own_budgets(answer["rows"])
        lead = who.get("role") == "team_lead" and web_child.is_web_child()
        if lead:        # ACL-3635: the page finds the team account of a line by the same key
            for r in answer["rows"]:
                r.setdefault("account_key", account_names.account_key(r["account"]))
        return 200, {"period": {"from": date_from, "to": date_to}, "lead": lead,
                     "stats_time": cache.cache_built_at() if df is not None else None, **answer}
    except Exception:  # noqa: BLE001 - a short line for the person, the reason goes to the log
        log.exception("Company traffic was not read")
        return 500, {"error": FAILED}
