"""Fresh named-user authorization for Web operational accounts and profiles.

The desktop contract is unchanged. The Hub decides scope and binding; a local
projection can only be used when its complete execution identity agrees.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from contextlib import contextmanager
from contextvars import ContextVar
import functools
import re
import hashlib
import json
from typing import Callable, Iterable
from uuid import UUID

from src.analysis_agent import account_names
from src.web import my_buyers, user_accounts, web_child


class Denied(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Grant:
    actor: str
    role: str
    account: str
    owner: str
    assignment: str
    canonical_id: str
    profile_id: str
    folder_id: str
    instance: str
    builder_only: bool = False
    #: The profile is linked, the ad account number is not known yet: open the profile and read the number, nothing else.
    prepare_only: bool = False
    #: ACL-3639: nothing says which slot the profile is in; `instance` is then A, as before.
    slot_missing: bool = field(default=False, compare=False)


_CURRENT: ContextVar[Grant | None] = ContextVar("web_operational_grant", default=None)


@contextmanager
def job_grant(grant: Grant | None):
    from src.web import profile_ownership

    token = _CURRENT.set(grant)
    try:
        with profile_ownership.operation():
            yield
    finally:
        _CURRENT.reset(token)


def revalidate_job(label: str) -> None:
    revalidate(_CURRENT.get(), label=label)


def current_grant() -> Grant | None:
    return _CURRENT.get()


def verify_entry(entry, label: str) -> None:
    """Validate the actual resolved immutable provider entry, never another map read."""
    if not web_child.is_web_child():
        return
    grant = _CURRENT.get()
    revalidate(grant, label=label, projection=False)
    assert grant is not None
    if entry is None or (_canonical(getattr(entry, "ad_account_id", None)),
                         _profile_id(getattr(entry, "profile_id", None)), _text(getattr(entry, "folder_id", None)),
                         _instance(getattr(entry, "multilogin_instance", None))) != (
                             grant.canonical_id, grant.profile_id, grant.folder_id, grant.instance):
        raise Denied(403, "The actual provider account binding differs from the authorized assignment.")
    from src.web.profile_ownership import authorize
    authorize(grant)


def verify_actual_profile(profile_id: str, folder_id: str, instance: str) -> None:
    """Check the immutable profile tuple at the provider's actual start boundary."""
    if not web_child.is_web_child():
        return
    grant = _CURRENT.get()
    revalidate(grant, projection=False)
    assert grant is not None
    if (_profile_id(profile_id), _text(folder_id), _instance(instance)) != (
            grant.profile_id, grant.folder_id, grant.instance):
        raise Denied(403, "The actual profile binding differs from the authorized assignment.")
    from src.web.profile_ownership import authorize
    authorize(grant)


def verify_profile_entry(entry, label: str) -> None:
    """A raw profile probe has no Meta account field; its full provider tuple still must match."""
    if not web_child.is_web_child():
        return
    if getattr(entry, "ad_account_id", None):
        verify_entry(entry, label)
    else:
        revalidate_profile_job(getattr(entry, "profile_id", ""), getattr(entry, "folder_id", ""),
                               getattr(entry, "multilogin_instance", ""))


def verify_draft(draft) -> None:
    if not web_child.is_web_child():
        return
    grant = _CURRENT.get()
    label = _text(getattr(draft, "account_label", None))
    revalidate(grant, label=label, projection=False)
    assert grant is not None
    if (not label or _canonical(getattr(draft, "ad_account_id", None)) != grant.canonical_id
            or _text(getattr(draft, "status", None)).upper() != "DRAFT"):
        raise Denied(403, "The actual campaign draft differs from the authorized assigned account.")


def verify_provider_account(expected_act: str) -> None:
    if not web_child.is_web_child():
        return
    grant = _CURRENT.get()
    revalidate(grant, projection=False)
    assert grant is not None
    # While a new account is prepared, the number Ads Manager opened is only used to list the profile's ad accounts.
    if _canonical(expected_act) != grant.canonical_id and not (grant.prepare_only and _canonical(expected_act)):
        raise Denied(403, "The actual provider account differs from the authorized assignment.")
    from src.web.profile_ownership import authorize, require_dispatch_lease
    require_dispatch_lease(grant.profile_id)
    authorize(grant)


