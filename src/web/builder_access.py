"""Accounts a person put into their Builder, always within their current Hub scope."""
import asyncio
import hashlib
import hmac
import json
import os
from pathlib import Path
import threading
import time

from fastapi import HTTPException

from src.web import operational_auth as auth, user_accounts, web_child


# Guards builder_selections.json only. Never held during a Hub call, so removing an account does not wait for a sync.
_doc_lock = threading.RLock()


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
    return auth.Names({auth.account_key(grant.account): (grant, row) for row in rows if row.get("ready") is True and not row.get("slot_conflict")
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


def _placed():
    """Choices that already have their country on Home; from then on only the country links count."""
    names = _document().get("placed")
    return set(names) if isinstance(names, list) else set()


def _left():
    """[account key, country] the person took out on Home; "*" is every country."""
    rows = _document().get("left")
    return [r for r in rows if isinstance(r, list) and len(r) == 2] if isinstance(rows, list) else []


def _save(accounts, placed, left=None):
    from config.paths import _atomic_write
    _atomic_write(_path(), json.dumps(dict(actor=web_child.web_user(), accounts=accounts,
                                           placed=sorted(set(placed) & set(accounts)),
                                           left=_left() if left is None else left)).encode())


def _country_code(value):
    from src.analysis_agent.country_names import COUNTRY_CODES
    return COUNTRY_CODES.get(str(value).strip().lower(), str(value).strip().upper())


class Home:
    """Кто и где стоит на Home и кого человек убрал — один снимок на отрисовку или действие.

    `accounts` — охват человека: одно и то же имя в связях, на Hub и в статистике может кончаться по-разному, поэтому
    сравниваем аккаунты (`who[имя]`), а не имена. Файлы читаются и имена разбираются один раз, а не на каждую страну."""

    def __init__(self, accounts):
        from src.web import account_links
        self.who = auth.Identities(accounts)
        self.countries, self._on, self._left = {}, {}, {}
        for name, country in account_links.all_pairs("country"):
            self.add(name, country)
        for name, place in _left():
            self._left.setdefault(place, set()).add(self.who[name])
        # A removed name the scope no longer has, of an account the scope still has under another name, is a former
        # name of it and takes nothing away. A removal still on its way to the Hub always counts.
        name_key = user_accounts._name_key  # noqa: SLF001
        grants = [v[0] if isinstance(v, tuple) else v for v in accounts.values()]
        listed = {name_key(g.account) for g in grants}
        waiting = {name_key(n) for n in user_accounts.pending_removals(user_accounts.me())}
        active = {self.who[g.account] for g in grants}
        self._removed = {self.who[n] for n in _removed()
                         if name_key(n) in waiting or name_key(n) in listed or self.who[n] not in active}

    def add(self, name, country):
        self.countries.setdefault(self.who[name], []).append(country)
        self._on.setdefault(_country_code(country), set()).add(self.who[name])

    def on(self, name, country):
        return self.who[name] in self._on.get(_country_code(country), ())

    def off(self, name, country):
        """Аккаунта нет в этой стране по решению человека: вынут из неё или убран из ACL и не поставлен обратно.
        Такой не попадает в Builder ни из одной статистики, ни по прежнему выбору."""
        who = self.who[name]
        return (who in self._removed or who in self._left.get("*", ()) or who in self._left.get(_country_code(country), ())
                ) and not self.on(name, country)


def _link_on_home(account, country, home):
    from src.web import account_links
    from src.web.buyer import get_selected_cm
    if home.on(account, country):
        return
    _, group = account_links.place(account, country, buyer=get_selected_cm(),
                                   mine=lambda name: auth.account_key(name) in home.who.accounts)
    home.add(account, group)


def _removed():
    """Accounts the person removed (ACL-3601): kept out until they are chosen again."""
    # ACL-3720: the Builder reads both spellings of a twin as one account: it goes out when no spelling of it is left.
    keys, mark = user_accounts.removed_keys(), user_accounts.EXACT
    left = {user_accounts._name_key(n) for n in user_accounts.load_state()["hub"]  # noqa: SLF001
            if not user_accounts.is_removed(n, keys)}
    gone = {user_accounts._name_key(k[len(mark):]) for k in keys if k.startswith(mark)}  # noqa: SLF001
    return {k for k in keys if not k.startswith(mark)} | (gone - left)


def _out_of_builder(account, country, who):
    from src.web import builder_hidden
    from src.web.buyer import get_selected_cm
    return [n for n in builder_hidden.labels_in(get_selected_cm(), country) if who[n] == who[account]]


def _show_again(account, country, who):
    """A new explicit choice brings back an account the person removed before."""
    from src.web import builder_hidden
    from src.web.buyer import get_selected_cm
    builder_hidden.unhide(get_selected_cm(), country, _out_of_builder(account, country, who))
    if any(who[name] == who[account] for name in _removed()):        # ACL-3720: a saved twin needs its exact name
        gone = user_accounts.load_state()["removed"] + user_accounts.pending_removals(user_accounts.me())
        user_accounts.restore([name for name in gone if who[name] == who[account]])


def place_earlier_choices():
    """Choices made before ACL-3514 get their country on Home, each once. One the person removed since stays removed."""
    if not set(_saved()) - _placed():
        return
    current, accounts = selected(), auth.picker_grants()        # asks the Hub: not under the lock
    if not accounts:
        return
    with _doc_lock:
        saved, placed, home = _saved(), _placed(), Home(accounts)
        for name, entry in saved.items():
            item = next((i for i in current.values() if [i[0].assignment, i[2]] == entry), None)
            if name in placed or item is None:
                continue        # not confirmed right now: tried again at the next page
            account, country = item[0].account, item[2]
            if not home.off(account, country) and not _out_of_builder(account, country, home.who):
                _link_on_home(account, country, home)
            placed.add(name)
        _save(saved, placed)


def refresh():
    """Before the page is drawn: current Hub assignments, then earlier Builder choices."""
    user_accounts.sync()
    place_earlier_choices()


def left_home(accounts, country=None):
    """Аккаунты уходят из страны (или из ACL): ни статистика, ни прежний выбор в Builder их не вернут.

    Коротко и на месте: Hub не спрашиваем, идущую синхронизацию не ждём. Имя записываем как есть; чей это аккаунт,
    решает `Home` по текущему охвату. Сам выбор остаётся: это доступ к аккаунту и его черновикам.
    """
    if not enabled():
        return
    with _doc_lock:
        left = _left()
        for name in accounts:
            row = [auth.account_key(name), "*" if country is None else _country_code(country)]
            if row not in left:
                left.append(row)
        if left != _left():
            _save(_saved(), _placed(), left)


def revision(grants=None):
    """Меняется вместе с аккаунтами человека, их странами и убранными; "" — неизвестно.

    `grants` — уже полученный охват (`auth.visible_grants`): отрисовка страницы не спрашивает Hub ради отметки."""
    from config import paths
    from src.web import account_links
    if grants is None:
        grants = auth.visible_grants()
    if not isinstance(grants, auth.Names):      # Hub не ответил; пустой охват — тоже Names
        return ""
    digest = hashlib.sha256()
    # Home тимлида и админа зависит от команды, а не только от файлов этого сервера
    team = sorted((g.account, g.assignment, not g.prepare_only) for g in grants.values())
    for value in (team, sorted(sorted(row.items()) for row in account_links.load()), sorted(user_accounts.removed_keys())):
        digest.update(repr(value).encode())
    try:
        digest.update(Path(paths.get_ad_account_map_path()).read_bytes())
    except OSError:
        pass
    return digest.hexdigest()[:16]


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
            user_accounts.merge_into_map([row], [])
        auth._assert_projection(grant, grant.account)
        name = auth.account_key(grant.account)
        accounts = _catalog()
        if accounts.get(name, (None,))[0] != grant:
            raise auth.Denied(409, "Assignment changed. Refresh Builder.")
        _show_again(grant.account, country, auth.Identities(accounts))
        with _doc_lock:
            _link_on_home(grant.account, country, Home(accounts))
            saved = _saved()
            saved[name] = [ref, country.strip()]
            _save(saved, _placed() | {name})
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
    if auth.unavailable(allowed):       # the Hub may answer the next question: a part of the list is not the list
        return allowed
    if allowed is not None:
        try:
            for name, (grant, _, _) in selected().items():
                allowed[name] = grant
        except auth.Denied:
            pass
    return allowed


def add_to_builder(report, country_code, home=None):
    try:
        picks = selected()
    except auth.Denied:
        return
    home = home or Home(auth.picker_grants())
    placed, saved = _placed(), _saved()
    # ACL-3514: the countries are those of Home. Only a choice that is not there yet still names its own.
    wanted = []
    for key, (grant, _, chosen) in picks.items():
        if (key if key in saved else auth.account_names.account_key(grant.account)) in placed:
            wanted += [(grant, place) for place in home.countries.get(home.who[grant.account], ())]
        elif not home.off(grant.account, chosen):
            wanted.append((grant, chosen))
    for grant, chosen in wanted:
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
