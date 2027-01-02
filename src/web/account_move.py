"""ACL-3603: the one-time change of a computer that ran ACL before accounts followed the signed-in person.

Runs inside the first sync of a person that reaches the Hub. It reads the settings folder of its owner, and for everybody
else the copy made before this version changed anything, so the result does not depend on who signs in first:
- accounts the Hub gives to the person get what the computer knows about them: the full row, countries, drafts, results;
- accounts nobody has are saved in the Hub only for the person who was signed in at the update, or for the first person
  on a computer nobody was ever signed in on. For everybody else they stay on the computer, and the person is offered
  to add them (`add_offered`);
- in the owner's folder a row that is not theirs in the Hub goes with everything to `accounts_not_moved.json`.

Until the Hub has answered for every row nothing local changes, and the next sync starts over.
"""
from __future__ import annotations

import csv
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from config import signed_in
from src.web import user_accounts as ua

log = logging.getLogger(__name__)

LEFT_FILE = "accounts_not_moved.json"
CHUNK = 500
#: Shown instead of a holder's name: another person of this computer added the account, the Hub does not have it yet.
WAITING = "another person who uses this computer"


def _base() -> Path:
    from config import paths

    return Path(paths.get_local_config_dir())


def _read_map() -> tuple[Path, list[str], list[dict]]:
    from config.paths import get_ad_account_map_path

    path = Path(get_ad_account_map_path())
    if not path.is_file():
        return path, [], []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = [r for r in reader if (r.get("account_name") or "").strip()]
        return path, list(reader.fieldnames or []), rows


def _same(names, label: str) -> set:
    """ACL-3714: which of `names` are the account `label`. Equal apart from letter case, else the single name that
    differs in spaces; several such names are not guessed at (`same_name_row`)."""
    from src.meta_campaign_agent.ad_account_map import same_name_row

    folded = str(label or "").strip().casefold()
    own = {n for n in names if str(n).strip().casefold() == folded}
    return own or {same_name_row(names, label)} - {""}


def _unclear(names, label: str) -> bool:
    """Several names differ from `label` in spaces only: none of them is the account for sure."""
    return not _same(names, label) and sum(ua._name_key(n) == ua._name_key(label) for n in names) > 1


def _folded(name) -> str:
    return str(name or "").strip().casefold()


def _mine(label, chosen, others) -> bool:
    """ACL-3714: data saved under `label` belongs to the accounts `chosen` and not to `others`. The exact name decides
    first; a name differing in spaces only when exactly one chosen account and no other account has it."""
    folded = _folded(label)
    if folded in {_folded(n) for n in chosen}:
        return True
    if folded in {_folded(n) for n in others}:
        return False
    key = ua._name_key(label)
    return (len({_folded(n) for n in chosen if ua._name_key(n) == key}) == 1
            and not any(ua._name_key(n) == key for n in others))


def _by_connection(local: list[dict], listed: list, own_folder: bool):
    """ACL-3714: may a row be the Hub account whose name is not exactly its own? Never with another profile or ad
    account. A difference in spaces alone needs the same one known on both sides, or the person's own folder."""
    rows = {_folded(r.get("account_name")): r for r in local}
    hub = {_folded(a.get("account_name")): a for a in listed if isinstance(a, dict)}

    def same(row_name: str, name: str) -> bool:
        row, account = rows.get(_folded(row_name), {}), hub.get(_folded(name), {})
        if _other_connection(account, row):
            return False
        if own_folder or ua._name_key(row_name) != ua._name_key(name):
            return True
        return any(ua._ident(f, row.get(f)) and ua._ident(f, account.get(f)) for f in ("profile_id", "ad_account_id"))

    return same


def _owned(rows: list[str], names: list[str], foreign=(), same=None) -> dict:
    """ACL-3714: {row name: the account of `names` it is}. Exact names first, over all rows; then a single row and a
    single account differing in spaces (or equal by an explicit rule), never a row named exactly as somebody else's."""
    by = {_folded(n): n for n in names}
    out = {r: by[_folded(r)] for r in rows if _folded(r) in by}
    exact = {_folded(r) for r in out}
    others = {_folded(n) for n in foreign} - set(by)
    for name in by.values():
        if _folded(name) in exact:
            continue
        key = ua._name_key(name)
        near = {_folded(r): r for r in rows if ua._name_key(r) == key}
        if near:
            if len(near) != 1 or sum(ua._name_key(n) == key for n in by.values()) != 1:
                continue
            found = next(iter(near.values()))
        else:
            found = ua.hub_name(rows, name)          # another name of the same account, by an explicit rule
        if found and found not in out and _folded(found) not in others and (same is None or same(found, name)):
            out.update({r: name for r in rows if _folded(r) == _folded(found)})
    return out