def revalidate_profile_job(profile_id: str, folder_id: str, instance: str) -> None:
    if not web_child.is_web_child():
        return
    expected = _CURRENT.get()
    current = profile(profile_id, folder_id, instance, prefer=expected.assignment if expected else "")
    if expected is None or current != expected:
        raise Denied(403, "The profile assignment or your role changed before execution.")
    from src.web.profile_ownership import authorize
    authorize(current)


def _text(value) -> str:
    return str(value or "").strip()


def _canonical(value) -> str:
    raw = _text(value).lower().removeprefix("act_")
    if not re.fullmatch(r"[0-9]{1,30}", raw) or not int(raw):
        return ""
    return raw.lstrip("0")


def _instance(value) -> str:
    instance = _text(value).upper() or "A"
    return instance if instance in {"A", "B"} else ""


def _valid_binding(value) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", _text(value)))


def _profile_id(value) -> str:
    raw = _text(value).lower()
    if not re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", raw):
        return ""
    parsed = UUID(raw)
    return str(parsed) if parsed.int else ""


def account_key(name) -> str:
    """The key of one account name: the whole name, or the common key of two names an explicit rule makes equal."""
    return account_names.account_key(name) if account_names.rule_split(name) else " ".join(_text(name).split()).casefold()


def _number(name) -> str:
    """The name up to its account number: "Elf191 SA" -> "elf191", "KLD B90 CO" -> "kld b90", "KLD Media" -> ""."""
    words = account_key(name).split(" ")
    end = next((i for i, word in enumerate(words, 1) if any(ch.isdigit() for ch in word)), 0)
    return " ".join(words[:end])


def same_label(one, other) -> bool:
    """Two labels that may mean one account: the same name, or the same account number with another tail."""
    return account_key(one) == account_key(other) or bool(_number(one)) and _number(one) == _number(other)


def spelled(name) -> str:
    return " ".join(_text(name).split()).casefold()


def short_name_of(line, name) -> bool:
    """ACL-3635: `line` stops at its account number ("Elf191", "KLD B90") and `name` is that number with a tail, or the same
    account by an explicit rule. A line with a tail of its own ("Elf191 SA", "KLD Media") is never short for another name."""
    words = spelled(line).split(" ")
    if not any(ch.isdigit() for ch in words[-1]) or any(ch.isdigit() for word in words[:-1] for ch in word):
        return False
    return (spelled(name).startswith(spelled(line) + " ")
            or len(words) == 1 and account_names.account_key(line) == account_names.account_key(name))


def _binding(value) -> tuple[str, str]:
    while isinstance(value, (tuple, list)) and value:
        value = value[0]
    if isinstance(value, Grant):
        return _canonical(value.canonical_id), _profile_id(value.profile_id)
    return (_canonical(value.get("ad_account_id")), _profile_id(value.get("profile_id"))) if isinstance(value, dict) else ("", "")


class Names(dict):
    """Accounts by account_key. A report may call "Elf191" by "Elf191 CO": such a label finds the account only while
    everything ready under that number is one account. A name of the scope itself (`known`) never answers for another one."""

    def __init__(self, items=(), known=()):
        super().__init__(items)
        self.known = set(known)
        self._numbers: dict[str, str] = {}      # ACL-3514: номер ключа считается один раз, а не на каждый поиск

    def _number(self, key):
        if key not in self._numbers:
            self._numbers[key] = _number(key)
        return self._numbers[key]

    def _find(self, key):
        if dict.__contains__(self, key):
            return key
        number = self._number(key)
        if key in self.known or not number:
            return None
        found = [k for k in self if self._number(k) == number]
        bindings = {_binding(self[k]) for k in found}
        return found[0] if found and (len(found) == 1 or len(bindings) == 1 and all(next(iter(bindings)))) else None

    def __contains__(self, key):
        return self._find(key) is not None

    def __missing__(self, key):
        found = self._find(key)
        if found is None:
            raise KeyError(key)
        return dict.__getitem__(self, found)

    def get(self, key, default=None):
        found = self._find(key)
        return default if found is None else dict.__getitem__(self, found)


