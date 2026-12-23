"""Actor-local Builder selections. They never become Hub assignments."""
import asyncio
from dataclasses import replace
import hashlib
import hmac
import json
import os
from pathlib import Path
import time

from fastapi import HTTPException

from src.web import operational_auth as auth, user_accounts, web_child


def enabled():
    return web_child.is_web_child() and os.getenv("WEB_BUILDER_ALL_ACCOUNTS") == "1"


def proof_headers(actor, purpose):
    if not enabled():
        raise auth.Denied(403, "Shared Builder access is unavailable.")
    secret = os.getenv("WEB_ONBOARDING_PROOF_KEY", "")
    url = user_accounts.hub_url().rstrip("/")
    if (len(secret) < 32 or not url.startswith("https://")
            or url != os.getenv("WEB_ONBOARDING_HUB", "").rstrip("/")):
        raise auth.Denied(403, "Shared Builder access is unavailable.")
    at = str(int(time.time()))
    proof = hmac.new(secret.encode(), f"{purpose}:{at}:{actor}".encode(), hashlib.sha256).hexdigest()
    return url, {"X-Builder-Time": at, "X-Builder-Proof": proof}


def _catalog():
    if not enabled():
        raise auth.Denied(403, "Shared Builder access is unavailable.")
    actor, key = auth._named_key()
    url, headers = proof_headers(actor, "builder-v1")
    try:
        import httpx
    except ImportError:
        raise auth.Denied(503, "Builder transport is unavailable on this server.") from None
    try:
        response = httpx.get(url + "/v1/builder-scope", timeout=12, follow_redirects=False, headers={
            "Authorization": "Bearer " + key, **headers})
        if response.status_code in (401, 403):
            raise auth.Denied(403, "Builder access denied.")
        response.raise_for_status()
        data = response.json()
        if (data["actor"]["email"] != actor or data["actor"]["role"] not in ("buyer", "team_lead", "admin")
                or not isinstance(data["accounts"], list)):
            raise ValueError
        result = {}
        for row in data["accounts"]:
            if not isinstance(row, dict) or not row.get("assigned_at") or row.get("removed_at"):
                raise ValueError
            grant = replace(auth._grant(data, row), builder_only=True)
            name = auth.account_key(grant.account)
            if not name or name in result:
                raise ValueError
            result[name] = (grant, row)
        return result
    except (ValueError, KeyError, TypeError, httpx.HTTPError):
        raise auth.Denied(503, "Cannot verify the Builder account list.") from None


def _path():
    from config.paths import get_local_config_dir
    return Path(get_local_config_dir()) / "builder_selections.json"