def _unsure(rows: list[str], names: list[str], owned: dict, foreign=()) -> list[str]:
    """Rows that may be one of the person's accounts, but not for sure: nothing is taken or removed for them."""
    found = {_folded(n) for n in owned.values()}
    keys = {ua._name_key(n) for n in names if _folded(n) not in found}
    others = {_folded(n) for n in foreign}
    return [r for r in rows if r not in owned and ua._name_key(r) in keys and _folded(r) not in others]


def _links_of(links: list[dict], rows: list[str], names) -> list[dict]:
    """The countries of the accounts `names`, beside the other rows `rows` of the same map."""
    wanted = {_folded(n) for n in names}
    others = [n for n in rows if _folded(n) not in wanted]
    return [x for x in links if _mine(x["account_name"], names, others)]


def _similar_notes(names) -> list[dict]:
    return [{"account_name": n, "reason": "similar_names"} for n in dict.fromkeys(names)]


def leave_signed_out(email: str, hub: "dict | None") -> set[str]:
    """Accounts an earlier version stored while nobody was signed in are nobody's: no list shows them and they are not
    sent. Full rows go to `accounts_not_moved.json`, and the people who sign in are offered to add them.
    Name keys of the accounts this person was told about now."""
    from src.web import account_links, hidden_accounts

    new, keys = ua.added_signed_out()
    signed_in.settle(_base(), email)
    me, label = signed_in.person_id(email), signed_in.label(_base())
    if not keys or _first(label, me):
        return set()                             # the first person's own accounts go with all the others
    by_owner = ua._rows_by_owner(ua._read_pending_file(), "by_email")
    queued = by_owner.get(ua.UNSIGNED, [])
    # Somebody else was told already: this person has not been.
    also = [r["account_name"] for r in by_owner.get(ua._TOLD, []) if me not in (r.get("told") or [])]
    listed = hub.get("accounts") if isinstance(hub, dict) else None
    if isinstance(listed, list):
        mine = [str(a.get("account_name") or "") for a in listed if isinstance(a, dict) and not a.get("removed_at")]
    else:                                        # not changed since the last reading
        state = ua.load_state()
        mine = [n for n in state["names"] if not ua.is_removed(n)]
    mine += [r["account_name"] for r in ua.load_pending(email)]
    with signed_in.settings_folder():
        _path, _columns, rows = _read_map()
        links, hidden = account_links.load(), hidden_accounts.load()
    present = [r["account_name"] for r in rows]
    labels = [r["account_name"] for r in queued + by_owner.get(ua._TOLD, [])]
    theirs = set().union(*(_same(present, n) for n in labels)) if labels else set()
    unclear = [n for n in dict.fromkeys(new + also) if _unclear(present, n)]
    new_rows = set().union(*(_same(present, n) for n in new)) if new else set()
    rows = [r for r in rows if r["account_name"] in theirs]
    only_queued = [ua._add_row(r) for r in queued if not _same(present, r["account_name"])]

    def places(row: dict) -> list[dict]:
        return _links_of(links, present, [row["account_name"]])

    foreign = _listed_here()        # ACL-3755: all is read before the first write
    if saved := [r for r in rows if r["account_name"] in new_rows] + only_queued:
        # ACL-3755: a run that stopped later on (a busy file) has kept these rows already.
        kept = ua._load_json(_base() / LEFT_FILE, strict=True).get("entries")
        done = [(e.get("row"), e.get("links")) for e in (kept if isinstance(kept, list) else [])
                if isinstance(e, dict) and e.get("reason") == "signed_out"]

        def held(r: dict) -> bool:
            # Строка только из очереди беднее строки карты: после `_drop` это та же запись, если всё, что в ней
            # есть (значения и страны), уже лежит в сохранённой.
            return r in only_queued and any(
                isinstance(row, dict) and r.items() <= ua._add_row(row).items()
                and all(x in (links_ or []) for x in places(r)) for row, links_ in done)

        if fresh := [r for r in saved if (r, places(r)) not in done and not held(r)]:
            set_aside([{"person": "", "reason": "signed_out", "row": r, "links": places(r)} for r in fresh])
    owned = _owned(list(dict.fromkeys(present + new + also)), mine, foreign)
    told = [n for n in dict.fromkeys(new + also) if n not in owned and hidden_accounts._key(n) not in hidden]
    own_folder = not signed_in.tag()
    if own_folder:
        unclear += _drop([r for r in rows if r["account_name"] not in owned], links)
    ua.add_notes(email, [{"account_name": n, "reason": "signed_out"} for n in told] + _similar_notes(unclear))
    ua.settle_signed_out(gone=own_folder, me=me)
    return {ua._name_key(n) for n in told}