def identity(accounts: dict, label):
    """ACL-3514: чей это аккаунт — для сравнения имён из разных мест (Hub, связи Home, статистика) по правилам `Names`:
    его рекламный кабинет и профиль; имя вне `accounts` остаётся самим собой."""
    key = account_key(label)
    binding = _binding(accounts.get(key))
    return binding if all(binding) else key


class Identities(dict):
    """`identity` каждого имени, посчитанный один раз. Живёт одну отрисовку или одно действие, вместе со своим охватом."""

    def __init__(self, accounts: dict):
        super().__init__()
        self.accounts = accounts

    def __missing__(self, label):
        self[label] = found = identity(self.accounts, label)
        return found


def saved_binding(row: dict) -> str:
    """The fingerprint a saved campaign list keeps of this assignment's ad account and profile, or ""."""
    from src.analysis_agent.account_refresh_machine import binding_values
    act = _canonical(row.get("ad_account_id")) or _canonical(row.get("canonical_id"))
    try:
        return binding_values(f"act_{act}", _text(row.get("profile_id")))
    except (RuntimeError, ValueError):
        return ""


def note_identity(rows: Iterable[dict], owner: str, records: dict) -> Callable[[str], object]:
    """ACL-3634: whose note it is, one rule for the owner's page and for the team lead: the ad account and profile of the
    owner's assignment. ``rows`` are of a Hub scope, ``records`` are the owner's saved campaign lists.

    A label is an assignment only with proof: the Hub name, an explicit alias rule, or a list saved under the label from the
    same ad account and profile. One number with another tail ("Elf191 SA", "Elf191 PE") proves nothing. In doubt a label
    stays itself, because one note of two accounts would erase the other."""
    own: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        if isinstance(row, dict) and _text(row.get("user_email")).lower() == owner.strip().lower():
            own.setdefault(account_key(row.get("account_name")), []).append((spelled(row.get("account_name")), saved_binding(row)))
    bindings = {binding for named in own.values() for _name, binding in named if binding}
    saved: dict[str, set] = {}
    for label, rec in records.items():
        if isinstance(rec, dict) and rec.get("machine_binding"):
            saved.setdefault(spelled(label), set()).add(rec["machine_binding"])

    @functools.cache
    def key(label: str) -> object:
        name = spelled(label)
        named = own.get(account_key(label), [])
        exact = {binding for other, binding in named if other == name}
        proof = saved.get(name, set())
        found = exact or {binding for _other, binding in named}
        one_name = len({other for other, _binding in named}) == 1
        if len(found) == 1 and (exact or not proof or proof == found) and (one_name or exact or all(found)):
            return next(iter(found)) or ("name", account_key(label) if one_name else name)
        return next(iter(proof)) if not exact and len(proof) == 1 and proof <= bindings else ("name", name)
    return key


def _named(rows: list[dict], label: str) -> list[dict]:
    """Rows of the asked name; without them, those of the same account number (refused later if they are not one account)."""
    if not label:
        return []
    return ([row for row in rows if account_key(row.get("account_name")) == account_key(label)]
            or [row for row in rows if same_label(row.get("account_name"), label)])


def in_local_map(grant: Grant, local: dict) -> bool:
    """True if this workspace already has the account's own row; False if it may be added; a conflict is refused."""
    if any(account_key(name) == account_key(grant.account) for name in local):
        return True
    # Another name of this very account may hold the same profile and ad account; nothing else may.
    if any((_canonical(entry.ad_account_id) == grant.canonical_id or _profile_id(entry.profile_id) == grant.profile_id)
           and not (same_label(name, grant.account) and projection_matches(grant, entry)) for name, entry in local.items()):
        raise Denied(409, "An existing local account binding requires review.")
    return False


def _named_key() -> tuple[str, str]:
    email = web_child.web_user()
    key = user_accounts.load_key()
    if not email or not key or user_accounts._email_of(key) != email:
        raise Denied(403, "Sign in to your authorized Web workspace.")
    return email, key