def _saved():
    if not enabled():
        return {}
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
        if doc["actor"] == web_child.web_user() and isinstance(doc["accounts"], dict):
            return doc["accounts"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def options():
    return [{"name": grant.account, "ref": grant.assignment} for grant, _ in _catalog().values()]


def country_name(country):
    from src.analysis_agent.country_names import COUNTRY_CODES

    if isinstance(country, str):
        raw = country.strip()
        code = COUNTRY_CODES.get(raw.lower(), raw.upper())
        for name, value in COUNTRY_CODES.items():
            if value == code:
                return name.title()
    raise auth.Denied(400, "Choose a recognised country.")


def select(ref, country):
    from config.paths import _atomic_write, get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map, resolve_account_entry
    country = country_name(country)
    with user_accounts._lock:
        matches = [(g, r) for g, r in _catalog().values() if g.assignment == ref]
        if len(matches) != 1:
            raise auth.Denied(403, "Assignment changed. Refresh Builder.")
        grant, row = matches[0]
        local = load_ad_account_map(get_ad_account_map_path())
        if resolve_account_entry(local, grant.account) is None:
            if any(auth._canonical(e.ad_account_id) == grant.canonical_id
                   or auth._profile_id(e.profile_id) == grant.profile_id for e in local.values()):
                raise auth.Denied(409, "A local account needs reconciliation.")
            user_accounts.merge_into_map([row], [], sync_hidden=[])
        auth._assert_projection(grant, grant.account)
        saved = _saved()
        name = auth.account_key(grant.account)
        if _catalog().get(name, (None,))[0] != grant:
            raise auth.Denied(409, "Assignment changed. Refresh Builder.")
        saved[name] = [ref, country.strip()]
        _atomic_write(_path(), json.dumps(dict(actor=grant.actor, accounts=saved)).encode())
    return {"ok": True}


def selected(label=None):
    saved = _saved()
    if not saved or (label is not None and auth.account_key(label) not in saved):
        return {}
    result = {}
    for name, (grant, row) in _catalog().items():
        entry = saved.get(name)
        if (isinstance(entry, list) and len(entry) == 2 and entry[0] == grant.assignment
                and isinstance(entry[1], str) and entry[1]):
            try:
                auth._assert_projection(grant, grant.account)
            except auth.Denied:
                continue
            result[name] = (grant, row, entry[1])
    return result


def picker():
    allowed = auth.picker_grants()
    if allowed is not None:
        try:
            for name, (grant, _, _) in selected().items():
                allowed[name] = grant
        except auth.Denied:
            pass
    return allowed


def add_to_builder(report, country_code):
    try:
        picks = selected()
    except auth.Denied:
        return
    for grant, _, chosen in picks.values():
        try:
            name = country_name(chosen)
        except auth.Denied:
            continue
        sections = report.setdefault("countries", [])
        section = next((s for s in sections if country_code(s.get("country", "")) == country_code(name)), None)
        if section is None:
            # Same empty report shape as a Desktop country with no workbook statistics.
            section = {"country": name, "cm_comparison": [], "account_rows": [], "asset_summary": [],
                       "asset_variants": [], "variants": [], "top_combos": [], "targeting": [],
                       "creatives": [], "trend": {"has_date": False}, "close_recs": {}, "open_recs": {}}
            sections.append(section)
        section.setdefault("open_recs", {}).setdefault(grant.account, [])


def account(label, *, projection=True):
    item = selected(label).get(auth.account_key(label))
    if item is None:
        return auth.account(label, projection=projection)
    grant = item[0]
    if label != grant.account:
        raise auth.Denied(403, "Use the exact Builder account.")
    if projection:
        auth._assert_projection(grant, label)
    return grant


async def require(label, *, projection=True):
    if not enabled():
        return await auth.require_account(label, projection=projection)
    try:
        return await asyncio.to_thread(account, label, projection=projection)
    except auth.Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def revalidate_copy(grants):
    """Compare the entire source/target set to fresh scope and local bindings."""
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map

    delegated = selected() if enabled() and any(g.builder_only for g in grants.values()) else {}
    ordinary = {}
    if any(not grant.builder_only for grant in grants.values()):
        data = auth.scope()
        for row in auth._rows(data):
            key = auth.account_key(row.get("account_name"))
            ordinary.setdefault(key, []).append(row)

    entries = load_ad_account_map(get_ad_account_map_path())
    for label, expected in grants.items():
        key = auth.account_key(label)
        if expected.builder_only:
            current = delegated.get(key, (None,))[0]
        else:
            rows = ordinary.get(key, [])
            current = auth._grant(data, rows[0]) if len(rows) == 1 else None
        if current != expected or not auth.projection_matches(expected, entries.get(label)):
            raise auth.Denied(409, "Account assignments changed. Refresh Builder.")


def landing_row(label):
    item = selected(label).get(auth.account_key(label))
    if item is None:
        return None
    grant, row, _ = item
    if grant.account != label:
        raise auth.Denied(403, "Select the exact Builder account.")
    auth._assert_projection(grant, label)
    return dict(row, _delegated_grant=grant) if grant.actor != grant.owner else None