def _first(label: dict, me: str) -> bool:
    """This person is the first one ever signed in on this computer and has not had the one-time change yet."""
    return bool(label.get("first")) and label["worker"] == me and me not in label["checked"]


def _stored_signed_out() -> set[str]:
    """Names of accounts added while nobody was signed in, now or before the update."""
    now = ua._rows_by_owner(ua._read_pending_file(), "by_email")
    before = ua._rows_by_owner(ua._load_json(_base() / signed_in.FOLDER / signed_in.BEFORE / ua._PENDING_FILE, strict=True), "by_email")
    return {r["account_name"] for r in now.get(ua.UNSIGNED, []) + now.get(ua._TOLD, []) + before.get(ua.UNSIGNED, [])}


def _listed_here() -> set[str]:
    """Names of the accounts the Hub gave to anybody who has been signed in on this computer."""
    base = _base()
    return {n for path in [base / ua._STATE_FILE, *(base / signed_in.FOLDER).glob(f"*/{ua._STATE_FILE}")]
            for n in ua._load_json(path, strict=True).get("names") or [] if isinstance(n, str)}


def _has_change(label: dict, me: str) -> bool:
    """The one-time change of this person is still to be made."""
    return me not in label["checked"] and (label["person"] == me or label["worker"] in (me, signed_in.ANYBODY))


def waits(email: str) -> bool:
    """The one-time change of this person was not finished: the Hub did not answer for all of it."""
    return bool(email) and _has_change(signed_in.label(_base()), signed_in.person_id(email))