def _settle_slots(data: dict) -> None:
    """ACL-3639: a row with a profile and a folder but no slot takes the slot from data already on this server: the
    profile's directory, the workspace directory holding its folder, another row with the same folder. No network.
    Sources that disagree leave it empty and marked; no source leaves the row as it is."""
    from src.web import mlx_slots

    rows = [row for row in data["accounts"] if isinstance(row, dict)]
    stated: dict[str, set[str]] = {}
    for row in rows:
        if (slot := _text(row.get("multilogin_instance")).upper()) in ("A", "B"):
            stated.setdefault(_text(row.get("folder_id")), set()).add(slot)
    blank = [(row, profile, folder) for row in rows
             if not _text(row.get("multilogin_instance")) and (folder := _text(row.get("folder_id")))
             and (profile := _profile_id(row.get("profile_id")))]
    if not blank:
        return
    local = mlx_slots.local_evidence()          # the profile tree is listed once for all rows
    settled: dict[str, str] = {}
    for row, profile, folder in blank:
        slots = local(profile, folder) | stated.get(folder, set())
        if len(slots) == 1:
            row["multilogin_instance"] = settled[profile] = slots.pop()
        elif slots:
            row["slot_conflict"] = True
    if settled:
        _project_slots(settled)


def _project_slots(settled: dict[str, str]) -> None:
    """Every operation opens the profile by the local map, where an empty slot reads as A: write the found one."""
    from pathlib import Path

    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map

    path = get_ad_account_map_path()
    if not Path(path).is_file():
        return
    with user_accounts._lock:
        changed = [{"account_name": name, "multilogin_instance": settled[profile]}
                   for name, entry in load_ad_account_map(path).items()
                   if (profile := _profile_id(entry.profile_id)) in settled
                   and entry.multilogin_instance != settled[profile]]
        if changed:
            user_accounts.merge_into_map(changed, [])


def scope() -> dict:
    email, key = _named_key()
    status, data = my_buyers._call(my_buyers._transport(), "GET", "/v1/operational-scope", key)
    if status in (401, 403):
        raise Denied(403, "Current Hub authorization refused this operation.")
    if status != 200 or not isinstance(data, dict):
        raise Denied(503, "Current Hub authorization is unavailable.")
    actor = data.get("actor")
    if (not isinstance(actor, dict) or actor.get("email") != email
            or actor.get("role") not in {"admin", "team_lead", "buyer"}
            or not isinstance(data.get("accounts"), list)):
        raise Denied(403, "Current Hub authorization is invalid.")
    _settle_slots(data)
    return data


def change_assignment(body: dict) -> tuple[int, dict]:
    actor, key = _named_key()
    if "idempotency_key" not in body:
        # Existing Web callers already carry the fresh assignment_ref. A retry of the same
        # internal operation gets the same receipt, even after the assignment has changed.
        identity = json.dumps([actor, body], sort_keys=True, separators=(",", ":"))
        body = {**body, "idempotency_key": hashlib.sha256(identity.encode()).hexdigest()}
    status, data = my_buyers._call(my_buyers._transport(), "POST", "/v1/operational-assignment", key, body)
    if status not in (200, 400, 403, 409) or not isinstance(data, dict):
        raise Denied(403 if status == 401 else 503, "Current Hub assignment operation was refused or unavailable.")
    return status, data


def project_account(assignment_ref: str) -> dict:
    """Stage one current scoped Hub binding into this workspace without overwriting conflicts."""
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map

    with user_accounts._lock:
        data = scope()
        candidates = [row for row in _all_rows(data) if row.get("assignment_ref") == assignment_ref]
        if len(candidates) != 1:
            raise Denied(403, "The account assignment is outside your current operational scope.")
        row = candidates[0]
        grant = _grant(data, row)
        local = load_ad_account_map(get_ad_account_map_path())
        if in_local_map(grant, local):
            _assert_projection(grant, grant.account)
            return {"ok": True, "changed": False}
        revalidate(grant, projection=False)
        result = user_accounts.merge_into_map([row], [])
        _assert_projection(grant, grant.account)
        return {"ok": True, "changed": bool(result.get("changed"))}


