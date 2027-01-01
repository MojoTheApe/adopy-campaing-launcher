"""ACL-3559: what campaigns that were not published from ACM consist of, saved on the Hub as a build record.

After a refresh the person started, this reads in the account's already open profile (never starting one, GET only,
a few batched calls with a hard
ceiling per refresh, the profile lock free between batches) the ad sets and ads of campaigns that changed since the last read, and queues one record per
campaign in the outbox of ACL-3532 (`source: "meta"`). The refresh result is already kept by then: nothing here
changes it. A Meta stop ends the read at once; the rest waits for the next refresh.

What belongs to the source account (custom audiences, lookalikes, Lead forms, Page, pixel, Instagram) and what the
Builder cannot express is only named in `missing_fields`. The landing link is never copied.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from config import paths
from src.fb_api.targeting_resolver import SEARCH_LOCALE
from src.web import build_fields, build_records as br, user_accounts as ua

log = logging.getLogger(__name__)

BATCH = 25                  # campaigns in one ad set / ad request
BATCH_ADS = 200             # and no more ads than this by the refresh list
HASHES = 50                 # image hashes in one request
VIDEO_PAGES = 3             # pages of 100 videos read once for their titles
ID_CHUNK = 200              # campaign ids in one Hub question
MAX_REQUESTS = 25           # Meta requests of one refresh; the rest waits for the next one
MAX_SECONDS = 60            # no new request after this long
BETWEEN_S = 1.0             # the profile lock is free this long between two batches
REFUSED_CODES = (3, 10, 100, *range(200, 300))     # the same request would be refused again
TOO_MUCH = 1                # "reduce the amount of data", and Meta's general unknown error
CODE1_LIMIT = 3             # that many in a row end the read and pause the account
PAUSE_S = 3600              # the first pause; doubled until a batch succeeds
MAX_PAUSE_S = 86400
#: What Meta applies by itself; anything else is a choice the Builder cannot express.
_DEFAULT_ATTRIBUTION = {("CLICK_THROUGH", 7), ("VIEW_THROUGH", 1)}

CAMPAIGN_PART = ("campaign{id,name,objective,special_ad_categories,daily_budget,lifetime_budget,bid_strategy,"
                 "created_time}")
ADSET_FIELDS = ("id,name,campaign_id,daily_budget,lifetime_budget,bid_strategy,bid_amount,optimization_goal,"
                "billing_event,destination_type,promoted_object,targeting,start_time,end_time,adset_schedule,attribution_spec,"
                + CAMPAIGN_PART)
AD_FIELDS = ("id,name,campaign_id,adset_id,creative{id,instagram_user_id,object_story_spec,asset_feed_spec,body,title,"
             "image_hash,video_id,call_to_action_type}")
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "acl-meta-compositions")
_INTERESTS = ("interests", "behaviors", "work_positions", "work_employers", "education_schools", "education_majors")
#: Targeting keys that are read above or carry no choice of the buyer.
_KNOWN_TARGETING = {"geo_locations", "age_min", "age_max", "genders", "locales", "publisher_platforms",
                    "facebook_positions", "instagram_positions", "device_platforms", "user_os", "flexible_spec",
                    "targeting_automation", "custom_audiences",
                    "excluded_custom_audiences"}
_OS_RE = re.compile(r"(iOS|Android)(?:_ver_([0-9]+(?:\.[0-9]+)*)_and_above)?$", re.I)

_lock = threading.Lock()
_running: set[str] = set()


# -- what was already read ------------------------------------------------------

def _store_path() -> Path:
    return Path(paths.get_local_config_dir()) / "composition_read.json"


def _store() -> dict:
    try:
        data = json.loads(_store_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(section: str, values: dict) -> None:
    if not values:
        return
    with _lock:
        data = _store()
        data[section] = {**(data.get(section) or {}), **values}
        path = _store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        paths._atomic_write(path, json.dumps(data, ensure_ascii=False).encode("utf-8"))  # noqa: SLF001


def _shared_strategy(adsets: list[dict]) -> str:
    """ACL-3693: стратегия, одна у всех ad set кампании; разные или пустая хоть у одного - ""."""
    found = {str(s.get("bid_strategy") or "") for s in adsets}
    return found.pop() if len(found) == 1 else ""


def signatures(snap: Any) -> dict[str, str]:
    """{campaign id: what the refresh list says about it}: changes when the campaign, an ad set or an ad changes."""
    if not all(snap.steps.get(s) in ("ok", "truncated") for s in ("campaigns", "adsets", "ads")):
        return {}
    parts: dict[str, list[str]] = {c["id"]: [f"{c['id']} {c.get('updated_time', '')}"] for c in snap.campaigns}
    for obj in (*snap.adsets, *snap.ads):
        if obj.get("campaign_id") in parts:
            parts[obj["campaign_id"]].append(f"{obj['id']} {obj.get('updated_time', '')}")
    # ACL-3693: прочитанные раньше кампании со ставкой на ad set записаны без стратегии. Метка меняет подпись только
    # им: они читаются ещё раз, а новый build_id заменяет на хабе прежнюю запись.
    for c in snap.campaigns:
        shared = _shared_strategy([s for s in snap.adsets if s.get("campaign_id") == c["id"]])
        if not c.get("bid_strategy") and shared not in ("", "LOWEST_COST_WITHOUT_CAP"):
            parts[c["id"]].append(f"bid {shared}")
    return {cid: hashlib.sha256("|".join(sorted(p)).encode()).hexdigest()[:20] for cid, p in parts.items()}


def _refused(act: str) -> set[str]:
    """Requests Meta refused for this account; asked again only after an ACM update."""
    entry = (_store().get("refused") or {}).get(act) or {}
    return set(entry.get("edges") or []) if entry.get("version") == br._acm_version() else set()  # noqa: SLF001


def _refuse(act: str, edge: str) -> None:
    _remember("refused", {act: {"version": br._acm_version(), "edges": sorted(_refused(act) | {edge})}})  # noqa: SLF001


def _slow(act: str) -> dict:
    """What repeated code 1 taught about this account: pause, smaller batch and pages, campaigns to read last."""
    entry = (_store().get("slow") or {}).get(act) or {}
    return dict(entry) if entry.get("version") == br._acm_version() else {}  # noqa: SLF001


def _keep_slow(act: str, **changes: Any) -> None:
    _remember("slow", {act: {**_slow(act), **changes, "version": br._acm_version()}})  # noqa: SLF001


def to_read(act: str, snap: Any) -> list[str]:
    """Campaigns that changed since they were read: active ones first, then the newest."""
    slow = _slow(act)
    if _refused(act) & {"adsets", "ads"} or time.time() < slow.get("until", 0):
        return []
    done = _store().get(act) or {}
    about = {c["id"]: (c.get("effective_status") == "ACTIVE", str(c.get("updated_time") or "")) for c in snap.campaigns}
    ids = [cid for cid, sig in signatures(snap).items() if done.get(cid) != sig]
    ids.sort(key=lambda cid: about[cid], reverse=True)
    return sorted(ids, key=lambda cid: cid in (slow.get("last") or []))


def _hub_saved(account: str, act: str, ids: list[str]) -> tuple[bool | None, set[str]]:
    """(does the signed-in person hold the account, campaigns with an ACM composition). Old or silent Hub: (None, ())."""
    key = ua.load_key()
    if not ua._email_of(key):  # noqa: SLF001
        return None, set()
    holds, saved = None, set()
    for start in range(0, len(ids), ID_CHUNK):
        query = urlencode({"account": account, "act": act, "ids": ",".join(ids[start:start + ID_CHUNK])}, quote_via=quote)
        try:
            status, _headers, body = ua._urllib_http(  # noqa: SLF001
                "GET", f"{ua.hub_url()}/v1/builds/saved?{query}",
                {"Authorization": f"Bearer {key}", "User-Agent": "acl-dashboard"}, None)
        except OSError:
            return None, set()
        if status != 200 or not isinstance(body, dict):
            return None, set()
        holds = body.get("holds") is True
        saved |= {str(x) for x in body.get("saved") or []}
    return holds, saved


def _published_here() -> set[str]:
    """Campaigns of ACM records that this machine has not sent yet."""
    found = set()
    for path in (*br.pending(), *br._files(br.folder() / br._REFUSED)):  # noqa: SLF001
        record = (br._read(path) or {}).get("record") or {}  # noqa: SLF001
        if record.get("source") != "meta":
            found.add(str((record.get("campaign") or {}).get("id") or ""))
    return found


def still_wanted(account: str, act: str, snap: Any) -> list[str]:
    """The campaigns to read from Meta, after asking the Hub what ACM already saved (no Meta call)."""
    ids = to_read(act, snap)
    if not ids:
        return []
    here = _published_here()
    holds, saved = _hub_saved(account, act, ids)
    if holds is False:
        return []
    sigs = signatures(snap)
    _remember(act, {cid: sigs[cid] for cid in ids if cid in saved})
    return [cid for cid in ids if cid not in saved and cid not in here]


# -- one record ------------------------------------------------------------------

def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _iso(value: Any) -> str:
    from src.analysis_agent.campaign_inventory import _iso_utc

    return _iso_utc(value)


def _money(minor: Any, currency: str) -> float | int | None:
    from src.fb_api.creator import ZERO_DECIMAL

    try:
        number = int(minor)
    except (TypeError, ValueError):
        return None
    if not currency or number <= 0:
        return None
    if currency.upper() in ZERO_DECIMAL:
        return number
    return number // 100 if number % 100 == 0 else number / 100


def _budget(obj: dict, currency: str) -> tuple[str, float | int | None]:
    for kind in ("daily", "lifetime"):
        if obj.get(f"{kind}_budget") not in (None, "", "0", 0):
            return kind, _money(obj[f"{kind}_budget"], currency)
    return "", None


def _placements(t: dict, missing: list[str], where: str) -> dict | None:
    from src.fb_api.creator import FACEBOOK_POSITIONS, INSTAGRAM_POSITIONS

    supported = {"facebook": FACEBOOK_POSITIONS, "instagram": INSTAGRAM_POSITIONS}
    platforms = [str(p) for p in t.get("publisher_platforms") or []]
    extra = [k for k in t if k.endswith("_positions") and k not in ("facebook_positions", "instagram_positions")]
    if not platforms and not t.get("facebook_positions") and not t.get("instagram_positions") and not extra:
        return {"mode": "advantage_plus"}
    out: dict[str, Any] = {"mode": "manual", "facebook_positions": [], "instagram_positions": []}
    for platform in platforms:
        if platform not in supported:
            missing.append(f"{where}.placements.{platform}")
    for platform, known in supported.items():
        positions = [str(p) for p in t.get(f"{platform}_positions") or []]
        if platform in platforms and not positions:
            missing.append(f"{where}.placements.{platform}")     # every position of it, including unsupported ones
        out[f"{platform}_positions"] = [p for p in known if p in positions]
        missing += [f"{where}.placements.{platform}.{p}" for p in positions if p not in known]
    if not out["facebook_positions"] and not out["instagram_positions"]:
        missing.append(f"{where}.placements")
        return None
    return out


def _targeting(t: dict, locales: dict, missing: list[str], where: str) -> tuple[dict, dict, str]:
    """(fields of the ad set, the part of Meta targeting that may be kept, country code)."""
    geo = _dict(t.get("geo_locations"))
    countries = [str(c) for c in geo.get("countries") or []]
    missing += [f"{where}.targeting.geo_locations.{k}" for k in geo if k not in ("countries", "location_types")]
    if set(geo.get("location_types") or []) not in (set(), {"home", "recent"}):
        missing.append(f"{where}.targeting.geo_locations.location_types")
    if len(countries) != 1:
        missing.append(f"{where}.targeting.geo_locations.countries")
    for key in ("custom_audiences", "excluded_custom_audiences"):
        if t.get(key):
            missing.append(f"{where}.{key}")                     # lookalikes are custom audiences too
    missing += [f"{where}.targeting.{k}" for k in t
                if k not in _KNOWN_TARGETING and not k.endswith("_positions")]
    automation = _dict(t.get("targeting_automation"))
    if automation.get("advantage_audience") in (1, "1"):
        missing.append(f"{where}.targeting.advantage_audience")
    if set(automation) - {"advantage_audience"}:
        missing.append(f"{where}.targeting.targeting_automation")
    if t.get("age_max") not in (None, 65):
        missing.append(f"{where}.targeting.age_max")

    groups, spec = [], []
    for entry in _rows(t.get("flexible_spec")):
        names, kept = [], {}
        for key, items in entry.items():
            if key not in _INTERESTS:
                missing.append(f"{where}.targeting.flexible_spec.{key}")
                continue
            for item in _rows(items):
                name = str(item.get("name") or "").strip()
                if not name or "," in name or "[AND]" in name:   # the card would split such a name into others
                    missing.append(f"{where}.targeting.flexible_spec.{key}")
                    continue
                names.append(name)
                kept.setdefault(key, []).append({"id": str(item.get("id") or ""), "name": name})
        if names:
            groups.append(names)
            spec.append(kept)

    genders = [g for g in t.get("genders") or []]
    gender = {1: "men", 2: "women"}.get(genders[0], "") if len(genders) == 1 else ""
    if sorted(genders, key=str) not in ([], [1], [2], [1, 2]):
        missing.append(f"{where}.targeting.genders")
    devices = [str(d) for d in t.get("device_platforms") or []]
    if set(devices) - {"mobile", "desktop"}:
        missing.append(f"{where}.targeting.device_platforms")
    device = devices[0] if len(devices) == 1 and devices[0] in ("mobile", "desktop") else ""
    system, os_min = "All", ""
    user_os = [str(v) for v in t.get("user_os") or []]
    found = _OS_RE.match(user_os[0]) if len(user_os) == 1 else None
    if found:
        system = "iOS" if found.group(1).casefold() == "ios" else "Android"
        os_min = found.group(2) or ""
    elif user_os:
        missing.append(f"{where}.os")
    languages = []
    for key in t.get("locales") or []:
        name = locales.get(str(key))
        if name:
            languages.append(re.sub(r" \(All\)$", "", name))
        else:
            missing.append(f"{where}.language")
    fields = {"age_min": t.get("age_min"), "age_max": t.get("age_max"), "gender": gender, "os": system,
              "os_min": os_min, "device": device, "language": languages[0] if languages else "",
              "languages": languages[1:], "interest_groups": groups,
              "placements": _placements(t, missing, where)}
    kept = {k: t[k] for k in ("age_min", "age_max", "genders", "locales", "publisher_platforms", "facebook_positions",
                              "instagram_positions", "user_os", "device_platforms") if t.get(k) is not None}
    kept["geo_locations"] = {"countries": countries}
    if spec:
        kept["flexible_spec"] = spec
    return fields, kept, countries[0] if countries else ""


def _creative(ad: dict, missing: list[str], where: str) -> tuple[dict, str, str, set[str]]:
    """(texts, button and kind of an ad; image hash; video id; hosts of its links)."""
    creative = _dict(ad.get("creative"))
    story = _dict(creative.get("object_story_spec"))
    link, video = _dict(story.get("link_data")), _dict(story.get("video_data"))
    feed = _dict(creative.get("asset_feed_spec"))
    data = video or link
    action = _dict(data.get("call_to_action"))

    def texts(name: str, *singles: Any) -> list[str]:
        found = [str(x.get("text") or "") for x in _rows(feed.get(name))]
        found = found or [str(x) for x in singles if x][:1]
        return [x for x in found if x]

    images = [str(x.get("hash") or "") for x in _rows(feed.get("images"))]
    videos = [str(x.get("video_id") or "") for x in _rows(feed.get("videos"))]
    video_id = next((v for v in [*videos, video.get("video_id"), creative.get("video_id")] if v), "")
    image = "" if video_id else next((h for h in [*images, link.get("image_hash"), creative.get("image_hash")] if h), "")
    if link.get("child_attachments"):
        missing.append(f"{where}.carousel")
    if len(images) + len(videos) > 1:
        missing.append(f"{where}.additional_files")
    if _dict(action.get("value")).get("lead_gen_form_id") or any(
            _dict(c.get("value")).get("lead_gen_form_id") for c in _rows(feed.get("call_to_actions"))):
        missing.append(f"{where}.lead_form")
    if feed.get("asset_customization_rules"):
        missing.append(f"{where}.asset_customization_rules")
    types = feed.get("call_to_action_types")
    urls = [link.get("link"), _dict(action.get("value")).get("link"),
            *(x.get("website_url") for x in _rows(feed.get("link_urls")))]
    hosts = set()
    for url in urls:
        try:
            hosts.add((urlsplit(str(url or "")).hostname or "").lower())
        except ValueError:
            pass
    out = {
        "primary_texts": texts("bodies", link.get("message"), video.get("message"), creative.get("body")),
        "headlines": texts("titles", link.get("name"), video.get("title"), creative.get("title")),
        "descriptions": texts("descriptions", link.get("description"), video.get("link_description")),
        "button": str((types[0] if isinstance(types, list) and types else None) or action.get("type")
                      or creative.get("call_to_action_type") or ""),
        "kind": "video" if video_id else "image" if image else "",
    }
    if not out["primary_texts"] and not out["headlines"]:
        missing.append(f"{where}.texts")
    return out, str(image), str(video_id), hosts - {""}


def _record(account: str, act: str, currency: str, sig: str, campaign: dict, adsets: list[dict],
            ads: list[dict], locales: dict, files: dict, library: Any, all_sets: bool = True) -> dict:
    missing: list[str] = []
    hosts: set[str] = set()
    cid = str(campaign["id"])
    kind, amount = _budget(campaign, currency)
    level = "campaign"
    if not kind:
        level = "adset"
    if amount is None:
        missing.append("budget")
    bid = str(campaign.get("bid_strategy") or "")
    if not bid:
        # ACL-3693: с бюджетом на ad set стратегия хранится там. Не все ad set прочитаны или расходятся - не угадываем.
        bid = _shared_strategy(adsets) if all_sets else ""
        if not bid:
            missing.append("bid_strategy")
    objective = str(campaign.get("objective") or "")
    if objective != "OUTCOME_LEADS":
        missing.append("objective")
    if campaign.get("special_ad_categories") not in (None, [], ["NONE"]):
        missing.append("special_ad_categories")
    out_sets, country, number = [], "", 0
    for i, s in enumerate(adsets):
        where = f"ad_sets[{i}]"
        fields, targeting, code = _targeting(_dict(s.get("targeting")), locales, missing, where)
        country = country or code
        instant = s.get("destination_type") == "ON_AD"
        goal = "LEAD_GENERATION" if instant else "OFFSITE_CONVERSIONS"
        promoted = _dict(s.get("promoted_object"))
        event = str(promoted.get("custom_event_type") or "")
        if (s.get("optimization_goal") != goal or s.get("destination_type") not in ("ON_AD", "WEBSITE")
                or (not instant and event != "LEAD")):
            missing.append(f"{where}.optimization")
        if promoted.get("pixel_id"):
            missing.append("pixel")
        strategy = str(s.get("bid_strategy") or bid)
        if strategy not in ("", "LOWEST_COST_WITHOUT_CAP"):
            missing.append("bid_strategy")
        attribution = {(r.get("event_type"), r.get("window_days")) for r in _rows(s.get("attribution_spec"))}
        if attribution and attribution != _DEFAULT_ATTRIBUTION:
            missing.append(f"{where}.attribution")
        own_kind, own_amount = _budget(s, currency)
        out_ads = []
        for ad in (a for a in ads if str(a.get("adset_id")) == str(s.get("id"))):
            at = f"{where}.ads[{len(out_ads)}]"
            try:
                content, image, video, links = _creative(ad, missing, at)
            except Exception:  # noqa: BLE001 - one odd ad costs only its own content
                missing.append(f"{at}.unreadable")
                content, image, video, links = {}, "", "", set()
            hosts |= links
            creative = _dict(ad.get("creative"))
            story = _dict(creative.get("object_story_spec"))
            if story.get("page_id"):
                missing.append("page")
            if story.get("instagram_user_id") or story.get("instagram_actor_id") or creative.get("instagram_user_id"):
                missing.append("instagram")
            name = files.get(video or image, "")
            found = None
            if library is not None:
                # A name alone is never certain. The hash of a Meta image is the md5 of its file.
                found = library.proven(name, image)
            if found is None:
                missing.append(f"{at}.creative_file")
            number += 1
            out_ads.append({"id": str(ad.get("id")), "creative_id": str(creative.get("id") or ""), "index": number,
                            "name": str(ad.get("name") or ""), "file": name, "file_md5": image,
                            "file_ref": found[0] if found else "", **content})
        out_sets.append({
            "id": str(s.get("id")), "index": i + 1, "name": str(s.get("name") or ""),
            "destination": "instant_form" if instant else "website", **fields,
            "start_time": _iso(s.get("start_time")), "end_time": _iso(s.get("end_time")),
            "schedule": _rows(s.get("adset_schedule")),
            "budget": {"type": own_kind, "amount": own_amount} if own_kind else None,
            "targeting": targeting,
            "sent": {"optimization_goal": s.get("optimization_goal"), "billing_event": s.get("billing_event"),
                     "destination_type": s.get("destination_type"), "bid_strategy": s.get("bid_strategy"),
                     "bid_amount": s.get("bid_amount"),
                     "promoted_object": {"custom_event_type": event} if event else None},
            "ads": out_ads,
        })
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    from src.web import web_child

    name = str(campaign.get("name") or "")
    record = {
        "schema_version": br.SCHEMA_VERSION,
        "build_id": str(uuid.uuid5(_NAMESPACE, f"{act}|{cid}|{sig}")),
        "source": "meta", "read_at": now, "published_at": _iso(campaign.get("created_time")) or now,
        "acm_version": br._acm_version(),  # noqa: SLF001
        "app": "web" if web_child.is_web_child() else "desktop",
        "account_name": account, "ad_account_id": act, "country": country, "asset": "", "partial": False,
        "missing_fields": list(dict.fromkeys(missing)),
        "campaign": {
            "id": cid, "name": name, "base_name": br.base_name(name), "objective": objective,
            "special_ad_categories": campaign.get("special_ad_categories") or [],
            "bid_strategy": bid, "target_cpa": next((s.get("bid_amount") for s in adsets if s.get("bid_amount")), None),
            "budget": {"level": level, "type": kind or next((s["budget"]["type"] for s in out_sets if s["budget"]), ""),
                       "amount": amount, "currency": currency},
        },
        "ad_sets": out_sets,
    }
    return build_fields.conform(record, frozenset(hosts))


# -- reading ----------------------------------------------------------------------

def _batches(ids: list[str], snap: Any, most: int = BATCH, alone: Any = ()) -> list[list[str]]:
    """`alone`: campaigns an earlier answer showed to be large or failing; each is read by itself."""
    count: dict[str, int] = {}
    for ad in snap.ads:
        count[ad.get("campaign_id")] = count.get(ad.get("campaign_id"), 0) + 1
    out: list[list[str]] = []
    size = 0
    for cid in ids:
        if (not out or len(out[-1]) >= most or size + count.get(cid, 0) > BATCH_ADS
                or cid in alone or out[-1][0] in alone):
            out.append([])
            size = 0
        out[-1].append(cid)
        size += count.get(cid, 0)
    return out


class _Done(Exception):
    """No further request in this refresh: the ceiling is reached, or the profile is wanted or held."""


def collect(open_client: Any, act: str, snap: Any, ids: list[str], go: Any = lambda: True) -> int:
    """Read and queue the compositions of `ids`; returns how many were queued. A Meta stop is raised to the caller.

    `open_client()` gives the client of one batch (the profile is held only inside it), None - stop now.
    """
    from src.fb_api.graph import SHOWN_STATES, GraphError
    from src.web import best_builds

    sigs = signatures(snap)
    locales = dict(_store().get("locales") or {})
    refused = _refused(act)
    slow = _slow(act)
    pages: dict[str, int] = dict(slow.get("page") or {})
    failures = 0                                          # code 1 answers in a row
    videos: dict[str, str] | None = None
    library: Any = False
    saved, used, started = 0, 0, time.monotonic()

    def ask(client: Any, path: str, params: dict, max_pages: int) -> tuple[list[dict], bool]:
        nonlocal used
        left = MAX_REQUESTS - used
        if left <= 0 or time.monotonic() - started >= MAX_SECONDS or not go():
            raise _Done
        cut, before = len(client.truncated), client.calls
        try:
            rows = client.get_all(path, params, max_pages=min(max_pages, left))
        finally:
            used += client.calls - before
        cut = len(client.truncated) > cut
        if cut and 1 < max_pages and left < max_pages:
            raise _Done                                   # cut by the ceiling, not by the size of the campaign
        return rows, cut

    def listed(client: Any, edge: str, fields: str, batch: list[str], limit: int) -> tuple[list[dict], bool]:
        nonlocal failures
        limit = pages.get(edge, limit)
        while True:
            try:
                got = ask(client, f"/{act}/{edge}", {
                    "fields": fields, "effective_status": SHOWN_STATES, "limit": limit,
                    "filtering": [{"field": "campaign.id", "operator": "IN", "value": batch}]}, 5)
            except GraphError as exc:
                if exc.code in REFUSED_CODES:
                    _refuse(act, edge)
                if exc.code != TOO_MUCH:
                    raise _Done from exc                  # the same request would only fail again
                failures += 1
                limit = max(limit // 2, 5)
                if failures < CODE1_LIMIT:
                    continue
                pause(edge, limit, batch)
                raise _Done from exc
            failures = 0
            if limit != pages.get(edge) and edge in pages or limit < (100 if edge == "adsets" else 50):
                pages[edge] = limit                       # the next batch starts where this one succeeded
                _keep_slow(act, page=pages)
            return got

    def pause(edge: str, limit: int, batch: list[str]) -> None:
        """No more requests now; a longer pause each time, then a smaller batch and page. Nothing is marked read."""
        now = _slow(act)
        times = int(now.get("fails") or 0) + 1
        last = list(now.get("last") or [])
        if len(batch) == 1:                               # this one must not stand in front of the others
            last = [c for c in last if c != batch[0]] + batch
        pages[edge] = limit
        _keep_slow(act, fails=times, until=time.time() + min(PAUSE_S * 2 ** (times - 1), MAX_PAUSE_S),
                   batch=len(batch) // 2 or BATCH, page=pages, last=last)

    def names(client: Any, edge: str, path: str, params: dict, max_pages: int) -> list[dict]:
        """Names only (languages, file names): a failure costs the names, not the campaigns."""
        if edge in refused:
            return []
        try:
            return ask(client, path, params, max_pages)[0]
        except GraphError as exc:
            if exc.code in REFUSED_CODES:
                refused.add(edge)
                _refuse(act, edge)
            return []

    alone = dict((_store().get("alone") or {}).get(act) or {})
    queue = _batches(ids, snap, int(slow.get("batch") or BATCH), {*alone, *(slow.get("last") or [])})
    first = True
    while queue and used < MAX_REQUESTS and time.monotonic() - started < MAX_SECONDS:
        batch = queue.pop(0)
        if not first:
            time.sleep(BETWEEN_S)                         # a waiting command takes the profile here
        first = False
        try:
            with open_client() as client:
                if client is None:
                    break
                adsets, cut_sets = listed(client, "adsets", ADSET_FIELDS, batch, 100)
                ads, cut_ads = listed(client, "ads", AD_FIELDS, batch, 50)
                if (cut_sets or cut_ads) and len(batch) > 1:
                    # The cut answer shows which campaign is large: it alone, the rest together.
                    count = Counter(str(r.get("campaign_id")) for r in (ads if cut_ads else adsets))
                    big = max(batch, key=lambda c: count[c])
                    alone[big] = True
                    _remember("alone", {act: alone})
                    queue[:0] = [[big], [c for c in batch if c != big]]
                    continue
                creatives = []
                for a in ads:
                    try:
                        creatives.append(_creative(a, [], ""))
                    except Exception:  # noqa: BLE001 - named as missing by `_record`
                        pass
                wanted = {str(k) for s in adsets for k in _dict(s.get("targeting")).get("locales") or []}
                if wanted - set(locales):
                    found = {str(r.get("key")): str(r.get("name") or "") for r in names(
                        client, "search", "/search", {"type": "adlocale", "q": "", "limit": 1000, **SEARCH_LOCALE}, 1)}
                    locales.update(found)
                    _remember("locales", found)
                files: dict[str, str] = {}
                hashes = sorted({c[1] for c in creatives if c[1]})
                for start in range(0, len(hashes), HASHES):
                    for row in names(client, "adimages", f"/{act}/adimages",
                                     {"hashes": hashes[start:start + HASHES], "fields": "hash,name", "limit": 100}, 1):
                        files[str(row.get("hash"))] = str(row.get("name") or "")
                if any(c[2] for c in creatives):
                    if videos is None:
                        videos = {str(r.get("id")): str(r.get("title") or "") for r in names(
                            client, "advideos", f"/{act}/advideos", {"fields": "id,title", "limit": 100}, VIDEO_PAGES)}
                    files.update(videos)
        except _Done:
            break
        if library is False:
            try:
                library = best_builds.library()
            except Exception:  # noqa: BLE001 - without the library the files are only named as missing
                log.warning("The creative library was not read", exc_info=True)
                library = None
        done: dict[str, str] = {}
        for cid in batch:
            own_sets = [s for s in adsets if str(s.get("campaign_id")) == cid]
            own_ads = [a for a in ads if str(a.get("campaign_id")) == cid]
            returned = {str(o.get("id")) for o in (*own_sets, *own_ads)}
            # What Meta did not return is named; the campaign is not read again until it changes.
            short = [name for name, rows, cut in (("adsets", snap.adsets, cut_sets), ("ads", snap.ads, cut_ads))
                     if cut or {o["id"] for o in rows if o.get("campaign_id") == cid} - returned]
            if not own_sets or not own_ads:
                done[cid] = sigs[cid]                     # Meta answered and there is nothing to save
                continue
            try:
                record = _record(snap.account, act, snap.currency, sigs[cid], _dict(own_sets[0].get("campaign")),
                                 own_sets, own_ads, locales, files, library, "adsets" not in short)
                record["missing_fields"] += [f"{name}.incomplete" for name in short]
                if br.save_collected(record):
                    done[cid] = sigs[cid]
                    saved += 1
            except Exception as exc:  # noqa: BLE001 - one odd campaign does not stop the others
                log.warning("A composition was not saved (%s)", type(exc).__name__)
                done[cid] = sigs[cid]                     # the same answer would fail the same way
        _remember(act, done)
        now = _slow(act)
        if now.get("fails") or set(done) & set(now.get("last") or []):
            _keep_slow(act, fails=0, last=[c for c in now.get("last") or [] if c not in done])
    return saved


def _read(account: str, act: str, snap: Any) -> None:
    from src.analysis_agent import account_spend as _as, account_spend_api as _api
    from src.fb_ads_rpa.operations import browser_operation
    from src.fb_api import account_blocks as _blocks
    from src.fb_api.connection import opening_closed_profile, user_started_action
    from src.fb_api.graph import GraphStop

    ids = still_wanted(account, act, snap)
    entry = _as._entry_for(account)  # noqa: SLF001
    if not ids or entry is None:
        return
    profile_id = entry.profile_id.strip()
    key = _as._profile_key(account)  # noqa: SLF001

    def free() -> bool:
        """Nobody waits for the profile and nothing holds or pauses it. In doubt: no."""
        try:
            return not (_blocks.is_held(key) or _api._cooldown_state(key)[0] > 0  # noqa: SLF001
                        or _as.action_pending(key))
        except Exception:  # noqa: BLE001
            return False

    @contextlib.contextmanager
    def batch_client():
        with browser_operation.reading(), _as._lock_for(account), user_started_action(False), \
                opening_closed_profile(False):  # noqa: SLF001
            # Only the profile that the refresh left open: nothing is started for this.
            if not free() or _api._probe_local(profile_id)[0] != "port":  # noqa: SLF001
                yield None
                return
            with _api._session(account) as sess:  # noqa: SLF001
                if sess.act != act:
                    yield None
                    return
                from src.analysis_agent.account_refresh_machine import verify_session
                verify_session(sess)
                sess.park_tab = True              # one tab for all batches: no new one comes to the front
                if not _as._keep_profiles_open():  # noqa: SLF001 - the window waits for the next batch
                    sess.keep_next = True
                yield sess.client

    started = time.monotonic()
    saved, stop, clients = 0, "", []

    @contextlib.contextmanager
    def counted():
        with batch_client() as client:
            if client is not None:
                clients.append((client, client.calls))
            yield client

    try:
        saved = collect(counted, act, snap, ids, free)
    except GraphStop as exc:
        stop = exc.kind
        _api._report_stop(exc, account)  # noqa: SLF001
    if clients:
        _api._telemetry("composition", account, not stop, time.monotonic() - started,  # noqa: SLF001
                        {"calls": sum(c.calls - before for c, before in clients)}, stop=stop,
                        extra={"saved": saved, "wanted": len(ids)})


def _spawn(fn) -> None:
    threading.Thread(target=contextvars.copy_context().run, args=(fn,), name="meta-compositions", daemon=True).start()


def wanted_by(act: str, snap: Any) -> bool:
    """Would `after_refresh` read anything? Local only: the refresh uses it to keep its window for a moment."""
    from src.fb_api.connection import person_started

    try:
        return br._enabled() and person_started() and not snap.stop and bool(to_read(act, snap))  # noqa: SLF001
    except Exception:  # noqa: BLE001
        log.debug("compositions were not checked", exc_info=True)
        return False


def _drop_tab(account: str) -> None:
    """Close the tab kept for this follow-up, if any."""
    from src.analysis_agent import account_spend as _as, account_spend_api as _api

    try:
        entry = _as._entry_for(account)  # noqa: SLF001
        if entry is not None:
            _api._drop_parked(entry.profile_id.strip())  # noqa: SLF001
    except Exception:  # noqa: BLE001
        log.debug("a kept tab was not closed", exc_info=True)


def after_refresh(account: str, act: str, snap: Any) -> None:
    """Called when a refresh has read the list. Returns at once; nothing here reaches the refresh."""
    if not wanted_by(act, snap):
        _drop_tab(account)
        return
    with _lock:
        if account in _running:
            return
        _running.add(account)

    def work() -> None:
        from src.fb_api import account_blocks as _blocks
        from src.web import operational_auth
        try:
            # The context of the refresh carries the person's Retry/Read: this read is nobody's own action.
            with _blocks.background_action():
                operational_auth.run_current(account, lambda *_a, **_k: _read(account, act, snap), account)
        except Exception as exc:  # noqa: BLE001 - the next refresh tries again
            log.info("Compositions of an account were not read (%s)", type(exc).__name__)
        finally:
            _drop_tab(account)
            with _lock:
                _running.discard(account)

    try:
        _spawn(work)
    except Exception:  # noqa: BLE001
        with _lock:
            _running.discard(account)