@ua.reads_rows
def run(http: ua.Http, key: str, told: "set[str] | frozenset" = frozenset()) -> bool:
    """True when something changed here or in the Hub: the caller reads the list again. `told` - names the person was
    already told about in this sync."""
    base, email = _base(), ua._email_of(key)
    if not email:
        return False
    signed_in.settle(base, email)
    me, label = signed_in.person_id(email), signed_in.label(base)
    own_folder, claims = label["person"] == me, label["worker"] == me
    if not _has_change(label, me):
        return False
    with signed_in.settings_folder() if own_folder else signed_in.before_update():
        _path, columns, rows = _read_map()
        from src.web import account_links, hidden_accounts, user_settings

        hidden = hidden_accounts.load()
    done = False
    if rows:
        status, _h, data = ua._get_my_accounts(http, key, "")
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
            return False
        removed = user_settings.removed_links(http, key)
        if removed is None:
            return False
        listed = [a for a in data["accounts"] if isinstance(a, dict) and str(a.get("account_name") or "").strip()]
        active = [str(a["account_name"]) for a in listed if not a.get("removed_at")]
        gone = [str(a["account_name"]) for a in listed if a.get("removed_at")]
        # ACL-3714: whose row it is, decided once for the whole run.
        names, foreign = [r["account_name"] for r in rows], _listed_here()
        owned = _owned(names, active + gone, foreign, _by_connection(rows, listed, own_folder))
        unsure = _unsure(names, active + gone, owned, foreign)
        listed_now = set(active)
        # ACL-3601: an account an older version marked as hidden here and nobody has is removed, not offered. Its
        # row is kept with the accounts that were not moved.
        marked = [r for r in rows if hidden_accounts._key(r["account_name"]) in hidden
                  and owned.get(r["account_name"]) not in listed_now and r["account_name"] not in unsure]
        offer = [r for r in rows if hidden_accounts._key(r["account_name"]) not in hidden
                 and r["account_name"] not in owned and r["account_name"] not in unsure]
        # A second row spelled like an account the person already has: the Hub reads both names as one (`_add_row`
        # joins the spaces), so it cannot be claimed. It is not theirs: kept aside as not moved, and named.
        spelled_mine = {ua._name_key(n): n for n in owned.values()}
        alike = [r for r in offer if ua._name_key(r["account_name"]) in spelled_mine]
        offer = [r for r in offer if r not in alike]
        # An account another person of this computer added and the Hub does not have yet is theirs.
        def queued(found) -> set:
            return set(_owned(names, list(found)))

        theirs = queued(ua.waiting_for_others(email))
        nobodys = set() if _first(label, me) else queued(_stored_signed_out())
        waiting = queued(r["account_name"] for r in ua.load_pending(email))
        kept, free, claim = [], [], []
        for r in offer:
            name = r["account_name"]
            if name in theirs:
                kept.append((r, WAITING))
            elif name in waiting:                # this person added it: the queue sends it
                claim += [r] if claims else []
            elif claims and name not in nobodys:
                claim.append(r)
            else:
                free.append(r)
        # Two rows nobody has that differ in spaces only: the Hub would take one of them. Neither is claimed.
        spelled: dict = {}
        for r in claim:
            spelled.setdefault(ua._name_key(r["account_name"]), set()).add(_folded(r["account_name"]))
        twins = [r["account_name"] for r in claim if len(spelled[ua._name_key(r["account_name"])]) > 1]
        unsure += twins
        claim = [r for r in claim if r["account_name"] not in twins]
        added, later, taken, refused = _offer(http, list({
            ua._name_key(r["account_name"]): r for r in reversed(claim)}.values())[::-1])
        if added is None:
            return False
        if own_folder or claims:
            taken += kept
        if own_folder:
            unclear = _leave_out(me, taken + [(r, "") for r in free + marked + alike])
        else:
            others = {_folded(n) for n in foreign}           # known to be somebody's: nothing to choose
            free = [r for r in free if _folded(r["account_name"]) not in others]
            mine = [r for r in rows if owned.get(r["account_name"]) in listed_now] + added + later + [
                r for r, _why in refused]
            unclear = _copy_here(columns, mine, removed)
        if not user_settings.has_snapshot(email):            # otherwise the settings sync knows what is newer
            links = account_links.load()
            still = _still(links, removed)
            for x in links:
                if x not in still:
                    account_links.unlink(x["account_name"], x["kind"], x["value"])
        ua.queue_pending(email, later)
        ua.add_notes(email, [{"account_name": r["account_name"], "reason": "claimed"} for r in added]
                     + [{"account_name": r["account_name"], "by_name": who, "reason": "not_moved"}
                             for r, who in taken]
                     + [{"account_name": r["account_name"], "reason": "not_moved",
                         "like": spelled_mine[ua._name_key(r["account_name"])]} for r in alike]
                     + [{"account_name": r["account_name"], "reason": "unlisted"} for r in free
                        if ua._name_key(r["account_name"]) not in told]
                     + [{"account_name": r["account_name"], "reason": "refused", "error": why} for r, why in refused]
                     + _similar_notes(unsure + unclear))
        if own_folder and (taken or free or alike):
            log.warning("One-time account change: %s account(s) are not in this person's list in the Hub and were not "
                        "moved; see %s.", len(taken) + len(free) + len(alike), LEFT_FILE)
        done = True
    if _first(label, me):
        ua.settle_signed_out(gone=True)          # they went with the other accounts
    signed_in.write_label(base, label["person"], [*label["checked"], me], label["worker"], first=label["first"])
    return done


def _offer(http: ua.Http, rows: list[dict]) -> tuple:
    """(added, to repeat, [(row, holder)], [(row, reason)]); (None, ...) - the Hub did not answer for all of them."""
    added, later, taken, refused = [], [], [], []
    for i in range(0, len(rows), CHUNK):
        part = rows[i:i + CHUNK]
        answer = ua.add_to_hub(part, http)
        if answer["status"] == "refused":        # one row the Hub cannot read refuses the whole request
            if len(part) == 1:
                refused.append((part[0], answer["error"]))
                continue
            for row in part:
                one = _offer(http, [row])
                if one[0] is None:
                    return None, [], [], []
                for total, got in zip((added, later, taken, refused), one):
                    total.extend(got)
            continue
        if answer["status"] != "ok":
            return None, [], [], []
        for row in part:
            got = answer["results"].get(ua._name_key(row["account_name"])) or {}
            if got.get("status") in ("added", "already_mine"):
                added.append(row)
            elif got.get("similar_to"):         # ACL-3720: a new twin name; the row stays on this computer
                refused.append((row, ua.similar_refusal(got["similar_to"])))
            elif got.get("status") == "taken":
                taken.append((row, got.get("by_name")))
            else:
                later.append(row)
    return added, later, taken, refused