_BINDING_NAMES = {"ad_account_id": "ad account number", "profile_id": "Multilogin profile",
                  "folder_id": "Multilogin folder", "multilogin_instance": "Multilogin slot"}


def missing_fields(row: dict) -> list[str]:
    """ACL-3639: what of the connection is empty in the Hub row. An empty slot beside a profile and a folder, with
    nothing that contradicts slot A, is not a reason to refuse: such accounts work today."""
    missing = [name for name in _BINDING_NAMES if not _text(row.get(name))]
    if "multilogin_instance" in missing and not {"profile_id", "folder_id"} & set(missing) and not row.get("slot_conflict"):
        missing.remove("multilogin_instance")
    return missing


def missing_message(missing: list[str]) -> str:
    """What is missing and what to do, in the person's words."""
    steps = []
    if {"profile_id", "folder_id", "multilogin_instance"} & set(missing):
        steps.append("find this account's Multilogin profile by name in Accounts and connect it again")
    if "ad_account_id" in missing:
        steps.append("add the ad account number in Accounts")
    todo = "; ".join(steps)
    return (f"Missing: {', '.join(_BINDING_NAMES[f] for f in missing)}. "
            f"{todo[:1].upper()}{todo[1:]}.")


def _refuse_missing(row: dict, *, allow: tuple[str, ...] = ()) -> None:
    missing = [name for name in missing_fields(row) if name not in allow]
    if missing:
        raise Denied(403, "This account is not ready. " + missing_message(missing))


def _grant(data: dict, row: dict) -> Grant:
    _refuse_missing(row)
    if (row.get("ready") is not True or not _canonical(row.get("canonical_id"))
            or _canonical(row.get("ad_account_id")) != row.get("canonical_id")
            or not _profile_id(row.get("profile_id")) or not _valid_binding(row.get("folder_id"))
            or not _instance(row.get("multilogin_instance")) or not _text(row.get("user_email"))
            or not re.fullmatch(r"[0-9a-f]{64}", _text(row.get("assignment_ref")))):
        raise Denied(403, "The Hub account assignment needs review before operation.")
    actor = data["actor"]
    return Grant(actor["email"], actor["role"], _text(row.get("account_name")), row["user_email"],
                 row["assignment_ref"], row["canonical_id"], _profile_id(row["profile_id"]),
                 _text(row.get("folder_id")), _instance(row.get("multilogin_instance")),
                 slot_missing=not _text(row.get("multilogin_instance")))


def _profile_grant(data: dict, row: dict) -> Grant:
    """A ready account, or one whose linked profile may be opened only to read its ad account number."""
    if row.get("ready") is True or row.get("preparable") is not True:
        return _grant(data, row)
    _refuse_missing(row, allow=("ad_account_id",))
    if (_text(row.get("ad_account_id")) or not _profile_id(row.get("profile_id"))
            or not _valid_binding(row.get("folder_id")) or not _instance(row.get("multilogin_instance"))
            or not _text(row.get("user_email")) or not re.fullmatch(r"[0-9a-f]{64}", _text(row.get("assignment_ref")))):
        raise Denied(403, "The Hub account assignment needs review before operation.")
    actor = data["actor"]
    return Grant(actor["email"], actor["role"], _text(row.get("account_name")), row["user_email"],
                 row["assignment_ref"], "", _profile_id(row["profile_id"]), _text(row.get("folder_id")),
                 _instance(row.get("multilogin_instance")), prepare_only=True,
                 slot_missing=not _text(row.get("multilogin_instance")))


def _all_rows(data: dict) -> list[dict]:
    """Every assignment in the scope: a shared account has one row for each of its people."""
    return [row for row in data["accounts"] if isinstance(row, dict)]


