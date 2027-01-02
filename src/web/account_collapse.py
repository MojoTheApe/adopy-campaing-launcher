"""ACL-3062: one account, one map row — collapse map rows equal by an explicit name rule.

A bulk add or a hub sync could leave one Facebook account in the machine map twice: under
its workbook name (`FacebookMKTOBFM901`) and its Multilogin name (`KLD_BFM_901`), equal by
config/account_name_rules.json. This module joins such a pair once, at dashboard start:

- ``plan(rows)`` (pure) finds the pairs that are safe to join and the ones that are not;
- ``merge(keep, drop)`` (pure) is the joined row;
- ``run_once()`` applies the pending pairs to the machine files through a journal, so a crash
  at any point is finished by the next start and a repeat run changes nothing.

Nothing here opens Multilogin, reads Meta or calls the hub.
"""
from __future__ import annotations

import csv
import json
from contextlib import ExitStack, nullcontext
import logging
import re
import time
from pathlib import Path

from src.analysis_agent import account_names

NAME_COLUMNS = ("account_name", "account")
#: Cells taken from the row with the Multilogin profile only (they describe that profile).
PROFILE_CELLS = ("folder_id", "multilogin_folder_id", "multilogin_instance", "ml_instance")
_ACT_COLUMNS = ("ad_account_id", "act_id")
_PROFILE_COLUMNS = ("profile_id", "multilogin_profile_id")
_LINK_COLUMNS = ("tracking_link", "tracking_link_set")
_TRUE = {"1", "true"}


def row_name(row: dict) -> str:
    for col in NAME_COLUMNS:
        value = (row.get(col) or "").strip()
        if value:
            return value
    return ""


def _cell(row: dict, col: str) -> str:
    return str(row.get(col) or "").strip()


def _first(row: dict, cols) -> str:
    return next((v for v in (_cell(row, c) for c in cols) if v), "")


def _act(value: str) -> str:
    digits = re.sub(r"^act_", "", value.strip(), flags=re.IGNORECASE)
    return digits.strip()


def _link_pair(row: dict) -> tuple[str, bool]:
    return _cell(row, "tracking_link"), _cell(row, "tracking_link_set").lower() in _TRUE


def _link_empty(row: dict) -> bool:
    link, is_set = _link_pair(row)
    return not link and not is_set


def _same(col: str, a: str, b: str) -> bool:
    if col == "buyer":
        return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()
    if col == "country":
        from src.web.account_links import _same_country

        return _same_country(a, b)
    return a == b


def conflicts(a: dict, b: dict) -> list[str]:
    """Columns that stop two rows of one account from being joined ([] — safe)."""
    out: list[str] = []
    act_a, act_b = _act(_first(a, _ACT_COLUMNS)), _act(_first(b, _ACT_COLUMNS))
    if act_a and act_b and act_a != act_b:
        out.append("ad_account_id")
    prof_a, prof_b = _first(a, _PROFILE_COLUMNS), _first(b, _PROFILE_COLUMNS)
    if prof_a and prof_b and prof_a != prof_b:
        out.append("profile_id")
    if not _link_empty(a) and not _link_empty(b) and _link_pair(a) != _link_pair(b):
        out.append("tracking_link")
    one_profile = bool(prof_a) != bool(prof_b)
    skip = set(NAME_COLUMNS) | set(_ACT_COLUMNS) | set(_PROFILE_COLUMNS) | set(_LINK_COLUMNS)
    if one_profile:
        skip |= set(PROFILE_CELLS)
    for col in sorted((set(a) | set(b)) - skip, key=str):
        va, vb = _cell(a, col), _cell(b, col)
        if col == "buyer":  # ACL-3582: a blank tag is the default buyer, not an empty cell to fill
            from src.web.buyer import default_cm

            va, vb = va or default_cm(), vb or default_cm()
            differ = not _same(col, va, vb)
        else:
            differ = bool(va and vb) and not _same(col, va, vb)
        if differ:
            out.append(str(col))
    return out