def _kept(names: "list[str]") -> tuple[list[str], list[dict]]:
    """(columns, rows with their countries under "links") of accounts left on this computer, as it knew them."""
    from src.web import account_links

    with signed_in.before_update():
        _path, columns, rows = _read_map()
        links = account_links.load()
    present = [r["account_name"] for r in rows]
    saved = ua._load_json(_base() / LEFT_FILE, strict=True).get("entries")
    newer = [e for e in (saved if isinstance(saved, list) else [])       # newer than the copy
             if isinstance(e, dict) and isinstance(e.get("row"), dict)
             and (e.get("reason") == "signed_out" or e.get("with") == "")]
    kept = []
    for name in names:
        row, places = {}, []
        if hit := _same(present, name):
            own = name if name in hit else next(n for n in present if n in hit)
            row = next(r for r in reversed(rows) if r["account_name"] == own)
            places = _links_of(links, present, hit)
        aside = _same([str(e["row"].get("account_name") or "") for e in newer], name)
        for e in newer:
            if e["row"].get("account_name") in aside:
                row = {**row, **{f: v for f, v in e["row"].items() if v}}
                places = e.get("links") or places
        entry = {"row": row or {"account_name": name}, "links": places}
        if not row and _unclear(present, name):
            entry["unclear"] = True
        kept.append(entry)
    columns = list(dict.fromkeys([*columns, *(f for x in kept for f in x["row"])]))
    return columns, kept


def _still(links: list[dict], removed: "list[tuple[str, str, str]]") -> list[dict]:
    """Countries without those the person removed on another computer (`user_settings.removed_links`)."""
    from src.web.user_settings import _same_value

    names = {x["account_name"] for x in links}

    def gone(x: dict, name: str) -> bool:
        if not ua.hub_name([name], x["account_name"]):
            return False
        # Другое название по правилу - тот же аккаунт; разница в пробелах - только если своего названия нет.
        return ua._name_key(name) != ua._name_key(x["account_name"]) or x["account_name"] in _same(names, name)

    return [x for x in links if not any(
        x["kind"] == kind and _same_value(kind, x["value"], value) and gone(x, name)
        for name, kind, value in removed)]


def _bring(columns: list[str], kept: list[dict], removed: "list[tuple[str, str, str]]") -> list[str]:
    """Put accounts left on this computer into the person's own list, with everything saved about them.
    Names that were not written because several similar rows could be the account."""
    from src.web import account_links

    _path, _columns, own = _read_map()
    have = [r["account_name"] for r in own]
    # The list may have the account under its other name: one row, never two.
    kept = [k for k in kept if ua._name_key(k["row"]["account_name"]) in {ua._name_key(n) for n in have}
            or not ua.hub_name(have, k["row"]["account_name"])]
    rows = [k["row"] for k in kept if not k.get("unclear")]
    unclear = [k["row"]["account_name"] for k in kept if k.get("unclear")]
    if signed_in.tag():
        unclear += _copy_here(columns, rows, removed)
    else:                                        # the work itself has never left the settings folder
        unclear += _write_rows(columns, rows)
    for k in kept:
        if k["row"]["account_name"] in unclear:
            continue
        for x in _still(k["links"], removed):
            account_links.link(k["row"]["account_name"], x["kind"], x["value"], buyer="")
    ua.restore(k["row"]["account_name"] for k in kept)
    return unclear


def _offered_rows(offered: list[str]) -> tuple[list[str], list[dict]]:
    """All names an offered account can be confused with (the rows of the source map and the offered names), and the
    rows."""
    with signed_in.before_update():
        _path, _columns, rows = _read_map()
    return list(dict.fromkeys([*(r["account_name"] for r in rows), *offered])), rows


def complete_offered(http: ua.Http, key: str, accounts: list) -> bool:
    """The Hub gives the person an account they were only told about: it gets what the computer kept.
    False: the Hub did not say which countries were removed, and it has to be done again."""
    from src.web import user_settings

    email = ua._email_of(key)
    waiting = ua.offered(email)
    active = [str(a.get("account_name") or "") for a in accounts if isinstance(a, dict) and not a.get("removed_at")]
    source, local = _offered_rows(waiting)
    owned = _owned(source, active, _listed_here(), _by_connection(local, accounts, False))
    if mine := [n for n in waiting if n in owned]:
        removed = user_settings.removed_links(http, key)
        if removed is None:
            return False
        unclear = _bring(*_kept(mine), removed)
        ua.drop_offered(email, mine)
        ua.add_notes(email, _similar_notes(unclear))
    return True


