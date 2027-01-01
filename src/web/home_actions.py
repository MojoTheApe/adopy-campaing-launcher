"""ACL-3555: what Raise budget, Stop and Duplicate of a Home row work with.

A row of Home is statistics: account and ad set name, no Meta id. `target` joins it with the saved campaign list of the
account and only the viewer's own rows are answered; the change itself goes through the existing campaign commands
(preview, confirmation, result). `duplicate` gives the Builder card of the best known source: the composition saved by
ACM, then the one collected from Meta, then the statistics and the ad set name. Nothing here reads or writes Meta and
no profile is opened.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any, Optional
from urllib.parse import quote, urlencode

from src.analysis_agent import best_builds as bb
from src.analysis_agent.country_names import link_country_key
from src.web import company_traffic as ct

log = logging.getLogger(__name__)

NOT_YOURS = "Only your own campaigns can be changed here."
NOT_YOUR_ACCOUNT = "Choose one of your own accounts."
NO_ROW = "This campaign is not in the statistics any more. Refresh the page."
FAILED = "This did not work. Try again in a minute."

FROM_ACM = "From a saved ACM build."
FROM_META = "Collected from Meta."
_STATS_ONLY = "Only statistics are known. "
MORE_AFTER_THEIRS = _STATS_ONLY + "More appears after the owner of the account refreshes it."
MORE_AFTER_MINE = _STATS_ONLY + "More appears after you refresh the account."
SEVERAL = _STATS_ONLY + "Several campaigns have this name, so none was copied."
#: ACL-3652: the tabs of an account say the same first sentence (static/company_traffic.js).
INCOMPLETE = "The campaign history is incomplete: older campaigns are not loaded."
_NOT_IN_PART = INCOMPLETE + " This campaign was not found in the loaded part. "
NOT_FOUND_IN_PART = _NOT_IN_PART + _STATS_ONLY.strip()
MINE_NOT_FOUND_IN_PART = _NOT_IN_PART + MORE_AFTER_MINE
UNSURE_IN_PART = INCOMPLETE + " A campaign with this name was found, but it may be another one, so it was not copied."
NOT_LOADED = "The saved composition could not be loaded. " + _STATS_ONLY.strip().rstrip(".") + "."

_GONE = ("DELETED", "ARCHIVED")


class _Refused(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status = status


def _answer(fn, *args) -> tuple[int, dict]:
    """(HTTP status, JSON) of one request. Blocking."""
    from src.web import operational_auth

    try:
        refusal = ct._refusal()  # noqa: SLF001 - the same sign-in rule as the list the row came from
        return refusal if refusal is not None else (200, fn(*args))
    except _Refused as exc:
        return exc.status, {"error": str(exc)}
    except operational_auth.Denied as exc:
        return exc.status, {"error": str(exc)}
    except Exception:  # noqa: BLE001 - a short line for the person, the reason goes to the log
        log.exception("Home action was not prepared")
        return 500, {"error": FAILED}


def target(country: str, account: str, adset: str, ref: str = "") -> tuple[int, dict]:
    """``ref``: the Hub assignment of a team account, from the page of its lead (ACL-3635)."""
    return _answer(_target, country, account, adset, ref.strip())


def duplicate(country: str, account: str, adset: str, to: str) -> tuple[int, dict]:
    return _answer(_duplicate, country, account, adset, to)


# -- the statistics row -------------------------------------------------------

def _row(country: str, account: str, adset: str) -> dict:
    """The statistics of one launch: whose it is now, and its asset."""
    from src.web import cache
    from src.web.buyer import default_cm

    df = cache.loaded_statistics()
    if df is None or df.empty or not adset.strip():
        raise _Refused(404, NO_ROW)

    def text(column: str):
        return df[column].fillna("").astype(str).str.strip()

    part = df[(text("Country Final") == country.strip()) & (text("Account Alias") == account.strip())
              & (text("Adset Name") == adset.strip())]
    if part.empty:
        raise _Refused(404, NO_ROW)
    if "Date" in part.columns:
        part = part.sort_values("Date", kind="stable")
    last = part.iloc[-1]
    viewer = (default_cm() or "").strip().casefold()
    offer = last.get("Offer")
    title = ""
    if "Ad Title" in part.columns:
        spent = part.groupby(part["Ad Title"].fillna("").astype(str).str.strip())["$ Spend"].sum()
        spent = spent[spent.index != ""]
        title = str(spent.idxmax()) if len(spent) else ""
    return {"mine": bool(viewer) and str(last.get("CM") or "").strip().casefold() == viewer,
            "asset": offer.strip() if isinstance(offer, str) else "",
            "creative": title.split(" - ", 1)[0].strip()}


def _require_own_account(label: str) -> None:
    """The account a change or a new card belongs to is the person's own, whatever their role."""
    from config.paths import get_ad_account_map_path
    from src.analysis_agent import account_names
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map
    from src.web import operational_auth as auth, web_child

    if web_child.is_web_child():
        grant = auth.account(label, projection=False)
        if grant.owner != grant.actor:
            raise _Refused(403, NOT_YOUR_ACCOUNT)
        return
    known = {account_names.account_key(name) for name in load_ad_account_map(get_ad_account_map_path())}
    if account_names.account_key(label) not in known:
        raise _Refused(403, NOT_YOUR_ACCOUNT)


