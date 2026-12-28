"""ACL-3555: what Raise budget, Stop and Duplicate of a Home row work with.

A row of Home is statistics: account and ad set name, no Meta id. `target` joins it with the saved campaign list of the
account and only the viewer's own rows are answered; the change itself goes through the existing campaign commands
(preview, confirmation, result). `duplicate` gives the Builder card of the best known source: the composition saved by
ACM, then the one collected from Meta, then the statistics and the ad set name. Nothing here reads or writes Meta and
no profile is opened.
"""
from __future__ import annotations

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


def target(country: str, account: str, adset: str) -> tuple[int, dict]:
    return _answer(_target, country, account, adset)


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

def _saved(account: str, adset: str) -> tuple[list[str], list[tuple[Any, dict]]]:
    """(saved labels of the account, every ad set of this name in them that still exists)."""
    from src.analysis_agent import account_names, campaign_inventory as ci

    saved = ci.saved_accounts()
    labels = [a for a in saved if a.casefold() == account.casefold()] or [
        a for a in saved if account_names.account_key(a) == account_names.account_key(account)]
    name, found = ci.norm_name(adset), []
    for label in labels:
        snap = ci.get_snapshot(label)
        for a in snap.adsets if snap is not None else []:
            if ci.norm_name(a.get("name")) == name and a.get("effective_status") not in _GONE:
                found.append((snap, a))
    return labels, found


def _target(country: str, account: str, adset: str) -> dict:
    from src.analysis_agent import campaign_inventory as ci

    row = _row(country, account, adset)
    if not row["mine"]:
        raise _Refused(403, NOT_YOURS)
    labels, found = _saved(account.strip(), adset)

    def none(reason: str) -> dict:
        return {"ok": False, "account": labels[0] if len(labels) == 1 else account.strip(), "reason": reason}

    if len(labels) > 1 or len(found) > 1:
        return none("Several campaigns match this name, so nothing was changed. Open the account and choose there.")
    if not found:
        return none("This campaign is not in the saved data of the account, so nothing was changed. "
                    "Open the account and refresh it.")
    _require_own_account(labels[0])
    snap, obj = found[0]
    campaign = next((c for c in snap.campaigns if str(c.get("id")) == str(obj.get("campaign_id"))), None)
    budget, level, owner = ci._budget(obj, "adset", snap.currency, campaign), "adset", obj  # noqa: SLF001
    if budget["kind"] in ("inherited", "none") and campaign is not None:
        budget, level, owner = ci._budget(campaign, "campaign", snap.currency, None), "campaign", campaign  # noqa: SLF001
    return {
        "ok": True, "account": labels[0], "currency": snap.currency,
        "stop": {"level": "adset", "id": str(obj.get("id")), "running": obj.get("status") != "PAUSED"},
        "budget": ({"level": level, "id": str(owner.get("id")), "kind": budget["kind"], "amount": budget["amount"],
                    "shared": level == "campaign" and sum(
                        str(a.get("campaign_id")) == str(owner.get("id")) and a.get("effective_status") not in _GONE
                        for a in snap.adsets) > 1}
                   if budget["kind"] in ("daily", "lifetime") else None),
    }


# -- duplicate ----------------------------------------------------------------

def _match(files: Any, ref: str, name: str, md5: str, image: bool) -> Optional[str]:
    """The library file that certainly is the original: proven by link or content, or the only one of this full name."""
    if files is None:
        return None
    exact = files.exact(ref) if ref else None
    named = files.names.get(name.casefold(), []) if name else []
    if md5:
        for found in dict.fromkeys([exact, *named] if exact else named):
            if files._same(found[0], md5, True):  # noqa: SLF001
                return found[0]
    found = [exact] if exact else named
    if len(found) != 1 or (image and md5 and files._same(found[0][0], md5, True) is False):  # noqa: SLF001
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
            image = str(fields.get(f"ad_{i}_creative_type") or "").casefold() != "video"
            found = _match(files, ref, name, "" if vertical else str(data.get("file_md5") or "").lower(), image)
            fields[key] = found or ""
            missing[:] = [k for k in missing if k != key]
            if found is None:
                missing.append(key)
                number = str(ad.name).split(" - ", 1)[0].strip() if ad is not None and ad.label else ""
                label = name or (hint if x.campaign_id == "1" else number or hint)
                if label:
                    names[key] = label
    return names




def _hub(path: str, key: str) -> Optional[dict]:
    from src.web import my_buyers

    status, data = my_buyers._call(my_buyers._transport(), "GET", path, key)  # noqa: SLF001
    return data if status == 200 and isinstance(data, dict) else None


def _saved_launches(country: str, account: str, adset: str, mine: bool) -> list[bb.Launch]:
    """Saved compositions that have an ad set of this name in this account, one per campaign. Which record stands
    for a campaign is the rule of Best builds (ACL-3559): a collected one only of the account that has its statistics."""
    from src.analysis_agent import account_names, campaign_inventory as ci
    from src.web import best_builds as page, cache, user_accounts

    key = user_accounts.load_key()
    code = link_country_key(country)
    name, wanted = ci.norm_name(adset), account_names.account_key(account)

    def same(x: bb.Launch) -> bool:
        return account_names.account_key(x.account) == wanted and any(ci.norm_name(s.name) == name for s in x.adsets)

    data = _hub("/v1/build-history?" + urlencode([("country", n) for n in dict.fromkeys([country.casefold(), code.casefold()])]
                                                 + [("from", "2024-01-01"), ("to", "2099-12-31")]), key) or {}
    email = user_accounts._email_of(key)  # noqa: SLF001
    found = page._launches(data, page._own_records(email), email, code)  # noqa: SLF001

    def standing() -> list[bb.Launch]:
        return [x for x in bb.merge(found, page.rows_of(cache.loaded_statistics(), code)) if same(x)]

    if not mine or any(same(x) for x in found):
        return standing()
    # The person's own campaign: its id is in the saved list, so the record can be asked for by id.
    for campaign in {str(a.get("campaign_id")) for _snap, a in _saved(account, adset)[1] if a.get("campaign_id")}:
        listed = _hub("/v1/builds?" + urlencode({"campaign_id": campaign}), key) or {}
        for item in (listed.get("builds") or [])[:5]:      # one per ad account that claims the campaign
            got = _hub("/v1/builds/" + quote(str(item.get("build_id") or ""), safe=""), key) or {}
            if isinstance(got.get("build"), dict):
                x = page.from_record(str(got.get("person") or ""), got["build"])
                if x is not None:
                    found.append(x)
    return standing()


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
    from src.web import best_builds as page

    row = _row(country, account, adset)
    _require_own_account(to.strip())
    account = account.strip()
    try:
        found = _saved_launches(country.strip(), account, adset, row["mine"])
    except Exception:  # noqa: BLE001 - the card still opens from the statistics
        log.warning("Home duplicate: saved compositions were not read", exc_info=True)
        found = []
    several = len(found) > 1
    check: list[str] = []
    if found and not several:
        x = found[0]
        source = FROM_META if x.collected else FROM_ACM
    else:
        x = _from_name(account, adset, row["creative"])
        source = SEVERAL if several else MORE_AFTER_MINE if row["mine"] else MORE_AFTER_THEIRS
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
            "currency": currency, "names": names}