@ua.reads_rows
def add_offered(names: list[str], http: "ua.Http | None" = None) -> dict:
    """The person chose the accounts of the line: save them in the Hub with their connection and show them.

    {'status': 'ok', 'added': [names], 'taken': [{account_name, by_name}], 'refused': [{account_name, error}]};
    {'status': 'offline'} - the Hub did not answer and nothing changed here."""
    from src.web import user_settings

    http = http or ua._urllib_http
    if not ua._lock.acquire(timeout=30):         # a sync or another press
        return {"status": "offline"}
    try:
        key = ua.load_key()
        email = ua._email_of(key)
        wanted = {ua._name_key(n) for n in names}
        listed = [n for n in ua.offered(email) if ua._name_key(n) in wanted] if email else []
        if not email or not listed:
            return {"status": "ok" if email else "offline", "added": [], "taken": [], "refused": [], "later": []}
        try:
            status, _h, data = ua._get_my_accounts(http, key, "")
            removed = user_settings.removed_links(http, key)
        except Exception:  # noqa: BLE001 - no network
            return {"status": "offline"}
        if removed is None or status != 200 or not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
            return {"status": "offline"}
        active = [str(a.get("account_name") or "") for a in data["accounts"]
                  if isinstance(a, dict) and not a.get("removed_at")]
        source, local = _offered_rows(listed)
        others = set(_owned(source, list(ua.waiting_for_others(email))))
        owned = _owned(source, active, _listed_here(), _by_connection(local, data["accounts"], False))
        columns, kept = _kept(listed)
        rows = {ua._name_key(n): k["row"] for n, k in zip(listed, kept)}
        taken = [(rows[ua._name_key(n)], WAITING) for n in listed if n in others]
        have = [n for n in listed if n not in others and n in owned]
        skip = {ua._name_key(n) for n in [*have, *(n for n in listed if n in others)]}
        added, later, gone, refused = _offer(http, [r for name, r in rows.items() if name not in skip])
        if added is None or later and not added and not have:
            return {"status": "offline"}
        mine = {ua._name_key(r["account_name"]) for r in added} | {ua._name_key(n) for n in have}
        unclear = _bring(columns, [k for k in kept if ua._name_key(k["row"]["account_name"]) in mine], removed)
        taken += gone
        ua.drop_offered(email, [n for n in listed if ua._name_key(n) in mine] + [r["account_name"] for r, _who in taken])
        ua.add_notes(email, _similar_notes(unclear))
        return {"status": "ok", "added": [n for n in listed if ua._name_key(n) in mine],
                "taken": [{"account_name": r["account_name"], "by_name": who} for r, who in taken],
                "refused": [{"account_name": r["account_name"], "error": why} for r, why in refused],
                "later": [r["account_name"] for r in later]}
    finally:
        ua._lock.release()


def set_aside(entries: list[dict]) -> None:
    """Keep full local rows, with the columns that never leave this computer, before the list loses or changes them."""
    from config.paths import _atomic_write

    path = _base() / LEFT_FILE
    saved = ua._load_json(path, strict=True)     # ACL-3752: здесь и ниже занятый файл не «пустой»: прерываем, повторят
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    kept = saved.get("entries") if isinstance(saved.get("entries"), list) else []
    _atomic_write(path, json.dumps({"entries": kept + [{"at": at, **e} for e in entries]}, ensure_ascii=False,
                                   indent=2).encode("utf-8"))


def _leave_out(me: str, taken: list[tuple]) -> list[str]:
    """Take other people's accounts off this list; the rows and their countries are saved first."""
    from src.web import account_links

    if not taken:
        return []
    _path, _columns, now = _read_map()
    present = [r["account_name"] for r in now]
    links = account_links.load()
    set_aside([{"person": me, "with": who, "row": row, "links": _links_of(links, present, [row["account_name"]])}
               for row, who in taken])
    return _drop([r for r, _who in taken], links)


def _drop(rows: list[dict], links: list[dict]) -> list[str]:
    """Remove the own row and countries of each account. Names left as they are: several similar rows."""
    from config.paths import write_csv_atomic
    from src.web import account_links

    if not rows:
        return []
    path, columns, now = _read_map()             # a row saved while the Hub was answering stays
    present = [r["account_name"] for r in now]
    gone, unclear = set(), []
    for r in rows:
        gone |= _same(present, r["account_name"])
        if _unclear(present, r["account_name"]):
            unclear.append(r["account_name"])
    for x in _links_of(links, present, gone):
        account_links.unlink(x["account_name"], x["kind"], x["value"])
    write_csv_atomic(path, columns, [r for r in now if r["account_name"] not in gone])
    return unclear


