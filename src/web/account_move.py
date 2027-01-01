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
    fresh = {ua._name_key(n) for n in new}
    with signed_in.settings_folder():
        _path, _columns, rows = _read_map()
        links, hidden = account_links.load(), hidden_accounts.load()
    rows = [r for r in rows if ua._name_key(r["account_name"]) in keys]
    here = {ua._name_key(r["account_name"]) for r in rows}
    only_queued = [ua._add_row(r) for r in queued if ua._name_key(r["account_name"]) not in here]

    def places(row: dict) -> list[dict]:
        return [x for x in links if ua._name_key(x["account_name"]) == ua._name_key(row["account_name"])]

    if saved := [r for r in rows if ua._name_key(r["account_name"]) in fresh] + only_queued:
        set_aside([{"person": "", "reason": "signed_out", "row": r, "links": places(r)} for r in saved])
    told = [n for n in dict.fromkeys(new + also) if not ua.hub_name(mine, n) and hidden_accounts._key(n) not in hidden]
    ua.add_notes(email, [{"account_name": n, "reason": "signed_out"} for n in told])
    own_folder = not signed_in.tag()
    if own_folder:
        _drop([r for r in rows if not ua.hub_name(mine, r["account_name"])], links)
    ua.settle_signed_out(gone=own_folder, me=me)
    return {ua._name_key(n) for n in told}


def _first(label: dict, me: str) -> bool:
    """This person is the first one ever signed in on this computer and has not had the one-time change yet."""
    return bool(label.get("first")) and label["worker"] == me and me not in label["checked"]


def _stored_signed_out() -> set[str]:
    """Name keys of accounts added while nobody was signed in, now or before the update."""
    before = ua._rows_by_owner(ua._load_json(_base() / signed_in.FOLDER / signed_in.BEFORE / ua._PENDING_FILE), "by_email")
    return ua.added_signed_out()[1] | {ua._name_key(r["account_name"]) for r in before.get(ua.UNSIGNED, [])}


def _listed_here() -> set[str]:
    """Name keys of the accounts the Hub gave to anybody who has been signed in on this computer."""
    base = _base()
    return {ua._name_key(n) for path in [base / ua._STATE_FILE, *(base / signed_in.FOLDER).glob(f"*/{ua._STATE_FILE}")]
            for n in ua._load_json(path).get("names") or [] if isinstance(n, str)}


def _has_change(label: dict, me: str) -> bool:
    """The one-time change of this person is still to be made."""
    return me not in label["checked"] and (label["person"] == me or label["worker"] in (me, signed_in.ANYBODY))