# -- the saved campaign list --------------------------------------------------

def _saved(account: str, adset: str) -> tuple[list[str], list[str], list]:
    from src.analysis_agent import campaign_inventory as ci

    return ct.saved_for(account, adset, list(ci.saved_accounts()))


def _team_saved(ref: str, account: str, adset: str) -> tuple[list[str], list[str], list]:
    """`_saved` of a member's account; the gateway asks the Hub about the right every time."""
    from src.web import team_accounts

    snap = team_accounts.saved_list(ref, account)
    if snap is None:
        return [account], [account], []
    name = ct.compared_name(adset)
    return [snap.account], [], [(snap.account, snap, a) for a in snap.adsets
                                if ct.compared_name(a.get("name")) == name and a.get("effective_status") not in _GONE]


def _target(country: str, account: str, adset: str, ref: str = "") -> dict:
    from src.analysis_agent import campaign_inventory as ci

    row = _row(country, account, adset)
    if not row["mine"] and not ref:
        raise _Refused(403, NOT_YOURS)
    team = not row["mine"]
    labels, missing, found = _team_saved(ref, account.strip(), adset) if team else _saved(account.strip(), adset)

    def none(reason: str) -> dict:
        return {"ok": False, "account": labels[0] if len(labels) == 1 else account.strip(), "reason": reason}

    if len(labels) > 1 and missing:
        return none(f"It is not clear which account this campaign is in, so nothing was changed. "
                    f"Refresh {', '.join(missing)} and try again.")
    if len(found) > 1:
        return none("Several campaigns match this name, so nothing was changed. Open the account and choose there.")
    if not found:
        return none("This campaign is not in the saved data of the account, so nothing was changed. " +
                    ("It appears after the buyer refreshes the account." if team else "Open the account and refresh it."))
    label, snap, obj = found[0]
    if not team:
        _require_own_account(label)
    campaign = next((c for c in snap.campaigns if str(c.get("id")) == str(obj.get("campaign_id"))), None)
    budget, level, owner = ci._budget(obj, "adset", snap.currency, campaign), "adset", obj  # noqa: SLF001
    if budget["kind"] in ("inherited", "none") and campaign is not None:
        budget, level, owner = ci._budget(campaign, "campaign", snap.currency, None), "campaign", campaign  # noqa: SLF001
    return {
        "ok": True, "account": label, "currency": snap.currency,
        "stop": {"level": "adset", "id": str(obj.get("id")), "name": str(obj.get("name") or ""),
                 "running": obj.get("status") != "PAUSED"},
        "budget": ({"level": level, "id": str(owner.get("id")), "name": str(owner.get("name") or ""),
                    "kind": budget["kind"], "amount": budget["amount"],
                    "shared": level == "campaign" and sum(
                        str(a.get("campaign_id")) == str(owner.get("id")) and a.get("effective_status") not in _GONE
                        for a in snap.adsets) > 1}
                   if budget["kind"] in ("daily", "lifetime") else None),
    }


# -- duplicate ----------------------------------------------------------------

def _match(files: Any, ref: str, name: str, md5: str) -> Optional[str]:
    """The library file that certainly is the original: proven by link or content, or the only one of this full name."""
    if files is None:
        return None
    if ref.startswith(("shared:", "gdrive:")):         # a further folder or an own Drive (ACL-3517, ACL-3521)
        own = files.find(ref, "", "", md5)
        if own is not None:
            return own[0]
    exact = files.exact(ref) if ref else None
    named = files.names.get(name.casefold(), []) if name else []
    if md5:
        for found in dict.fromkeys([exact, *named] if exact else named):
            if files._same(found[0], md5, True):  # noqa: SLF001
                return found[0]
    found = [exact] if exact else named
    if len(found) != 1 or (md5 and files._same(found[0][0], md5, True) is False):  # noqa: SLF001
        return None
    return found[0][0]