def _other_connection(own: dict, old: dict) -> bool:
    for field in ("profile_id", "ad_account_id"):
        a, b = ua._ident(field, own.get(field)), ua._ident(field, old.get(field))
        if a and b and a != b:
            return True
    return False


def _filled(own: dict, old: dict) -> dict:
    """The person's own row with what only this computer knew about the same connection."""
    if _other_connection(own, old):
        return own
    return {**own, **{f: v for f, v in old.items() if v and not own.get(f)}}


def _merged(new: dict, old: dict, depth: int) -> dict:
    """Both, down to the entries at `depth`; what the person already has in their own folder wins."""
    out = dict(new)
    for k, v in old.items():
        if k not in new:
            out[k] = v
        elif depth > 1 and isinstance(v, dict) and isinstance(new[k], dict):
            out[k] = _merged(new[k], v, depth - 1)
        elif depth > 1 and isinstance(v, list) and isinstance(new[k], list):
            out[k] = new[k] + [x for x in v if x not in new[k]]
    return out


def _write_rows(columns: list[str], rows: list[dict]) -> list[str]:
    """Each incoming row completes its own row or is added. Names left unwritten: several similar rows."""
    from config.paths import write_csv_atomic

    path, have, own = _read_map()
    present = [r["account_name"] for r in own]
    incoming = {r["account_name"]: r for r in rows}
    folded = {n.strip().casefold() for n in incoming}
    into, new, unclear = {}, [], []
    for name, row in incoming.items():
        hit = _same(present, name)
        if hit and name.strip().casefold() not in {n.strip().casefold() for n in hit}:
            # Совпадение только по пробелам: строка с другим подключением или со своей входящей - чужая.
            hit = {n for n in hit if n.strip().casefold() not in folded and n not in into
                   and not any(_other_connection(r, row) for r in own if r["account_name"] == n)}
        if hit:
            into.update(dict.fromkeys(hit, row))
        elif _unclear(present, name):
            unclear.append(name)
        else:
            new.append(row)
    fields = list(dict.fromkeys([*columns, *have]))
    write_csv_atomic(path, fields, [_filled(r, into.get(r["account_name"]) or {}) for r in own] + new)
    return unclear


def _copy_here(columns: list[str], rows: list[dict], removed: "list[tuple[str, str, str]]") -> list[str]:
    """The person's accounts out of somebody else's folder: full rows, countries, and everything saved about these
    accounts. Work the person did here before this run (a sync that failed) stays and is completed."""
    from config.paths import _atomic_write, person_dir
    from src.web import account_links

    unclear = _write_rows(columns, rows)
    rows = [r for r in rows if r["account_name"] not in unclear]
    chosen = [r["account_name"] for r in rows]
    own = {_folded(n) for n in chosen}
    with signed_in.before_update():
        _path, _columns, source = _read_map()
        others = [n for n in [*(r["account_name"] for r in source), *_listed_here()] if _folded(n) not in own]
        links = _links_of(account_links.load(), others, chosen)

    def mine(label) -> bool:
        return _mine(label, chosen, others)
    for x in _still(links, removed):
        account_links.link(x["account_name"], x["kind"], x["value"], buyer="")
    here, base = Path(person_dir()), _base() / signed_in.FOLDER / signed_in.BEFORE

    def put(name: str, data: dict, depth: int = 1) -> None:
        if data:
            now = ua._load_json(here / name, strict=True)
            both = _merged(now, data, depth)
            if both != now:
                _atomic_write(here / name, json.dumps(both, ensure_ascii=False).encode("utf-8"))

    for file in base.glob("builder_drafts*.json"):
        keep = (ua._load_json(file, strict=True).get("docs") or {}).get("keep")
        data = keep.get("data") if isinstance(keep, dict) else None
        if ".older." in file.name or ".corrupt" in file.name or not isinstance(data, dict):
            continue
        now = ((ua._load_json(here / file.name, strict=True).get("docs") or {}).get("keep") or {}).get("data") or {}
        removed = now.get("removed") or {}
        forms = {k: v for k, v in (data.get("forms") or {}).items()
                 if mine(k.rpartition("|")[2]) and k not in removed}
        put(file.name, {"docs": {"keep": {**keep, "data": {**{k: v for k, v in data.items() if k != "lifecycle"},
                                                           "forms": forms, "removed": {}}}}} if forms else {}, 5)
    for file in base.glob("builder_lifecycle*.json"):
        saved = ua._load_json(file, strict=True)
        entries = {k: v for k, v in (saved.get("entries") or {}).items()
                   if mine(k.rpartition("#")[0].rpartition("|")[2])}
        put(file.name, {**saved, "entries": entries} if entries else {}, 2)
    for name in ("account_landings.json", "account_domains.json"):
        put(name, {k: v for k, v in ua._load_json(base / name, strict=True).items() if mine(k)})
    notes = ua._load_json(base / "account_notes.json", strict=True).get("notes")
    notes = {k: v for k, v in notes.items() if mine(k)} if isinstance(notes, dict) else {}
    put("account_notes.json", {"notes": notes, "countries": {}} if notes else {}, 2)
    cm = base / "selected_cm.txt"
    if cm.is_file() and not (here / cm.name).exists():
        _atomic_write(here / cm.name, cm.read_bytes())
    _copy_work(base, here, chosen, others, put)
    return unclear