def _keep_first(a: dict, b: dict) -> bool:
    """True when ``a`` is the row to keep (owner default Q1)."""
    pa, pb = bool(_first(a, _PROFILE_COLUMNS)), bool(_first(b, _PROFILE_COLUMNS))
    if pa != pb:
        return pa
    prefixes = account_names.rule_prefixes(row_name(a))
    lead = prefixes[0].casefold() if prefixes else ""
    return row_name(a).casefold().startswith(lead) if lead else True


def plan(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Pairs to join ``[{"keep", "drop"}]`` (in map order) and groups left alone ``[{"names", "reason"}]``."""
    groups: dict[tuple, list[int]] = {}
    for i, r in enumerate(rows):
        name = row_name(r)
        hit = account_names.rule_split(name)
        if hit:
            groups.setdefault(hit, []).append(i)
    pairs: list[dict] = []
    skipped: list[dict] = []
    for idxs in sorted(groups.values()):
        if len(idxs) < 2:
            continue
        group = [rows[i] for i in idxs]
        listed = sorted(row_name(r) for r in group)
        if len(idxs) > 2:
            skipped.append({"names": listed, "reason": f"{len(idxs)} map rows of one account; join them by hand"})
            continue
        a, b = group
        if any(len(row_name(r).split()) > 1 for r in group):
            skipped.append({"names": listed, "reason": "a row name has a country/asset tail; left as it is"})
            continue
        if row_name(a).casefold() == row_name(b).casefold():
            skipped.append({"names": listed, "reason": "the same name twice; left as it is"})
            continue
        bad = conflicts(a, b)
        if bad:
            skipped.append({"names": listed, "reason": "different " + ", ".join(bad)})
            continue
        keep, drop = (a, b) if _keep_first(a, b) else (b, a)
        pairs.append({"keep": row_name(keep), "drop": row_name(drop)})
    return pairs, skipped


def merge(keep: dict, drop: dict) -> dict:
    """The kept row with every empty cell filled from the dropped one."""
    out = dict(keep)
    only_keep_profile = bool(_first(keep, _PROFILE_COLUMNS)) and not _first(drop, _PROFILE_COLUMNS)
    for col, value in drop.items():
        if col in NAME_COLUMNS or col in _LINK_COLUMNS:
            continue
        if only_keep_profile and col in PROFILE_CELLS:
            continue
        if not _cell(out, col) and str(value or "").strip():
            out[col] = value
    if _link_empty(keep) and not _link_empty(drop):
        for col in _LINK_COLUMNS:
            if col in drop:
                out[col] = drop[col]
    return out


# ─────────────────────────── executor ───────────────────────────

log = logging.getLogger(__name__)
JOURNAL_VERSION = 1


class MapUnreadable(Exception):
    """The map cannot be read safely: nothing is written."""


class StoreBusy(Exception):
    """A side store cannot be read right now; the pair is finished on the next start."""


def _fold(value) -> str:
    return " ".join(str(value or "").split()).casefold()


def _same_label(a, b) -> bool:
    return bool(_fold(a)) and _fold(a) == _fold(b)


def _config_dir() -> Path:
    from config.paths import get_local_config_dir, person_dir

    return Path(person_dir(get_local_config_dir()))


def read_map(path: Path) -> tuple[list[str], list[dict]] | None:
    """(columns, rows) of the map; None — no map. MapUnreadable — do not touch anything."""
    if not path.is_file():
        return None
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            rows = list(reader)
            columns = list(reader.fieldnames or [])
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise MapUnreadable(f"{type(exc).__name__}: {exc}") from exc
    if not any(c in columns for c in NAME_COLUMNS):
        raise MapUnreadable("no account_name column")
    if any(None in r for r in rows):
        raise MapUnreadable("a row has more cells than the header")
    return columns, rows


def _read_json(path: Path, *, corrupt_ok: bool = True):
    """Parsed JSON, None when missing. A file that is not JSON: None with a warning (``corrupt_ok``) or
    StoreBusy. A file that cannot be opened (locked) is StoreBusy: never write over what was not read."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StoreBusy(f"{path.name}: {type(exc).__name__}") from exc
    try:
        return json.loads(raw)
    except ValueError as exc:
        if corrupt_ok:
            log.warning("ACL-3062: %s is not valid JSON; its entries are not moved", path.name)
            return None
        raise StoreBusy(f"{path.name}: not valid JSON") from exc


def _write_json(path: Path, data, **dump) -> None:
    from config.paths import _atomic_write

    _atomic_write(path, json.dumps(data, ensure_ascii=False, **dump).encode("utf-8"))


def _rekey_dict(data: dict, keep: str, drop: str, split) -> bool:
    """Move every key whose label is ``drop`` to the same key with ``keep``; when the kept key is
    already there, the dropped one is removed. ``split(key)`` → (label, rebuild) or None."""
    changed = False
    for key in list(data):
        parts = split(key)
        if not parts or not _same_label(parts[0], drop):
            continue
        new = parts[1](keep)
        value = data.pop(key)
        changed = True
        if new in data:
            log.info("ACL-3062: %s already has %s; the copy under %s was dropped", keep, new, drop)
        else:
            if isinstance(value, dict) and _same_label(value.get("account"), drop):
                value = {**value, "account": keep}
            data[new] = value
    return changed


def _split_period(key: str):
    if key.startswith("status|"):
        return key[len("status|"):], lambda name: "status|" + name
    label, sep, rest = key.partition("|")
    return (label, lambda name: f"{name}{sep}{rest}") if label else None


def _split_plain(key: str):
    return key, lambda name: name


# -- per-store conflict checks (a conflict leaves the pair and every store as they are) --

def _notes_conflict(keep: str, drop: str) -> str:
    from config.paths import get_account_notes_path

    data = _read_json(Path(get_account_notes_path())) or {}
    notes = data.get("notes") if isinstance(data, dict) else None
    if not isinstance(notes, dict):
        return ""
    a = [v for k, v in notes.items() if _same_label(k, keep) and str(v or "").strip()]
    b = [v for k, v in notes.items() if _same_label(k, drop) and str(v or "").strip()]
    return "different notes" if a and b and set(a) != set(b) else ""


def _draft_files() -> list[Path]:
    return sorted(p for p in _config_dir().glob("builder_drafts*.json")
                  if ".older." not in p.name and ".corrupt-" not in p.name)


def _older_files(main: Path) -> list[Path]:
    """The older copies kept next to one buyer's drafts file (`<stem>.<doc>.older.json`)."""
    return sorted(main.with_name(f"{main.stem}.{n}.older.json") for n in ("keep", "jobs", "ui")
                  if main.with_name(f"{main.stem}.{n}.older.json").is_file())


def _form_split(key: str):
    country, sep, label = key.partition("|")
    return (label, lambda name: f"{country}|{name}") if sep else None


def _keep_forms(doc_file) -> dict | None:
    docs = doc_file.get("docs") if isinstance(doc_file, dict) else None
    keep = docs.get("keep") if isinstance(docs, dict) else None
    data = keep.get("data") if isinstance(keep, dict) else None
    forms = data.get("forms") if isinstance(data, dict) else None
    return forms if isinstance(forms, dict) else None


def _drafts_conflict(keep: str, drop: str) -> str:
    for path in _draft_files():
        forms = _keep_forms(_read_json(path)) or {}
        for key in forms:
            parts = _form_split(key)
            if parts and _same_label(parts[0], drop) and parts[1](keep) in forms:
                return f"builder drafts for {key.split('|')[0]} under both names"
    return ""


def _draft_status_conflict(keep: str, drop: str) -> str:
    from config.paths import get_draft_status_path

    data = _read_json(Path(get_draft_status_path()), corrupt_ok=False) or {}
    if not isinstance(data, dict):
        return "draft_status.json is not readable"
    a = [v for k, v in data.items() if _same_label(k, keep)]
    b = [v for k, v in data.items() if _same_label(k, drop)]
    return "different build status" if a and b and a[0] != b[0] else ""


def _rules_conflict(keep: str, drop: str) -> str:
    from src.analysis_agent.rules.store import RULES_FILE, RulesStore

    data = _read_json(RulesStore().directory / RULES_FILE, corrupt_ok=False)
    rules = data.get("rules") if isinstance(data, dict) else None
    if isinstance(rules, list):
        items = rules
    elif isinstance(rules, dict):
        items = list(rules.values())
    else:
        return ""
    for rule in items:
        for version in (rule.get("versions") or []) if isinstance(rule, dict) else []:
            scope = version.get("scope") if isinstance(version, dict) else None
            if not isinstance(scope, dict):
                continue
            named = [a for a in scope.get("accounts") or [] if isinstance(a, str)]
            named += [o.get("account") for o in scope.get("objects") or [] if isinstance(o, dict)]
            if any(_same_label(n, drop) for n in named):
                return f"a rule names {drop}; edit the rule, then restart"
    return ""


def _domains_conflict(keep: str, drop: str) -> str:
    data = _read_json(_config_dir() / "account_domains.json") or {}
    if not isinstance(data, dict):
        return ""
    a = {str(v).strip() for k, v in data.items() if _same_label(k, keep) and str(v or "").strip()}
    b = {str(v).strip() for k, v in data.items() if _same_label(k, drop) and str(v or "").strip()}
    return "different landing domains" if a and b and a != b else ""


def _landings_conflict(keep: str, drop: str) -> str:
    """Both names with their own landings: the traffic split is the user's, ACL does not merge it."""
    data = _read_json(_config_dir() / "account_landings.json") or {}
    if not isinstance(data, dict):
        return ""

    def urls(label):
        return {_fold(r.get("url")) or f"#{r.get('id')}" for k, v in data.items() if _same_label(k, label)
                for r in (v if isinstance(v, list) else []) if isinstance(r, dict)}

    a, b = urls(keep), urls(drop)
    return "different landings under both names" if a and b and not b <= a else ""


def _hidden_readable(keep: str, drop: str) -> str:
    _hidden_keys()
    return ""


def _refresh_readable(keep: str, drop: str) -> str:
    from src.analysis_agent.account_refresh_state import RefreshStore

    store = RefreshStore()
    if store.path.is_file():
        try:
            store.read()
        except RuntimeError as exc:
            return f"account refresh state is not readable ({exc})"
    return ""


_CONFLICT_CHECKS = (_notes_conflict, _drafts_conflict, _draft_status_conflict, _rules_conflict, _domains_conflict,
                    _landings_conflict, _hidden_readable, _refresh_readable)


def store_conflicts(keep: str, drop: str) -> list[str]:
    """Reasons a pair cannot be joined because of the data stored under both names. A store that cannot be read
    now is a reason too: nothing moves until every store a move writes can be read (no half-moved pair)."""
    out = []
    for check in _CONFLICT_CHECKS:
        try:
            why = check(keep, drop)
        except StoreBusy as exc:
            why = f"cannot read {exc}"
        if why:
            out.append(why)
    return out


# -- per-store moves: each is idempotent (a second call changes nothing) --

def _move_links(pair: dict) -> None:
    from src.web import account_links as links

    keep, drop = pair["keep"], pair["drop"]
    with links._links_lock:  # noqa: SLF001 - the store's own queue
        rows = links.load()
        if not any(_same_label(r["account_name"], drop) for r in rows):
            return
        out: list[dict] = []
        for r in rows:
            r = {**r, "account_name": keep} if _same_label(r["account_name"], drop) else r
            dup = any(_same_label(o["account_name"], r["account_name"]) and o["kind"] == r["kind"]
                      and (links._same_country(o["value"], r["value"]) if r["kind"] == "country"  # noqa: SLF001
                           else _fold(o["value"]) == _fold(r["value"]))
                      for o in out if r["account_name"])
            if not dup:
                out.append(r)
        links._write(out)  # noqa: SLF001


def _move_available_hidden(pair: dict) -> None:
    from src.web import account_links as links

    keep, drop = pair["keep"], pair["drop"]
    with links._hidden_lock:  # noqa: SLF001
        rows = links._load_hidden_rows()  # noqa: SLF001
        if not any(_same_label(r["account_name"], drop) for r in rows):
            return
        have_keep = any(_same_label(r["account_name"], keep) for r in rows)
        out = []
        for r in rows:
            if _same_label(r["account_name"], drop):
                if have_keep:
                    continue
                r, have_keep = {**r, "account_name": keep}, True
            out.append(r)
        links._write_csv(links.hidden_path(), links.HIDDEN_FIELDNAMES, out)  # noqa: SLF001


def _hidden_keys() -> set[str]:
    from config.paths import get_hidden_accounts_path

    data = _read_json(Path(get_hidden_accounts_path()), corrupt_ok=False)
    items = data.get("hidden") if isinstance(data, dict) else data
    return {_fold(x) for x in items if isinstance(x, str) and x.strip()} if isinstance(items, list) else set()


def hidden_after(keep: str, drop: str) -> bool:
    """Owner rule: the joined account is hidden only when both names were hidden."""
    keys = _hidden_keys()
    return _fold(keep) in keys and _fold(drop) in keys


def _move_hidden(pair: dict) -> None:
    from src.web import hidden_accounts

    keep, drop = _fold(pair["keep"]), _fold(pair["drop"])
    with hidden_accounts._transaction():  # noqa: SLF001
        keys = _hidden_keys()
        want = set(keys) - {drop}
        if pair.get("hidden"):
            want.add(keep)
        else:
            want.discard(keep)
        if want != keys:
            hidden_accounts._save(want)  # noqa: SLF001


def _move_notes(pair: dict) -> None:
    from src.web import account_notes

    keep, drop = pair["keep"], pair["drop"]
    with account_notes._transaction():  # noqa: SLF001
        notes, countries = account_notes._load_strict()  # noqa: SLF001
        dropped = [k for k in notes if _same_label(k, drop)]
        if not dropped:
            return
        has_keep = any(_same_label(k, keep) and notes[k].strip() for k in notes)
        for k in dropped:
            text = notes.pop(k)
            if not has_keep and text.strip():
                notes[keep], has_keep = text, True
        account_notes._save(notes, countries)  # noqa: SLF001


def _drafts_lock(path: Path):
    from config.paths import machine_file_lock
    from src.web import builder_drafts

    stack = ExitStack()
    stack.enter_context(builder_drafts._lock)  # noqa: SLF001
    stack.enter_context(machine_file_lock(path.with_suffix(".lock")))
    return stack


def _move_drafts(pair: dict) -> None:
    keep, drop = pair["keep"], pair["drop"]
    for path in _draft_files():
        with _drafts_lock(path):
            _move_drafts_file(path, keep, drop)
        for older in _older_files(path):
            with _drafts_lock(path):  # the store writes older copies under its main file's lock
                doc = _read_json(older)
                data = doc.get("data") if isinstance(doc, dict) else None
                forms = data.get("forms") if isinstance(data, dict) else None
                if isinstance(forms, dict) and _rekey_dict(forms, keep, drop, _form_split):
                    _write_json(older, doc, indent=1, sort_keys=True)


def _move_drafts_file(path: Path, keep: str, drop: str) -> None:
    whole = _read_json(path)
    forms = _keep_forms(whole)
    if not forms:
        return
    moved = [k for k in forms if (_form_split(k) or ("",))[0] and _same_label(_form_split(k)[0], drop)]
    if not moved:
        return
    doc = whole["docs"]["keep"]
    data = doc["data"]
    removed = data.get("removed") if isinstance(data.get("removed"), dict) else {}
    now = int(time.time() * 1000)
    for key in moved:
        new = _form_split(key)[1](keep)
        entry = forms.pop(key)
        if new not in forms:
            forms[new] = entry
        # B1: the browser copy still holds the old key; a tombstone stops the next save restoring it.
        removed[key] = max(now, removed.get(key, 0) if isinstance(removed.get(key), (int, float)) else 0)
        for c in (entry.get("campaigns") or []) if isinstance(entry, dict) else []:
            cid = str(c.get("id") or "") if isinstance(c, dict) else ""
            if cid:
                removed[f"{key}#{cid}"] = now
    data["removed"] = removed
    doc["saved_at"] = max(now, doc.get("saved_at") or 0)
    _write_json(path, whole, indent=1, sort_keys=True)


def _move_draft_status(pair: dict) -> None:
    from config.paths import get_draft_status_path, machine_file_lock
    from src.web import draft_status

    path = Path(get_draft_status_path())
    with draft_status._lock, machine_file_lock(path.with_suffix(".lock"), timeout=10):  # noqa: SLF001
        data = _read_json(path, corrupt_ok=False)
        if isinstance(data, dict) and _rekey_dict(data, pair["keep"], pair["drop"], _split_plain):
            _write_json(path, data, indent=2)


def _move_cache(path: Path, lock, pair: dict, split, **dump) -> None:
    with lock:
        data = _read_json(path)
        if isinstance(data, dict) and _rekey_dict(data, pair["keep"], pair["drop"], split):
            _write_json(path, data, **dump)


def _move_spend(pair: dict) -> None:
    from src.analysis_agent import account_spend

    _move_cache(account_spend._store_path(), account_spend._STORE_LOCK, pair, _split_period, indent=2)  # noqa: SLF001


def _move_inventory(pair: dict) -> None:
    from src.analysis_agent import campaign_inventory

    from config.paths import machine_file_lock

    path = campaign_inventory._store_path()  # noqa: SLF001
    with ExitStack() as both:
        both.enter_context(campaign_inventory._LOCK)  # noqa: SLF001
        both.enter_context(machine_file_lock(path.with_suffix(".lock"), timeout=10))
        _move_cache(path, nullcontext(), pair, _split_plain)


def _move_splits(pair: dict) -> None:
    from src.analysis_agent import country_split

    _move_cache(country_split._store_path(), country_split._LOCK, pair, _split_period, indent=1)  # noqa: SLF001


def _move_refresh(pair: dict) -> None:
    """S4: re-key the label entries; never ``forget_accounts`` (it drops stops the kept account shares)."""
    from src.analysis_agent.account_refresh_state import RefreshStore

    store = RefreshStore()
    if not store.path.is_file():
        return
    try:
        with store.transaction() as state:
            for part in ("entries", "rows"):
                if isinstance(state.get(part), dict):
                    _rekey_dict(state[part], pair["keep"], pair["drop"], _split_plain)
            entries = state.get("entries")
            for key, value in (entries.items() if isinstance(entries, dict) else ()):
                if isinstance(value, list) and len(value) > 2 and _same_label(value[2], pair["drop"]):
                    value[2] = pair["keep"]
    except RuntimeError as exc:  # checked readable before the move: a failure now is retried next start
        raise StoreBusy(f"account_refresh.json: {exc}") from exc


def _move_landings(pair: dict) -> None:
    from src.web import account_landings

    keep, drop = pair["keep"], pair["drop"]
    with account_landings._LOCK:  # noqa: SLF001
        path = account_landings._path()  # noqa: SLF001
        data = _read_json(path)
        if isinstance(data, dict) and _rekey_dict(data, keep, drop, _split_plain):
            _write_json(path, data, indent=1)
        dpath = account_landings._domain_path()  # noqa: SLF001
        domains = _read_json(dpath)
        if isinstance(domains, dict) and _rekey_dict(domains, keep, drop, _split_plain):
            _write_json(dpath, domains, indent=1)


def _move_server_state(pair: dict) -> None:
    from src.web import user_accounts

    path = _config_dir() / user_accounts._STATE_FILE  # noqa: SLF001
    with user_accounts._lock, user_accounts._state_lock:  # noqa: SLF001
        state = _read_json(path)
        if not isinstance(state, dict):
            return
        changed = False
        for field, value in (("names", pair["keep"]), ("removed", pair["keep"]), ("sync_hidden", pair["keep"]),
                             ("placed", user_accounts._name_key(pair["keep"]))):  # noqa: SLF001
            items = state.get(field)
            if not isinstance(items, list) or not any(_same_label(i, pair["drop"]) for i in items):
                continue
            out: list = []
            for item in items:
                item = value if _same_label(item, pair["drop"]) else item
                if not any(_same_label(item, o) for o in out):
                    out.append(item)
            state[field], changed = out, True
        if changed:
            user_accounts._write_json(path, state)  # noqa: SLF001


STORE_MOVES = (_move_links, _move_available_hidden, _move_hidden, _move_notes, _move_drafts, _move_draft_status,
               _move_spend, _move_inventory, _move_splits, _move_refresh, _move_landings, _move_server_state)


# -- journal --

def _journal_path() -> Path:
    from config.paths import get_account_collapse_journal_path

    return Path(get_account_collapse_journal_path())


def _load_journal() -> dict:
    path = _journal_path()
    empty = {"version": JOURNAL_VERSION, "pairs": [], "skipped": []}
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty
    try:
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("version") != JOURNAL_VERSION
                or not isinstance(data.get("pairs"), list)
                or not all(isinstance(p, dict) and isinstance(p.get("keep"), str) and isinstance(p.get("drop"), str)
                           and p.get("state") in ("pending", "moving", "done", "skipped") for p in data["pairs"])):
            raise ValueError("bad shape")
    except ValueError:
        aside = path.with_name(f"{path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
        path.replace(aside)
        log.warning("ACL-3062: account collapse journal was damaged; kept at %s and planned again", aside.name)
        return empty
    data.setdefault("skipped", [])
    return data


def _save_journal(journal: dict) -> None:
    _write_json(_journal_path(), journal, indent=2)


def _backup_map(path: Path) -> None:
    from config.paths import get_account_map_backup_path

    from config.paths import _atomic_write

    backup = Path(get_account_map_backup_path())
    if not backup.exists():  # written whole or not at all: a crash never leaves a half copy that blocks the next
        _atomic_write(backup, path.read_bytes())


def _rewrite_map(path: Path, moving: list[dict]) -> list[dict]:
    """Join the moving pairs in the map, written once. Returns the pairs left as two rows because the rows
    disagree now (changed by hand or by the hub after an interrupted start): their data already follows the kept
    name, the rows stay for the user."""
    from config.paths import write_csv_atomic

    got = read_map(path)
    if got is None:
        return []
    columns, rows = got
    by_fold: dict[str, int] = {}
    for i, r in enumerate(rows):
        by_fold.setdefault(_fold(row_name(r)), i)
    drop_idx: set[int] = set()
    joined: set[str] = set()
    renamed = False
    refused: list[dict] = []
    for pair in moving:
        ki, di = by_fold.get(_fold(pair["keep"])), by_fold.get(_fold(pair["drop"]))
        if di is None:
            continue
        if ki is None:  # the kept row is gone: the dropped row takes the kept name
            col = next(c for c in NAME_COLUMNS if c in columns)
            rows[di] = {**rows[di], col: pair["keep"]}
            renamed = True
            continue
        bad = conflicts(rows[ki], rows[di])
        if bad:
            log.warning("ACL-3062: map rows %s and %s now have different %s; left as two rows",
                        pair["keep"], pair["drop"], ", ".join(bad))
            refused.append({**pair, "reason": "different " + ", ".join(bad)})
            continue
        rows[ki] = merge(rows[ki], rows[di])
        drop_idx.add(di)
        joined.add(_fold(pair["drop"]))
    if not drop_idx and not renamed:
        return refused
    new_rows = [r for i, r in enumerate(rows) if i not in drop_idx]
    # Counted from the names, not from the indexes removed: a dropped name listed twice stops the write.
    _check_count(len(rows), sum(1 for r in rows if _fold(row_name(r)) in joined), new_rows)
    write_csv_atomic(path, columns, new_rows)
    return refused


def _check_count(before: int, collapsed: int, new_rows: list) -> None:
    """Review focus: never write a map that lost more than the joined rows."""
    if len(new_rows) != before - collapsed:
        raise MapUnreadable(f"row count check failed: {before} - {collapsed} != {len(new_rows)}")


def _skip_entry(names: list[str], reason: str) -> dict:
    return {"names": sorted(names), "reason": reason}


def _pair_problem(pair: dict, by_fold: dict) -> str:
    """Why a planned pair can no longer be joined ("" — it still can)."""
    k, d = by_fold.get(_fold(pair["keep"])), by_fold.get(_fold(pair["drop"]))
    if k is None or d is None:
        return "a row is gone"
    bad = conflicts(k, d)
    if bad:
        return "different " + ", ".join(bad)
    return ", ".join(store_conflicts(pair["keep"], pair["drop"]))


def run_once(map_path: Path | None = None) -> dict:
    """Join the safe pairs of the machine map. Returns {"done": [...], "skipped": [...]}. Never opens
    Multilogin, Meta or the hub. A map that cannot be read changes nothing."""
    from config.paths import get_ad_account_map_path

    path = Path(map_path or get_ad_account_map_path())
    try:
        got = read_map(path)
    except MapUnreadable as exc:
        log.warning("ACL-3062: account map not read (%s); duplicate rows are not joined this start", exc)
        return {"done": [], "skipped": []}
    if got is None:
        return {"done": [], "skipped": []}
    _columns, rows = got
    journal = _load_journal()
    by_fold = {_fold(row_name(r)): r for r in rows}
    old_skipped = {(tuple(s.get("names") or []), s.get("reason")) for s in journal.get("skipped") or []
                   if isinstance(s, dict)}
    skipped: list[dict] = []

    # S3: pending pairs are checked again before anything moves; moving pairs are always finished.
    for pair in journal["pairs"]:
        if pair["state"] != "pending":
            continue
        why = _pair_problem(pair, by_fold)
        if why:
            pair["state"] = "skipped"
            skipped.append(_skip_entry([pair["keep"], pair["drop"]], why))
    journal["pairs"] = [p for p in journal["pairs"] if p["state"] != "skipped"]

    busy = {_fold(n) for p in journal["pairs"] if p["state"] != "done" for n in (p["keep"], p["drop"])}
    planned, plan_skipped = plan(rows)
    skipped += plan_skipped
    for pair in planned:
        if _fold(pair["keep"]) in busy or _fold(pair["drop"]) in busy:
            continue
        why = store_conflicts(pair["keep"], pair["drop"])
        if why:
            skipped.append(_skip_entry([pair["keep"], pair["drop"]], ", ".join(why)))
            continue
        journal["pairs"].append({**pair, "state": "pending"})
    for s in skipped:
        if (tuple(s["names"]), s["reason"]) not in old_skipped:
            log.warning("ACL-3062: map rows %s left as they are: %s", " + ".join(s["names"]), s["reason"])
    journal["skipped"] = skipped
    todo = [p for p in journal["pairs"] if p["state"] in ("pending", "moving")]
    for pair in todo:
        if pair["state"] == "pending":
            pair["hidden"] = hidden_after(pair["keep"], pair["drop"])
            pair["state"] = "moving"
    _save_journal(journal)
    if not todo:
        return {"done": [], "skipped": skipped}

    _backup_map(path)
    for pair in todo:
        for move in STORE_MOVES:
            move(pair)
    refused = {(r["keep"], r["drop"]): r["reason"] for r in _rewrite_map(path, todo)}
    for pair in todo:
        why = refused.get((pair["keep"], pair["drop"]))
        if why:
            pair["state"] = "skipped"
            skipped.append(_skip_entry([pair["keep"], pair["drop"]], why))
        else:
            pair["state"] = "done"
            log.info("ACL-3062: %s joined into %s", pair["drop"], pair["keep"])
    journal["pairs"] = [p for p in journal["pairs"] if p["state"] != "skipped"]
    _save_journal(journal)
    return {"done": [{"keep": p["keep"], "drop": p["drop"]} for p in todo if p["state"] == "done"],
            "skipped": skipped}