def waits(email: str) -> bool:
    """The one-time change of this person was not finished: the Hub did not answer for all of it."""
    return bool(email) and _has_change(signed_in.label(_base()), signed_in.person_id(email))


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
        # ACL-3601: an account an older version marked as hidden here and nobody has is removed, not offered. Its
        # row is kept with the accounts that were not moved.
        marked = [r for r in rows if hidden_accounts._key(r["account_name"]) in hidden
                  and not ua.hub_name(active, r["account_name"])]
        offer = [r for r in rows if hidden_accounts._key(r["account_name"]) not in hidden
                 and not ua.hub_name(active, r["account_name"]) and not ua.hub_name(gone, r["account_name"])]
        # An account another person of this computer added and the Hub does not have yet is theirs.
        theirs, nobodys = ua.waiting_for_others(email), set() if _first(label, me) else _stored_signed_out()
        waiting = {ua._name_key(r["account_name"]) for r in ua.load_pending(email)}
        kept, free, claim = [], [], []
        for r in offer:
            name = ua._name_key(r["account_name"])
            if name in theirs:
                kept.append((r, WAITING))
            elif name in waiting:                # this person added it: the queue sends it
                claim += [r] if claims else []
            elif claims and name not in nobodys:
                claim.append(r)
            else:
                free.append(r)
        added, later, taken, refused = _offer(http, list({
            ua._name_key(r["account_name"]): r for r in reversed(claim)}.values())[::-1])
        if added is None:
            return False
        if own_folder or claims:
            taken += kept
        if own_folder:
            _leave_out(me, taken + [(r, "") for r in free + marked])
        else:
            others = _listed_here()              # known to be somebody's: nothing to choose
            free = [r for r in free if ua._name_key(r["account_name"]) not in others]
            mine = [r for r in rows if ua.hub_name(active, r["account_name"])] + added + later + [
                r for r, _why in refused]
            _copy_here(columns, mine, removed)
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
                     + [{"account_name": r["account_name"], "reason": "unlisted"} for r in free
                        if ua._name_key(r["account_name"]) not in told]
                     + [{"account_name": r["account_name"], "reason": "refused", "error": why} for r, why in refused])
        if own_folder and (taken or free):
            log.warning("One-time account change: %s account(s) are not in this person's list in the Hub and were not "
                        "moved; see %s.", len(taken) + len(free), LEFT_FILE)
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
    keys = {ua._name_key(n) for n in names}
    found = {}
    for r in rows:
        key = ua._name_key(r["account_name"])
        if key in keys:
            found[key] = {"row": r, "links": [x for x in links if ua._name_key(x["account_name"]) == key]}
    saved = ua._load_json(_base() / LEFT_FILE).get("entries")
    for e in saved if isinstance(saved, list) else []:       # newer than the copy
        row = e.get("row") if isinstance(e, dict) else None
        if isinstance(row, dict) and (e.get("reason") == "signed_out" or e.get("with") == ""):
            key = ua._name_key(row.get("account_name"))
            if key in keys:
                old = found.get(key) or {"row": {}, "links": []}
                found[key] = {"row": {**old["row"], **{f: v for f, v in row.items() if v}},
                              "links": e.get("links") or old["links"]}
    columns = list(dict.fromkeys([*columns, *(f for x in found.values() for f in x["row"])]))
    return columns, [found.get(ua._name_key(n)) or {"row": {"account_name": n}, "links": []} for n in names]


def _still(links: list[dict], removed: "list[tuple[str, str, str]]") -> list[dict]:
    """Countries without those the person removed on another computer (`user_settings.removed_links`)."""
    from src.web.user_settings import _same_value

    return [x for x in links if not any(
        x["kind"] == kind and _same_value(kind, x["value"], value) and ua.hub_name([name], x["account_name"])
        for name, kind, value in removed)]


def _bring(columns: list[str], kept: list[dict], removed: "list[tuple[str, str, str]]") -> None:
    """Put accounts left on this computer into the person's own list, with everything saved about them."""
    from src.web import account_links

    _path, _columns, own = _read_map()
    have = [r["account_name"] for r in own]
    # The list may have the account under its other name: one row, never two.
    kept = [k for k in kept if ua._name_key(k["row"]["account_name"]) in {ua._name_key(n) for n in have}
            or not ua.hub_name(have, k["row"]["account_name"])]
    rows = [k["row"] for k in kept]
    if signed_in.tag():
        _copy_here(columns, rows, removed)
    else:                                        # the work itself has never left the settings folder
        _write_rows(columns, rows)
    for k in kept:
        for x in _still(k["links"], removed):
            account_links.link(k["row"]["account_name"], x["kind"], x["value"], buyer="")
    ua.restore(k["row"]["account_name"] for k in kept)


def complete_offered(http: ua.Http, key: str, accounts: list) -> bool:
    """The Hub gives the person an account they were only told about: it gets what the computer kept.
    False: the Hub did not say which countries were removed, and it has to be done again."""
    from src.web import user_settings

    email = ua._email_of(key)
    waiting = ua.offered(email)
    active = [str(a.get("account_name") or "") for a in accounts if isinstance(a, dict) and not a.get("removed_at")]
    if mine := [n for n in waiting if ua.hub_name(active, n)]:
        removed = user_settings.removed_links(http, key)
        if removed is None:
            return False
        _bring(*_kept(mine), removed)
        ua.drop_offered(email, mine)
    return True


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
        others = ua.waiting_for_others(email)
        columns, kept = _kept(listed)
        rows = {ua._name_key(n): k["row"] for n, k in zip(listed, kept)}
        taken = [(rows[ua._name_key(n)], WAITING) for n in listed if ua._name_key(n) in others]
        have = [n for n in listed if ua._name_key(n) not in others and ua.hub_name(active, n)]
        skip = {ua._name_key(n) for n in have} | others
        added, later, gone, refused = _offer(http, [r for name, r in rows.items() if name not in skip])
        if added is None or later and not added and not have:
            return {"status": "offline"}
        mine = {ua._name_key(r["account_name"]) for r in added} | {ua._name_key(n) for n in have}
        _bring(columns, [k for k in kept if ua._name_key(k["row"]["account_name"]) in mine], removed)
        taken += gone
        ua.drop_offered(email, [n for n in listed if ua._name_key(n) in mine] + [r["account_name"] for r, _who in taken])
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
    saved = ua._load_json(path)
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    kept = saved.get("entries") if isinstance(saved.get("entries"), list) else []
    _atomic_write(path, json.dumps({"entries": kept + [{"at": at, **e} for e in entries]}, ensure_ascii=False,
                                   indent=2).encode("utf-8"))