def _pick(data: dict, rows: list[dict], prefer: str = "", name: str = "") -> list[dict]:
    """Rows of one account at several people are one account: the row of the running work, else a ready one, else the
    person's own; of two own names of one account, the one that was asked for. Rows that contradict each other stay as they are, and the caller refuses them."""
    if len(rows) < 2:
        return rows
    for value, field in ((_profile_id, "profile_id"), (_canonical, "ad_account_id")):
        if len({value(row.get(field)) for row in rows} - {""}) > 1:
            return rows
    actor = data["actor"]["email"]
    return [min(rows, key=lambda row: (not prefer or row.get("assignment_ref") != prefer, row.get("ready") is not True,
                                       row.get("user_email") != actor, _text(row.get("account_name")).lower() != name.lower(),
                                       _text(row.get("user_email"))))]


def _rows(data: dict) -> list[dict]:
    """One row for each account the person sees."""
    groups: dict[str, list[dict]] = {}
    for row in _all_rows(data):
        groups.setdefault(account_key(row.get("account_name")), []).append(row)
    return [row for rows in groups.values() for row in _pick(data, rows)]


def _assert_projection(grant: Grant, account: str) -> None:
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map, resolve_account_entry

    local = load_ad_account_map(get_ad_account_map_path())
    if projection_matches(grant, resolve_account_entry(local, account)):
        return
    # ACL-3635: a member's account is not in the lead's map and is not added to it: `team_entry` gives its profile.
    if is_team(grant) and not in_local_map(grant, local):
        return
    raise Denied(409, "The account binding is not current in this workspace. Synchronize accounts first.")


def is_team(grant: Grant | None) -> bool:
    """A complete account of a member, taken by the lead of the member's team."""
    return (grant is not None and grant.role == "team_lead" and grant.owner != grant.actor
            and not grant.builder_only and not grant.prepare_only)


def team_entry(label: str):
    """ACL-3635: the account of the running team work as a map entry, from its Hub assignment; else None.

    Nothing is written to the map."""
    grant = _CURRENT.get()
    if not web_child.is_web_child() or not is_team(grant) or account_key(label) != account_key(grant.account):
        return None
    from src.meta_campaign_agent.ad_account_map import AccountMapEntry

    return AccountMapEntry(ad_account_id=f"act_{grant.canonical_id}", profile_id=grant.profile_id,
                           folder_id=grant.folder_id, multilogin_instance=grant.instance)


def entry_for(label: str, mapped):
    """`mapped`, what the local map gives for `label`; for running team work the assignment itself, unless `mapped` is that account.

    The map also answers by the first word or a part of a name: "Elf191 PE" may find the lead's own "Elf191"."""
    team = team_entry(label)
    return mapped if team is None or projection_matches(_CURRENT.get(), mapped) else team


def account(account: str, *, projection: bool = True, data: dict | None = None, prefer: str = "") -> Grant | None:
    if not web_child.is_web_child():
        return None
    data = scope() if data is None else data
    label = _text(account)
    matches = _pick(data, _named(_all_rows(data), label), prefer, label)
    if len(matches) != 1:
        raise Denied(403, "This account is outside your current operational scope.")
    grant = _grant(data, matches[0])
    if projection:
        _assert_projection(grant, label)
    return grant


def _profile_rows(data: dict, profile_id: str, prefer: str = "") -> list[dict]:
    wanted = _profile_id(profile_id)
    return _pick(data, [row for row in _all_rows(data) if wanted and _profile_id(row.get("profile_id")) == wanted], prefer)


def profile(profile_id: str, folder_id: str, instance: str, *, prefer: str = "") -> Grant | None:
    if not web_child.is_web_child():
        return None
    data = scope()
    matches = _profile_rows(data, profile_id, prefer)
    if len(matches) != 1:
        raise Denied(403, "This profile is outside your current operational scope.")
    grant = _profile_grant(data, matches[0])
    if (grant.folder_id, grant.instance) != (_text(folder_id), _instance(instance)):
        raise Denied(403, "The profile binding differs from the Hub assignment.")
    return grant


def profile_view(profile_id: str) -> Grant | None:
    if not web_child.is_web_child():
        return None
    data = scope()
    matches = _profile_rows(data, profile_id)
    if len(matches) != 1:
        raise Denied(403, "This profile is outside your current operational scope.")
    return _profile_grant(data, matches[0])


