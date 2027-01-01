"""Which Multilogin workspace each ACL slot is really connected to.

The two slots ("Inhouse" = A, "KLD" = B) differ only by the token saved under
`MULTILOGIN_AUTOMATION_TOKEN_A` / `_B`. Nothing used to check *whose* token it
was: a buyer who typed the KLD login while the Inhouse slot was selected ended
up with both slots pointing at KLD, and the page kept saying "Connected
(Inhouse)" because it only knew the slot's name.

The truth is in the token itself: an automation token is a JWT that carries the
workspace id it was issued for. This module reads it offline (no network, the
token never leaves the machine) and answers three questions:

* what workspace is this slot connected to;
* do the two slots point at the same one (a state that can only be a mistake);
* how to disconnect a slot cleanly.
"""
from __future__ import annotations

import functools
import os
import re
import time
from pathlib import Path
from typing import Callable, Mapping

SLOTS = ("A", "B")


def _key(kind: str, slot: str) -> str:
    return {
        "token": f"MULTILOGIN_AUTOMATION_TOKEN_{slot}",
        "name": f"MULTILOGIN_WORKSPACE_{slot}",
        "id": f"MULTILOGIN_WORKSPACE_ID_{slot}",
    }[kind]


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def token_workspace(token: str) -> str:
    """Workspace id carried by a token (JWT `workspaceID`), lowercased; "" if none.

    The one place that parses the claim. Malformed tokens give "" and never raise.
    """
    from src.fb_api import mlx_session

    try:
        claims = mlx_session._claims((token or "").strip()) or {}
        return str(claims.get("workspaceID") or claims.get("workspace_id") or "").strip().lower()
    except Exception:
        return ""


def claim_workspace(slot: str, env: Mapping[str, str] | None = None) -> str:
    """Workspace id from the slot's token only; "" when the token has none."""
    return token_workspace(_env(env).get(_key("token", slot)) or "")


def workspace_id(slot: str, env: Mapping[str, str] | None = None) -> str:
    """Workspace id of the slot's token, falling back to the remembered id.

    Fine for the save/sign-in guard. Never use it for a destructive decision:
    the remembered id is only what the last sign-in wrote down.
    """
    env = _env(env)
    return claim_workspace(slot, env) or (env.get(_key("id", slot)) or "").strip().lower()


def trusted_name(slot: str, env: Mapping[str, str] | None = None) -> str:
    """The slot's workspace name, only when it provably belongs to its token.

    save-token used to write only the token, leaving an older name behind. The
    name is trusted when the remembered id equals the token's claim.
    """
    env = _env(env)
    claim = claim_workspace(slot, env)
    if claim and (env.get(_key("id", slot)) or "").strip().lower() == claim:
        return workspace_name(slot, env)
    return ""


def workspace_name(slot: str, env: Mapping[str, str] | None = None) -> str:
    return (_env(env).get(_key("name", slot)) or "").strip()


def has_token(slot: str, env: Mapping[str, str] | None = None) -> bool:
    return bool((_env(env).get(_key("token", slot)) or "").strip())


def duplicate(env: Mapping[str, str] | None = None, *, claims_only: bool = False) -> dict | None:
    """Both slots hold a token for the same workspace — always a mistake.

    `{workspace_id, name}` or None. Slots whose workspace cannot be read are
    never reported: a false alarm here would disconnect a healthy account.
    `claims_only` ignores the remembered id (used by the destructive repair).
    """
    env = _env(env)
    if not all(has_token(s, env) for s in SLOTS):
        return None
    read = claim_workspace if claims_only else workspace_id
    a, b = read("A", env), read("B", env)
    if not a or a != b:
        return None
    return {"workspace_id": a, "name": workspace_name("A", env) or workspace_name("B", env)}


def other_slot_with(workspace: str, slot: str, env: Mapping[str, str] | None = None) -> str:
    """The *other* slot already connected to `workspace`, or ""."""
    env = _env(env)
    other = "B" if slot == "A" else "A"
    want = (workspace or "").strip().lower()
    if want and has_token(other, env) and workspace_id(other, env) == want:
        return other
    return ""


#: ACL-3639: папка из данных профиля считается актуальной, если профиль открывали здесь не раньше этого.
CURRENT_DATA_S = 30 * 86400


def _slot_of(workspace: str) -> str:
    """The one slot whose token was issued for this workspace, or ""."""
    from config import paths

    paths.refresh_shared_multilogin()
    slots = [s for s in SLOTS if claim_workspace(s) == workspace.lower()]
    return slots[0] if len(slots) == 1 else ""


def _used_lately(profile_dir: Path) -> bool:
    """The browser rewrites these files in every session: old data may name a folder the profile has left."""
    oldest = time.time() - CURRENT_DATA_S
    try:
        return any(f.is_file() and f.stat().st_mtime >= oldest for f in
                   (profile_dir / "Local State", profile_dir / "Last Version", profile_dir / "Default" / "Preferences"))
    except OSError:
        return False


def local_evidence() -> Callable[[str, str], set[str]]:
    """Slots the profile data on this computer gives for a (profile, folder): the profile's own directory and the
    workspace directories that hold the folder. The tree is listed here once; the lookups that follow read no disk."""
    from src.fb_ads_rpa import mlx_profiles

    profiles: dict[str, set[str]] = {}
    folders: dict[str, set[str]] = {}
    try:
        root = mlx_profiles._profiles_root()
        for p in root.glob("*/*"):
            if p.is_dir():
                folders.setdefault(p.name.lower(), set()).add(p.parent.name)
        for p in root.glob("*/*/*"):
            if p.is_dir():
                profiles.setdefault(p.name.lower(), set()).add(p.parent.parent.name)
    except OSError:
        pass
    slot_of = functools.cache(_slot_of)

    def slots(profile_id: str, folder_id: str) -> set[str]:
        own = profiles.get(profile_id.lower(), set())
        found = {slot_of(w) for w in folders.get(folder_id.lower(), ())}
        if len(own) == 1:
            found.add(slot_of(next(iter(own))))
        return found - {""}
    return slots


def profile_binding(profile_id: str, *, current: bool = False) -> tuple[str, str]:
    """(folder, slot) of a profile, read from its data on this computer: profiles/<workspace>/<folder>/<profile>.

    No network. The slot is the one whose token was issued for that workspace; anything unclear (no data, several
    places, no such token, both slots in one workspace) gives "" - it is never guessed (ACL-3639). With `current`
    the folder is given only from data used lately: it is about to be written for other people too.
    """
    from src.fb_ads_rpa import mlx_profiles

    pid = (profile_id or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F-]{32,36}", pid):
        return "", ""
    try:
        found = [p for p in mlx_profiles._profiles_root().glob(f"*/*/{pid}") if p.is_dir()]
    except OSError:
        return "", ""
    folders = {p.parent.name for p in found}
    workspaces = {p.parent.parent.name.lower() for p in found}
    folder = folders.pop() if len(folders) == 1 else ""
    if len(folder) != 36 or folder.count("-") != 4 or current and not any(map(_used_lately, found)):
        folder = ""
    return folder, _slot_of(workspaces.pop()) if len(workspaces) == 1 else ""


def disconnect(slot: str) -> None:
    """Forget the slot's token and workspace on this machine.

    An empty value instead of a deleted line: `update_machine_env` rewrites the
    machine `.env` atomically under its lock and drops duplicate lines for the
    key, and an empty token reads as "not connected" everywhere. Profile links
    in the account map are left alone — they belong to the workspace, and the
    next sign-in to the right one makes them valid again.
    """
    slot = slot.strip().upper()
    if slot not in SLOTS:
        raise ValueError(f"unknown slot: {slot!r}")
    _forget([slot])


def _forget(slots: list[str]) -> None:
    """One write for all of `slots`: a failure leaves every one of them as it was (ACL-3591)."""
    from config import paths

    keys = [_key(kind, slot) for slot in slots for kind in ("token", "name", "id")]
    paths.update_machine_env({k: "" for k in keys})
    for k in keys:
        os.environ.pop(k, None)


def repair_plan(labels: Mapping[str, str], env: Mapping[str, str] | None = None) -> list[str]:
    """Slots `repair` would disconnect (nothing is changed); [] when there is no conflict.

    The slot whose trusted workspace name matches its own label is kept; when that
    does not settle exactly one slot, both are cleared.
    """
    env = _env(env)
    if not duplicate(env, claims_only=True):
        return []
    named = []
    for s in SLOTS:
        label = (labels.get(s) or "").strip().lower()
        name = trusted_name(s, env).lower()
        if label and name and label in name:
            named.append(s)
    if len(named) == 1:
        return [s for s in SLOTS if s != named[0]]
    return list(SLOTS)


def repair(labels: Mapping[str, str], env: Mapping[str, str] | None = None) -> dict:
    """Undo "both slots are the same workspace", once, without asking.

    Destructive, so it trusts only the token claims. The slot to keep is the one
    whose *trusted* workspace name matches its own label ("KLD" belongs to the
    KLD slot). When that settles exactly one slot, the other is disconnected;
    otherwise both are: signing in again is a minute, while keeping the wrong
    one silently publishes to the wrong account.

    Returns `{repaired, cleared, kept, message}`; `repaired` is False and
    nothing is touched when there is no conflict.
    """
    env = _env(env)
    dup = duplicate(env, claims_only=True)
    if not dup:
        return {"repaired": False, "cleared": [], "kept": "", "message": ""}

    cleared = repair_plan(labels, env)
    kept = next((s for s in SLOTS if s not in cleared), "")
    shown_name = next((trusted_name(s, env) for s in SLOTS if trusted_name(s, env)), "")

    _forget(cleared)

    shown = ", ".join(labels.get(s) or s for s in cleared)
    ws = f" ({shown_name})" if shown_name else ""
    if kept:
        message = (f"{labels.get(cleared[0]) or cleared[0]} and {labels.get(kept) or kept} were both connected to the "
                   f"same Multilogin workspace{ws}. {shown} was disconnected — sign in to it with its own account.")
    else:
        message = (f"Both Multilogin slots were connected to the same workspace{ws}, so it is unclear which one is "
                   f"right. {shown} were disconnected — sign in to each with its own account.")
    return {"repaired": True, "cleared": cleared, "kept": kept, "message": message}


def deferred_message() -> str:
    return "Both Multilogin slots use the same workspace; this will be fixed when the running jobs finish."