def _leave_out(me: str, taken: list[tuple]) -> None:
    """Take other people's accounts off this list; the rows and their countries are saved first."""
    from src.web import account_links

    if not taken:
        return
    names = {ua._name_key(r["account_name"]) for r, _who in taken}
    links = [x for x in account_links.load() if ua._name_key(x["account_name"]) in names]
    set_aside([{"person": me, "with": who, "row": row,
                "links": [x for x in links if ua._name_key(x["account_name"]) == ua._name_key(row["account_name"])]}
               for row, who in taken])
    _drop([r for r, _who in taken], links)


def _drop(rows: list[dict], links: list[dict]) -> None:
    from config.paths import write_csv_atomic
    from src.web import account_links

    names = {ua._name_key(r["account_name"]) for r in rows}
    if not names:
        return
    for x in links:
        if ua._name_key(x["account_name"]) in names:
            account_links.unlink(x["account_name"], x["kind"], x["value"])
    path, columns, now = _read_map()             # a row saved while the Hub was answering stays
    write_csv_atomic(path, columns, [r for r in now if ua._name_key(r["account_name"]) not in names])


def _filled(own: dict, old: dict) -> dict:
    """The person's own row with what only this computer knew about the same connection."""
    for field in ("profile_id", "ad_account_id"):
        a, b = ua._ident(field, own.get(field)), ua._ident(field, old.get(field))
        if a and b and a != b:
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


def _write_rows(columns: list[str], rows: list[dict]) -> None:
    from config.paths import write_csv_atomic

    path, have, own = _read_map()
    old = {ua._name_key(r["account_name"]): r for r in rows}
    known = {ua._name_key(r["account_name"]) for r in own}
    fields = list(dict.fromkeys([*columns, *have]))
    write_csv_atomic(path, fields, [_filled(r, old.get(ua._name_key(r["account_name"])) or {}) for r in own]
                     + [r for name, r in old.items() if name not in known])


def _copy_here(columns: list[str], rows: list[dict], removed: "list[tuple[str, str, str]]") -> None:
    """The person's accounts out of somebody else's folder: full rows, countries, and everything saved about these
    accounts. Work the person did here before this run (a sync that failed) stays and is completed."""
    from config.paths import _atomic_write, person_dir
    from src.web import account_links

    _write_rows(columns, rows)
    names = {ua._name_key(r["account_name"]) for r in rows}
    with signed_in.before_update():
        links = [x for x in account_links.load() if ua._name_key(x["account_name"]) in names]
    for x in _still(links, removed):
        account_links.link(x["account_name"], x["kind"], x["value"], buyer="")
    here, base = Path(person_dir()), _base() / signed_in.FOLDER / signed_in.BEFORE

    def put(name: str, data: dict, depth: int = 1) -> None:
        if data:
            now = ua._load_json(here / name)
            both = _merged(now, data, depth)
            if both != now:
                _atomic_write(here / name, json.dumps(both, ensure_ascii=False).encode("utf-8"))

    for file in base.glob("builder_drafts*.json"):
        keep = (ua._load_json(file).get("docs") or {}).get("keep")
        data = keep.get("data") if isinstance(keep, dict) else None
        if ".older." in file.name or ".corrupt" in file.name or not isinstance(data, dict):
            continue
        now = ((ua._load_json(here / file.name).get("docs") or {}).get("keep") or {}).get("data") or {}
        removed = now.get("removed") or {}
        forms = {k: v for k, v in (data.get("forms") or {}).items()
                 if ua._name_key(k.rpartition("|")[2]) in names and k not in removed}
        put(file.name, {"docs": {"keep": {**keep, "data": {**{k: v for k, v in data.items() if k != "lifecycle"},
                                                           "forms": forms, "removed": {}}}}} if forms else {}, 5)
    for file in base.glob("builder_lifecycle*.json"):
        saved = ua._load_json(file)
        entries = {k: v for k, v in (saved.get("entries") or {}).items()
                   if ua._name_key(k.rpartition("#")[0].rpartition("|")[2]) in names}
        put(file.name, {**saved, "entries": entries} if entries else {}, 2)
    for name in ("account_landings.json", "account_domains.json"):
        put(name, {k: v for k, v in ua._load_json(base / name).items() if ua._name_key(k) in names})
    notes = ua._load_json(base / "account_notes.json").get("notes")
    notes = {k: v for k, v in notes.items() if ua._name_key(k) in names} if isinstance(notes, dict) else {}
    put("account_notes.json", {"notes": notes, "countries": {}} if notes else {}, 2)
    chosen = base / "selected_cm.txt"
    if chosen.is_file() and not (here / chosen.name).exists():
        _atomic_write(here / chosen.name, chosen.read_bytes())
    _copy_work(base, here, names, put)


def _copy_work(base: Path, here: Path, names: set, put) -> None:
    """Results and settings of the person's work: by account, and goals and rules by the "Logged as" name they used."""
    from config import paths
    from config.paths import _atomic_write
    from src.analysis_agent.rules import store as rules
    from src.web import builder_hidden, goals, limited_qa
    from src.web.buyer import get_selected_cm

    def lines(path: Path) -> list[str]:
        try:
            return path.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):
            return []

    def label(line: str) -> str:
        try:
            return ua._name_key(json.loads(line).get("account_label"))
        except (ValueError, AttributeError):
            return ""

    statuses = Path(paths.get_draft_status_path()).name
    put(statuses, {k: v for k, v in ua._load_json(base / statuses).items() if ua._name_key(k) in names})
    history = Path(paths.get_publish_history_path()).name
    mine = [x for x in lines(base / history) if label(x) in names]
    now = lines(here / history)
    if mine := [x for x in mine if x not in now]:
        _atomic_write(here / history, ("\n".join(mine + now) + "\n").encode("utf-8"))
    keys = {limited_qa.history_account_key(n) for n in names} - {""}
    old = ua._load_json(base / limited_qa._HISTORY_NAME)
    asked = [r for r in old.get("requests") or [] if isinstance(r, dict)
             and limited_qa.history_account_key(r.get("facebook_account")) in keys]
    put(limited_qa._HISTORY_NAME, {**old, "requests": asked} if asked else {}, 2)
    hidden = Path(paths.get_builder_hidden_path()).name
    old = ua._load_json(base / hidden)
    buyers = old.get("buyers") if isinstance(old.get("buyers"), dict) else {}
    accounts = {builder_hidden._account_key(n) for n in names}
    buyers = {b: kept for b, items in buyers.items() if isinstance(items, dict)
              and (kept := {k: v for k, v in items.items() if k.rpartition("|")[2] in accounts})}
    put(hidden, {**old, "buyers": buyers} if buyers else {}, 3)
    who = get_selected_cm().strip()
    own = ua._load_json(base / "goals.json").get(who) if who else None
    put(goals.goals_path().name, {who: own} if own is not None else {})
    old = ua._load_json(base / rules.RULES_FILE)
    kept = old.get("rules") if isinstance(old.get("rules"), dict) else {}
    # A permission to act without asking is never copied: the other person's rule may still have it.
    kept = {k: {**r, "grant": None, "mode": "suggest" if r.get("mode") == "automatic" else r.get("mode")}
            for k, r in kept.items() if isinstance(r, dict) and who and r.get("owner_cm") == who}
    put(rules.RULES_FILE, {**old, "rules": kept} if kept else {}, 2)
