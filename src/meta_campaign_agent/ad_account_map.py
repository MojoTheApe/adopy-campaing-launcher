from __future__ import annotations

import csv
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

_LOG = logging.getLogger(__name__)
#: ACL-3225 review S1: accounts whose unreadable tracking_links cell was already logged (once per process)
_UNREADABLE_LOGGED: set[str] = set()


@dataclass(frozen=True)
class AccountMapEntry:
    ad_account_id: str
    page_id: str | None = None
    multilogin_instance: str = "A"
    folder_id: str | None = None
    profile_id: str | None = None
    proxy_type: str | None = None
    proxy_host: str | None = None
    proxy_port: str | None = None
    proxy_user: str | None = None
    proxy_pass: str | None = None
    # Facebook Page display name — used only by the Campaign Builder's visual
    # ad preview (Feed/Reels mockup), not part of the real publish flow.
    page_name: str | None = None
    # Which country this account is worked in. Informational: the dashboard
    # groups by it and pre-fills it when an account is connected from inside a
    # country section. The CSV has carried this column all along without
    # anything reading it.
    country: str | None = None
    # Tracking link, pixel and domain used to live ONLY in the Accounts sheet of
    # Upload FB.xlsx. An account connected on the dashboard in one click was
    # therefore unusable until someone also added a row to that workbook by
    # hand — and the only sign of it was a refusal to save the tracking link,
    # long after the account looked fully configured. These columns let the
    # machine's own map answer instead; configured local values now win over
    # legacy workbook values, including a deliberately cleared tracking link.
    tracking_link: str | None = None
    pixel_id: str | None = None
    domain: str | None = None
    # Distinguishes a deliberately cleared local link from an unconfigured one.
    tracking_link_set: bool = False
    # ACL-3225: a tracking link per country of the account ({country_key: url}, the local
    # ``tracking_links`` column). A country without its own entry reads ``tracking_link`` as before.
    tracking_links: dict = field(default_factory=dict, hash=False, compare=False)
    # ACL-3225 review S1: the cell was there but could not be read, so every country falls back to
    # ``tracking_link``; the builder block says so instead of "✓ Saved tracking link".
    tracking_links_unreadable: bool = field(default=False, hash=False, compare=False)


def parse_tracking_links(cell) -> dict | None:
    """ACL-3225: the ``tracking_links`` cell as ``{country_key: url}``; ``{}`` when empty, ``None`` when unreadable.

    Review S2: two entries that name one country with different links are unreadable too — keeping one
    would let the next rewrite (a save, the link repair) drop the other for good."""
    text = (cell or "").strip() if isinstance(cell, str) or cell is None else None
    if text is None:
        return None
    if not text:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        return None
    from src.analysis_agent.country_names import link_country_key

    # keys are read as country keys, so a hand-edited {"mx": …} or {"Mexico": …} is still found (review F5)
    out: dict = {}
    for k, v in value.items():
        key = link_country_key(k)
        if not key:
            continue
        if key in out and out[key] != v.strip():
            _LOG.warning("ACL-3225: two tracking_links entries name country %s with different links; the cell "
                         "is treated as unreadable", key)
            return None
        out.setdefault(key, v.strip())
    return out


def own_country_link(entry, country) -> str | None:
    """ACL-3225: the row's own link for ``country`` (``""`` = cleared on purpose), or None when it has none."""
    links = (getattr(entry, "tracking_links", None) or {}) if entry is not None else {}
    if not (country and links):
        return None
    from src.analysis_agent.country_names import link_country_key

    return links.get(link_country_key(country))


def link_for_country(entry, country) -> str | None:
    """ACL-3225 (D3): the country's own link when the row has one (``""`` = cleared on purpose),
    otherwise the account's legacy ``tracking_link``, exactly as it was read before."""
    if entry is None:
        return None
    own = own_country_link(entry, country)
    return own if own is not None else getattr(entry, "tracking_link", None)


def _rule_split(name: str):
    from src.analysis_agent.account_names import rule_split

    return rule_split(name)


def same_name_row(names, label: str) -> str:
    """ACL-3657: the row that is ``label`` apart from letter case and the number of spaces, or "".

    The exact row first, then one differing in case only. Several rows that differ in spaces only are not guessed at."""
    from src.web.user_assign import name_key

    name = (label or "").strip()
    names = list(names)
    if name in names:
        return name
    folded = name.casefold()
    own = [n for n in names if str(n).strip().casefold() == folded]
    if own:
        return own[0]
    spaced = [n for n in names if name_key(str(n)) == name_key(name)]
    return spaced[0] if len(spaced) == 1 else ""


def map_name_for(names, label: str) -> str:
    """ACL-3075: the map row name that holds ``label``'s data, or "".

    Its own row first (exact, then ignoring case). A label without an own row uses
    the single row equal to it by an explicit name rule (config/account_name_rules.json,
    e.g. ``FacebookMKTOBFM034`` = ``KLD_BFM_034``): one Facebook account listed under
    two names. Two different rule-equal rows — no guess, "".
    """
    name = (label or "").strip()
    if not name:
        return ""
    names = list(names)
    own = same_name_row(names, name)
    if own:
        return own
    folded = name.casefold()
    # A label with a country/asset tail ("FacebookMKTOBFM021 EC"): the account's own name is its first word.
    first = name.split()[0].casefold()
    own = [n for n in names if str(n).strip().casefold() == first]
    if own and first != folded:
        return own[0]
    hit = _rule_split(name)
    if not hit:
        return ""
    same = sorted({n for n in names if _rule_split(n) == hit})
    return same[0] if len(same) == 1 else ""