def _copy_work(base: Path, here: Path, chosen: list, others: list, put) -> None:
    """Results and settings of the person's work: by account, and goals and rules by the "Logged as" name they used."""
    from config import paths
    from config.paths import _atomic_write, _read_bytes_when_free
    from src.analysis_agent.rules import store as rules
    from src.web import builder_hidden, goals, limited_qa
    from src.web.buyer import get_selected_cm

    def lines(path: Path) -> list[str]:
        try:        # ACL-3752: занятый файл не пустой - прерываем перенос, его повторят
            return _read_bytes_when_free(path).decode("utf-8").splitlines()
        except (FileNotFoundError, ValueError):
            return []

    def mine(label) -> bool:
        return _mine(label, chosen, others)

    def label(line: str) -> str:
        try:
            return json.loads(line).get("account_label") or ""
        except (ValueError, AttributeError):
            return ""

    statuses = Path(paths.get_draft_status_path()).name
    put(statuses, {k: v for k, v in ua._load_json(base / statuses, strict=True).items() if mine(k)})
    history = Path(paths.get_publish_history_path()).name
    added = [x for x in lines(base / history) if mine(label(x))]
    now = lines(here / history)
    if added := [x for x in added if x not in now]:
        _atomic_write(here / history, ("\n".join(added + now) + "\n").encode("utf-8"))
    keys = ({limited_qa.history_account_key(n) for n in chosen}
            - {limited_qa.history_account_key(n) for n in others} - {""})
    old = ua._load_json(base / limited_qa._HISTORY_NAME, strict=True)
    asked = [r for r in old.get("requests") or [] if isinstance(r, dict)
             and (mine(r.get("facebook_account"))
                  or limited_qa.history_account_key(r.get("facebook_account")) in keys)]
    put(limited_qa._HISTORY_NAME, {**old, "requests": asked} if asked else {}, 2)
    hidden = Path(paths.get_builder_hidden_path()).name
    old = ua._load_json(base / hidden, strict=True)
    buyers = old.get("buyers") if isinstance(old.get("buyers"), dict) else {}
    accounts = ({builder_hidden._account_key(n) for n in chosen}
                - {builder_hidden._account_key(n) for n in others})
    buyers = {b: kept for b, items in buyers.items() if isinstance(items, dict)
              and (kept := {k: v for k, v in items.items()
                            if k.rpartition("|")[2] in accounts or mine(k.rpartition("|")[2])})}
    put(hidden, {**old, "buyers": buyers} if buyers else {}, 3)
    who = get_selected_cm().strip()
    own = ua._load_json(base / "goals.json", strict=True).get(who) if who else None
    put(goals.goals_path().name, {who: own} if own is not None else {})
    old = ua._load_json(base / rules.RULES_FILE, strict=True)
    kept = old.get("rules") if isinstance(old.get("rules"), dict) else {}
    # A permission to act without asking is never copied: the other person's rule may still have it.
    kept = {k: {**r, "grant": None, "mode": "suggest" if r.get("mode") == "automatic" else r.get("mode")}
            for k, r in kept.items() if isinstance(r, dict) and who and r.get("owner_cm") == who}
    put(rules.RULES_FILE, {**old, "rules": kept} if kept else {}, 2)