def _creatives(x: bb.Launch, form: dict, missing: list[str], files: Any, hint: str) -> dict[str, str]:
    """Choose the creative files in the current library. Returns {field: name of the original} of those not chosen."""
    from src.web import best_builds as page

    fields, names = form["fields"], {}
    saved = page._saved_form(x) is not None  # noqa: SLF001
    ads = [ad for s in x.adsets for ad in s.ads]
    numbered = {(int(a.data["index"]) - 1 if saved and str(a.data.get("index") or "").isdigit() else i): a
                for i, a in enumerate(ads)}
    for i in range(int(fields.get("ad_count") or 0)):
        ad = numbered.get(i)
        data = ad.data if ad is not None else {}
        for part, vertical in (("creative_file", False), ("creative_file_vertical", True)):
            key = f"ad_{i}_{part}"
            ref = str(fields.get(key) or "") or str(data.get("vertical_file" if vertical else "file_ref") or "")
            name = "" if vertical else str(data.get("file") or "")
            name = page._file_name(name or ("" if ref.startswith("drive:") else ref))  # noqa: SLF001
            if vertical and not ref:
                continue
            found = _match(files, ref, name, "" if vertical else str(data.get("file_md5") or "").lower())
            fields[key] = found or ""
            missing[:] = [k for k in missing if k != key]
            if found is None:
                missing.append(key)
                number = str(ad.name).split(" - ", 1)[0].strip() if ad is not None and ad.label else ""
                label = name if vertical else name or (hint if x.campaign_id == "1" else number or hint)
                if label:
                    names[key] = label
    return names




class _Unread(Exception):
    """The Hub did not answer: not the same as having nothing saved."""


def _hub(path: str, key: str) -> dict:
    from src.web import my_buyers

    status, data = my_buyers._call(my_buyers._transport(), "GET", path, key)  # noqa: SLF001
    if status != 200 or not isinstance(data, dict):
        raise _Unread(path.split("?")[0])
    return data


def _saved_launches(country: str, account: str, adset: str, mine: bool, rows: list[bb.Row]) -> tuple[list[bb.Launch], bool, bool]:
    """(saved compositions that have an ad set of this name in this account, one per campaign; whether the read
    failed; whether a campaign can be missing because the Hub gave only a part of its history). The history is the one
    the tabs of the account are drawn from (ACL-3652). Which record stands for a campaign is the rule of Best builds
    (ACL-3559): a collected one only of the account that has its statistics."""
    from src.analysis_agent import account_names, campaign_inventory as ci
    from src.web import account_contents, best_builds as page, user_accounts

    key = user_accounts.load_key()
    code = link_country_key(country)
    name, wanted = ci.norm_name(adset), account_names.account_key(account)

    def same(x: bb.Launch) -> bool:
        return account_names.account_key(x.account) == wanted and any(ci.norm_name(s.name) == name for s in x.adsets)

    failed, data = False, {}
    try:
        data = account_contents.country_history(country, key, again=True)
    except _Unread:
        failed = True
    email = user_accounts._email_of(key)  # noqa: SLF001
    found = page._launches(data, page._own_records(email), email, code)  # noqa: SLF001
    if mine and not any(same(x) for x in found):
        # The person's own campaign: its id is in the saved list, so the record can be asked for by id.
        for campaign in _saved_ids(account, adset):
            try:
                listed = _hub("/v1/builds?" + urlencode({"campaign_id": campaign}), key)
                for item in (listed.get("builds") or [])[:5]:      # one per ad account that claims the campaign
                    got = _hub("/v1/builds/" + quote(str(item.get("build_id") or ""), safe=""), key)
                    if isinstance(got.get("build"), dict):
                        x = page.from_record(str(got.get("person") or ""), got["build"])
                        if x is not None:
                            found.append(x)
            except _Unread:
                failed = True
    standing = [x for x in bb.merge(found, rows) if same(x)]
    return standing, failed and not standing, data.get("truncated") is True and (
        bool(standing) or not (mine and _saved_ids(account, adset)))        # asked for by id: the rest does not matter


def _saved_ids(account: str, adset: str) -> set[str]:
    """The campaigns of this ad set in the own saved list."""
    return {str(a.get("campaign_id")) for _l, _s, a in _saved(account, adset)[2] if a.get("campaign_id")}


def _proven(x: bb.Launch, account: str, adset: str, mine: bool, rows: list[bb.Row]) -> bool:
    """The campaign id says that this is the campaign, not only its name: a newer one can be missing in a cut history."""
    from src.analysis_agent import account_names, campaign_inventory as ci

    name, wanted = ci.norm_name(adset), account_names.account_key(account)
    ids = (_saved_ids(account, adset) if mine else set()) or {
        r.campaign_id for r in rows if ci.norm_name(r.adset) == name and account_names.account_key(r.account) == wanted}
    return ids == {x.campaign_id}


def _the_only_campaign(x: bb.Launch, account: str, adset: str, mine: bool, rows: list[bb.Row]) -> bool:
    """No other campaign can be the one of this row: by its records, its statistics and the own saved list."""
    from src.analysis_agent import account_names

    name, wanted = bb.norm(adset), account_names.account_key(account)
    ours = [r for r in rows if bb.norm(r.adset) == name and account_names.account_key(r.account) == wanted]
    ids = {x.campaign_id, *(r.campaign_id for r in ours if r.campaign_id)}
    if mine:
        ids |= _saved_ids(account, adset)
    if len(ids) > 1:
        return False
    # Statistics without an id and older than the publication are of another campaign (the rule of Best builds).
    related = [r for r in rows if bb.norm(r.adset) == name or r.campaign_id == x.campaign_id]
    return bb._Matcher([x], related).rows(x) is not None  # noqa: SLF001


def _from_name(account: str, adset: str, creative: str = "") -> bb.Launch:
    """A card from the statistics alone: what the ad set name says, one empty ad."""
    from datetime import date

    from src.web import best_builds as page
    from src.web.adset_helpers import parse_adset_for_builder

    parsed = parse_adset_for_builder(adset)
    interest = parsed["targeting"]
    words = interest["raw"] if interest["matched"] else ""      # an unknown word of a name is not a targeting
    system = {"ios": "iOS", "android": "Android"}.get(str(parsed["device"] or "").casefold(), "All")
    ad_set = {"name": adset, "interest_groups": [[words]] if words and words.casefold() != "wide" else [],
              "age_min": parsed["age"], "os": system, "ads": [{"name": creative or "Ad 1"}]}
    return page.from_record("", {"account_name": account, "published_at": date.today().isoformat(),
                                 "campaign": {"id": "1", "name": adset}, "ad_sets": [ad_set]})


def _duplicate(country: str, account: str, adset: str, to: str) -> dict:
    from src.analysis_agent.bi_compare import currency_code
    from src.web import best_builds as page, cache

    row = _row(country, account, adset)
    _require_own_account(to.strip())
    account = account.strip()
    found, failed, cut, several, unsure = [], False, False, False, False
    try:
        rows = page.rows_of(cache.loaded_statistics(), link_country_key(country.strip()))
        found, failed, cut = _saved_launches(country.strip(), account, adset, row["mine"], rows)
        several = len(found) > 1 or bool(found) and not _the_only_campaign(found[0], account, adset, row["mine"], rows)
        unsure = cut and bool(found) and not several and not _proven(found[0], account, adset, row["mine"], rows)
    except Exception:  # noqa: BLE001 - the card still opens from the statistics
        log.warning("Home duplicate: saved compositions were not read", exc_info=True)
        found, failed, cut = [], True, False
    check: list[str] = []
    if found and not several and not unsure:
        x = found[0]
        source = FROM_META if x.collected else FROM_ACM
    else:
        x = _from_name(account, adset, row["creative"])
        source = (NOT_LOADED if failed else SEVERAL if several else UNSURE_IN_PART if unsure
                  else (MINE_NOT_FOUND_IN_PART if row["mine"] else NOT_FOUND_IN_PART) if cut
                  else MORE_AFTER_MINE if row["mine"] else MORE_AFTER_THEIRS)
    files = page.library()
    if files is not None:
        files.left = float("inf")
    form, missing = page.form_of(x, row["asset"] if x.campaign_id == "1" else (x.assets[0] or row["asset"]), None)
    names = _creatives(x, form, missing, files, row["creative"])
    fields = form["fields"]
    for name in fields:
        if name.endswith(("tracking_link", "_url")) or name == "link":
            fields[name] = ""                               # the landing link of another person is never filled in
    if x.campaign_id == "1":
        check = [k for k in ("os", "age", "targeting") if fields.get(k) and not (k == "os" and fields[k] == "All")]
    for i in range(int(fields.get("ad_count") or 0)):
        if fields.get(f"ad_{i}_text_mode") == "typed":
            missing += [f"ad_{i}_{part}1" for part in ("tbody", "thead") if not fields.get(f"ad_{i}_{part}1")]
    currency = ""
    if x.campaign_id != "1":
        spec = x.data.get("spec") if x.restored else None
        raw = spec.get("currency") if spec is not None else ((x.data.get("campaign") or {}).get("budget") or {}).get("currency")
        currency = currency_code(raw) or ""
    return {"form": form, "missing": list(dict.fromkeys(missing)), "check": check, "source": source,
            "currency": currency, "names": names, "failed": failed,
            # ACL-3632: which saved campaign was copied ("" = none), so two of its ad sets make one card.
            "campaign": hashlib.sha256(f"campaign\n{x.campaign_id}".encode("utf-8")).hexdigest()[:12] if x.campaign_id != "1" else "",
            "name": x.name if x.campaign_id != "1" else ""}