def check_read(label: str) -> None:
    from fastapi import HTTPException

    try:
        account(label, projection=False)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def _keys(rows: list[dict]) -> set[str]:
    return {account_key(row.get("account_name")) for row in rows}


def allowed_labels() -> Names | None:
    from fastapi import HTTPException

    if not web_child.is_web_child():
        return None
    try:
        rows = _rows(scope())
        return Names({account_key(row.get("account_name")): row for row in rows if row.get("ready") is True}, _keys(rows))
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def picker_grants() -> dict[str, Grant] | None:
    """Current permitted operational picker. On Hub failure, expose no operational metadata."""
    if not web_child.is_web_child():
        return None
    try:
        data = scope()
    except Denied:
        return {}
    rows = _rows(data)
    result = Names(known=_keys(rows))
    for row in rows:
        try:
            grant = _grant(data, row)
        except Denied:
            continue
        result[account_key(grant.account)] = grant
    return result


def visible_grants() -> dict[str, Grant] | None:
    """Every account the person sees in lists, also one that is not ready to work yet. Never authority for an operation."""
    if not web_child.is_web_child():
        return None
    try:
        data = scope()
    except Denied:
        return {}
    actor = data["actor"]
    grants = Names({account_key(row.get("account_name")): Grant(
        actor["email"], actor["role"], _text(row.get("account_name")), _text(row.get("user_email")),
        _text(row.get("assignment_ref")), _canonical(row.get("ad_account_id")), _profile_id(row.get("profile_id")),
        _text(row.get("folder_id")), _instance(row.get("multilogin_instance")), prepare_only=row.get("ready") is not True,
        slot_missing=not _text(row.get("multilogin_instance")))
        for row in _rows(data) if account_key(row.get("account_name"))})
    # ACL-3592: the accounts assigned to the person, also when a colleague's row of a shared account was picked above.
    grants.own_rows = [row for row in _all_rows(data) if row.get("user_email") == actor["email"]]
    grants.own = _keys(grants.own_rows)
    grants.missing = {account_key(row.get("account_name")): missing_fields(row) for row in _rows(data)}
    return grants


def unavailable(grants) -> bool:
    """True when the Hub did not answer: `{}` from picker_grants / visible_grants, unlike an empty `Names` (no accounts)."""
    return grants is not None and not grants and not isinstance(grants, Names)


def projection_matches(grant: Grant, entry) -> bool:
    return bool(entry is not None and (_canonical(getattr(entry, "ad_account_id", None)),
                         _profile_id(getattr(entry, "profile_id", None)), _text(getattr(entry, "folder_id", None)),
                         _instance(getattr(entry, "multilogin_instance", None))) == (
                             grant.canonical_id, grant.profile_id, grant.folder_id, grant.instance))


def scoped_projection(entries: dict, allowed: dict[str, Grant] | None) -> dict:
    if allowed is None:
        return entries
    return {name: entry for name, entry in entries.items()
            if account_key(name) in allowed and projection_matches(allowed[account_key(name)], entry)}


def builder_key_account(key: str) -> str:
    if not isinstance(key, str) or "|" not in key:
        return ""
    form_key = key.rsplit("#", 1)[0]
    return form_key.rsplit("|", 1)[-1].strip()


def scoped_builder_document(name: str, document: dict, allowed: dict[str, Grant]) -> dict:
    if not isinstance(document, dict) or not isinstance(document.get("data"), dict):
        return {}
    data = document["data"]
    if name == "ui":
        visible = {key: value for key, value in data.items() if key in {"open", "expanded"} and isinstance(value, bool)}
    elif name == "keep":
        visible = {"v": data["v"]} if isinstance(data.get("v"), (int, str)) else {}
        for name in ("forms", "removed", "lifecycle"):
            rows = data.get(name)
            if isinstance(rows, dict):
                visible[name] = {key: value for key, value in rows.items()
                                 if account_key(builder_key_account(key)) in allowed}
    else:
        # Old job snapshots are not originating typed grants. Keep files, but never return them in Web mode.
        return {}
    return {"saved_at": document.get("saved_at"), "data": visible}