def alias_conflict(map_data: dict[str, "AccountMapEntry"], label: str) -> str:
    """ACL-3075: a message when map rows of one account (equal by an explicit name rule) name
    different ad accounts. Checked for every label of that account — with or without a
    country/asset tail — so a disagreement is reported, never settled by picking one.
    """
    hit = _rule_split(label)
    if not hit:
        return ""
    acts = {n: (map_data[n].ad_account_id or "") for n in map_data if _rule_split(n) == hit}
    if len({a for a in acts.values() if a}) < 2:
        return ""
    listed = ", ".join(f"{n} {a or '(none)'}" for n, a in sorted(acts.items()))
    return (f"Map rows of one account have different ad_account_id: {listed}. "
            "Keep one ad account in these rows.")


def identity_verdict(map_data: dict[str, "AccountMapEntry"], label: str) -> tuple[str, str]:
    """ACL-3075 (owner: only a warning): ("", "") | ("warning", text) | ("error", text).

    Rule-equal rows that name different ad accounts are a warning naming the row publishing
    uses — the row with the label's own name. Without an own row and with two such rows ACL
    cannot tell which one to use: that stays an error.
    """
    hit = _rule_split(label)
    if not hit:
        return "", ""
    acts = {n: (map_data[n].ad_account_id or "") for n in map_data if _rule_split(n) == hit}
    if len({a for a in acts.values() if a}) < 2:
        return "", ""
    listed = ", ".join(f"{n} {a or '(none)'}" for n, a in sorted(acts.items()))
    own = map_name_for(map_data, label)
    if not own:
        return "error", (f"Map rows of one account have different ad_account_id: {listed}, and none is named "
                         f"{(label or '').split()[0]}, so ACL cannot tell which one to publish with. "
                         "Keep one ad account in these rows.")
    return "warning", (f"Map rows of one account have different ad_account_id: {listed}. "
                       f"Publishing uses {own} {acts.get(own) or '(none)'}.")


class AccountMap(dict):
    """Map rows by name; a lookup by an equal name under an explicit rule finds the row too.

    Iteration and ``len`` stay the map's own rows, so nothing is listed twice.
    """

    def _alias(self, key):
        if not isinstance(key, str) or dict.__contains__(self, key):
            return None
        name = map_name_for(self.keys(), key)
        return name or None

    def __missing__(self, key):
        name = self._alias(key)
        if name is None:
            raise KeyError(key)
        return dict.__getitem__(self, name)

    def __contains__(self, key) -> bool:
        return dict.__contains__(self, key) or self._alias(key) is not None

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


def load_ad_account_map(path: str | Path) -> dict[str, AccountMapEntry]:
    """Load named rows, including profiles waiting for an ad-account number.

    Consumers that read or build campaigns must validate their required fields.
    """
    p = Path(path)
    if not p.is_file():
        return AccountMap()

    out: dict[str, AccountMapEntry] = AccountMap()
    with p.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            name = (row.get("account_name") or row.get("account") or "").strip()
            act = (row.get("ad_account_id") or row.get("act_id") or "").strip()
            page_id = (row.get("page_id") or row.get("facebook_page_id") or "").strip() or None
            if not name:
                continue
            if act and not act.startswith("act_"):
                act = f"act_{act.lstrip('act_')}"
            ml_instance = (row.get("multilogin_instance") or row.get("ml_instance") or "A").strip().upper()
            link_set = (row.get("tracking_link_set") or "").strip().lower() in {"1", "true"}
            tracking_link = (row.get("tracking_link") if link_set else row.get("tracking_link") or row.get("link")) or ""
            links = parse_tracking_links(row.get("tracking_links"))
            links_unreadable = links is None
            if links_unreadable:
                if name not in _UNREADABLE_LOGGED:
                    _UNREADABLE_LOGGED.add(name)
                    _LOG.warning("ACL-3225: the tracking_links cell of %s cannot be read; every country uses the "
                                 "account link until it is fixed", name)
                links = {}
            out[name] = AccountMapEntry(
                ad_account_id=act,
                page_id=page_id,
                multilogin_instance=ml_instance if ml_instance in ("A", "B") else "A",
                folder_id=(row.get("folder_id") or row.get("multilogin_folder_id") or "").strip() or None,
                profile_id=(row.get("profile_id") or row.get("multilogin_profile_id") or "").strip() or None,
                proxy_type=(row.get("proxy_type") or "").strip() or None,
                proxy_host=(row.get("proxy_host") or "").strip() or None,
                proxy_port=(row.get("proxy_port") or "").strip() or None,
                proxy_user=(row.get("proxy_user") or row.get("proxy_username") or "").strip() or None,
                proxy_pass=(row.get("proxy_pass") or row.get("proxy_password") or "").strip() or None,
                page_name=(row.get("page_name") or "").strip() or None,
                country=(row.get("country") or "").strip() or None,
                tracking_link=tracking_link.strip() or None,
                pixel_id=(row.get("pixel_id") or row.get("pixel") or "").strip() or None,
                domain=(row.get("domain") or "").strip() or None,
                tracking_link_set=link_set,
                tracking_links=links,
                tracking_links_unreadable=links_unreadable,
            )
    return out


def resolve_account_entry(map_data: dict[str, AccountMapEntry], sheet_name: str) -> AccountMapEntry | None:
    name = (sheet_name or "").strip()
    if not name:
        return None
    own = map_name_for(map_data, name)  # own row or the rule-equal one (ACL-3075)
    if own:
        return map_data[own]
    lower = name.lower()
    candidates = [entry for key, entry in map_data.items()
                  if lower in key.lower() or key.lower() in lower]
    return candidates[0] if len(candidates) == 1 else None
