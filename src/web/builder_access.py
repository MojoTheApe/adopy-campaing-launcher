"""Accounts a person put into their Builder, always within their current Hub scope."""
import asyncio
import hashlib
import hmac
import json
import os
from pathlib import Path
import time

from fastapi import HTTPException

from src.web import operational_auth as auth, user_accounts, web_child


def enabled():
    return web_child.is_web_child()


def proof_headers(actor, purpose):
    secret = os.getenv("WEB_ONBOARDING_PROOF_KEY", "")
    url = user_accounts.hub_url().rstrip("/")
    if (len(secret) < 32 or not url.startswith("https://")
            or url != os.getenv("WEB_ONBOARDING_HUB", "").rstrip("/")):
        raise auth.Denied(403, "Shared Builder access is unavailable.")
    at = str(int(time.time()))
    proof = hmac.new(secret.encode(), f"{purpose}:{at}:{actor}".encode(), hashlib.sha256).hexdigest()
    return url, {"X-Builder-Time": at, "X-Builder-Proof": proof}


def _catalog():
    """Ready accounts of the person's own scope: a buyer's own, a lead's team, everyone's for an admin."""
    if not enabled():
        raise auth.Denied(403, "The Web account list is unavailable.")
    data = auth.scope()
    rows = auth._rows(data)
    return auth.Names({auth.account_key(grant.account): (grant, row) for row in rows if row.get("ready") is True
                       for grant in [auth._grant(data, row)]}, auth._keys(rows))


def _path():
    from config.paths import get_local_config_dir
    return Path(get_local_config_dir()) / "builder_selections.json"


def _document():
    if not enabled():
        return {}
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
        if doc["actor"] == web_child.web_user() and isinstance(doc["accounts"], dict):
            return doc
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def _saved():
    return _document().get("accounts", {})


def _save(accounts):
    from config.paths import _atomic_write
    _atomic_write(_path(), json.dumps(dict(actor=web_child.web_user(), accounts=accounts, placed=True)).encode())


def _same_country(one, other):
    from src.analysis_agent.country_names import COUNTRY_CODES
    a, b = (COUNTRY_CODES.get(str(v).strip().lower(), str(v).strip().upper()) for v in (one, other))
    return a == b


def _place_on_home(account, country):
    """ACL-3514: Home groups accounts by their country links, so a Builder choice is a link too."""
    from src.web import account_links, builder_hidden, hidden_accounts
    from src.web.buyer import get_selected_cm
    group = next((v for v in account_links.all_values("country") if _same_country(v, country)), country)
    account_links.link(account, "country", group, buyer=get_selected_cm())
    builder_hidden.unhide(get_selected_cm(), country, [account])
    if hidden_accounts._key(account) in hidden_accounts.load():
        hidden_accounts.set_hidden(account, False)


def _place_earlier_choices():
    """Choices made before ACL-3514 get their country on Home once; later removals stay removed."""
    doc = _document()
    if not doc or doc.get("placed") is True:
        return
    for grant, _, country in selected().values():
        _place_on_home(grant.account, country)
    _save(doc["accounts"])


def refresh():
    """Before the page is drawn: current Hub assignments, then earlier Builder choices."""
    user_accounts.sync()
    with user_accounts._lock:
        _place_earlier_choices()


def forget(accounts, country=None):
    """The accounts left a country (or ACL) on Home: they leave the Builder choices as well."""
    if not _saved():
        return
    keys = {key(name) for name in accounts for key in (auth.account_key, auth.account_names.account_key)}
    with user_accounts._lock:
        doc = _document()
        saved = doc.get("accounts", {})
        kept = {name: entry for name, entry in saved.items() if name not in keys or country is not None
                and not (isinstance(entry, list) and len(entry) == 2 and _same_country(entry[1], country))}
        if len(kept) != len(saved):
            try:
                _place_earlier_choices()
            except auth.Denied:
                pass    # the Hub is down: the other earlier choices are placed at the next choice
            _save(kept)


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
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map
    country = country_name(country)
    with user_accounts._lock:
        matches = [(g, r) for g, r in _catalog().values() if g.assignment == ref]
        if len(matches) != 1:
            raise auth.Denied(403, "Assignment changed. Refresh Builder.")
        grant, row = matches[0]
        local = load_ad_account_map(get_ad_account_map_path())
        if not auth.in_local_map(grant, local):
            user_accounts.merge_into_map([row], [], sync_hidden=[])
        auth._assert_projection(grant, grant.account)
        saved = _saved()
        name = auth.account_key(grant.account)
        if _catalog().get(name, (None,))[0] != grant:
            raise auth.Denied(409, "Assignment changed. Refresh Builder.")
        _place_earlier_choices()
        _place_on_home(grant.account, country)
        saved[name] = [ref, country.strip()]
        _save(saved)
    return {"ok": True}


def selected(label=None):
    saved = _saved()
    if not saved or (label is not None and auth.account_names.account_key(label) not in saved
                     and not any(auth.same_label(label, name) for name in saved)):
        return {}
    catalog = _catalog()
    result = auth.Names(known=getattr(catalog, "known", catalog))
    for name, (grant, row) in catalog.items():
        # Earlier choices are saved under the first word of the name; the assignment below tells whose they are.
        entry = saved.get(name) or saved.get(auth.account_names.account_key(grant.account))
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
    ordinary = auth.Names()
    if any(not grant.builder_only for grant in grants.values()):
        data = auth.scope()
        for row in auth._rows(data):
            key = auth.account_key(row.get("account_name"))
            dict.setdefault(ordinary, key, []).append(row)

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