def revalidate(grant: Grant | None, *, label: str | None = None, projection: bool = True) -> None:
    if not web_child.is_web_child():
        return
    if grant is None:
        raise Denied(403, "This delayed Web operation has no current assignment grant.")
    if grant.builder_only:
        from src.web import builder_access
        current = builder_access.account(label or grant.account, projection=projection)
    elif grant.prepare_only:
        if label is not None and not same_label(label, grant.account):
            raise Denied(403, "The account differs from the profile being prepared.")
        current = profile(grant.profile_id, grant.folder_id, grant.instance, prefer=grant.assignment)
    else:
        current = account(label or grant.account, projection=projection, prefer=grant.assignment)
    if current != grant:
        raise Denied(403, "The account assignment or your role changed before execution.")


def run(grant: Grant | None, operation, *args, label: str | None = None, projection: bool = True, **kwargs):
    """Check immediately in the execution thread before the external operation."""
    with job_grant(grant):
        revalidate(grant, label=label, projection=projection)
        return operation(*args, **kwargs)


def run_current(label: str, operation, *args, **kwargs):
    """Queued work: take the person's authority at the moment of execution, not at the moment of the click."""
    return run(account(label), operation, *args, label=label, **kwargs)


def run_profile(profile_id: str, folder_id: str, instance: str, operation, *args, **kwargs):
    """The same for work on a profile that may not have an ad account number yet."""
    return run(profile(profile_id, folder_id, instance), operation, *args, projection=False, **kwargs)


async def require_account(label: str, *, projection: bool = True) -> Grant | None:
    if not web_child.is_web_child():
        return None
    import asyncio
    from fastapi import HTTPException

    try:
        return await asyncio.to_thread(account, label, projection=projection)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


async def require_accounts(labels: list[str]) -> None:
    """Several accounts with one Hub read: all of them are in the scope, or nothing starts."""
    if not web_child.is_web_child() or not labels:
        return
    import asyncio
    from fastapi import HTTPException

    def check() -> None:
        data = scope()
        for label in labels:
            account(label, data=data)
    try:
        await asyncio.to_thread(check)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


async def require_visible(*labels: str) -> dict | None:
    """For list settings of this workspace only (country, note, hide, remove): the account may still be unfinished.
    Returns the scope that was checked (Web)."""
    if not web_child.is_web_child():
        return None
    import asyncio
    from fastapi import HTTPException

    try:
        data = await asyncio.to_thread(scope)
        rows = _rows(data)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    known = Names({account_key(row.get("account_name")): row for row in rows})
    if any(not _text(label) or account_key(label) not in known for label in labels):
        raise HTTPException(403, "This account is outside your current operational scope.")
    return data


async def require_removable(*labels: str) -> set[str]:
    """ACL-3592: removal from the person's own countries and list only. Returns the labels outside the current scope.

    Such a label must stand in the person's own placements; it gives no access to the account, so the caller
    changes nothing but the placements and the hidden mark."""
    if not web_child.is_web_child():
        return set()
    import asyncio
    from fastapi import HTTPException
    from src.web import account_links

    try:
        rows = _rows(await asyncio.to_thread(scope))
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    known = Names({account_key(row.get("account_name")): row for row in rows})
    outside = {label for label in labels if account_key(label) not in known}
    placed = {name.casefold() for kind in account_links.KINDS for name, _ in account_links.all_pairs(kind)}
    if any(not _text(label) or (label in outside and _text(label).casefold() not in placed) for label in labels):
        raise HTTPException(403, "This account is outside your current operational scope.")
    return outside


async def require_profile(profile_id: str, folder_id: str, instance: str) -> Grant | None:
    if not web_child.is_web_child():
        return None
    import asyncio
    from fastapi import HTTPException

    try:
        return await asyncio.to_thread(profile, profile_id, folder_id, instance)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


async def execute(grant: Grant | None, operation, *args, label: str | None = None, projection: bool = True, **kwargs):
    import asyncio
    from fastapi import HTTPException

    try:
        return await asyncio.to_thread(run, grant, operation, *args, label=label, projection=projection, **kwargs)
    except Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc
