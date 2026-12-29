"""ACL-3603: whose files this computer shows. As in Google Sheets, only the signed-in person decides.

The person is read from the Hub session (`user_session.json`), and only while it is bound to the current Google
grant: signed out, a failed sign-in or another grant is nobody. Each person has a separate cache of the Hub list on this
computer. The settings folder itself is the cache of the person whose list it already holds (`cache_people.json` says
which one, as a hash); everybody else has `people/<hash>/`. A Web workspace already belongs to one person and is
never split.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

KEY_FILE = "user_session.json"
LABEL_FILE = "cache_people.json"
FOLDER = "people"
SIGNED_OUT = "signed-out"
_BASE = "*"

#: The person a request or a job belongs to; None - whoever is signed in now.
_SCOPE: ContextVar["str | None"] = ContextVar("acl_person", default=None)
_lock = threading.Lock()
_seen: tuple = ()


def person_id(email: str) -> str:
    """The folder name of a person, the same way the Web gateway names it: no email in paths."""
    return hashlib.sha256(str(email or "").strip().lower().encode("utf-8")).hexdigest()[:16]


def email_of(key: str) -> str:
    """Email of a user key <email>.<exp>.<hmac>; empty when it is not one."""
    parts = str(key or "").rsplit(".", 2)
    return parts[0].lower() if len(parts) == 3 and "@" in parts[0] else ""


def grant_id(refresh_token: object) -> str:
    """The refresh grant survives access-token renewal; only its fingerprint is stored."""
    return hashlib.sha256(refresh_token.encode("utf-8")).hexdigest() \
        if isinstance(refresh_token, str) and refresh_token else ""


def _stamp(path: Path) -> tuple:
    try:
        st = os.stat(path)
        return str(path), st.st_mtime_ns, st.st_size
    except OSError:
        return str(path), 0, 0


def current() -> str:
    """Email of the person whose files are used now; empty for nobody and in a Web workspace."""
    from config import paths

    if paths.is_web_child():
        return ""
    pinned = _SCOPE.get()
    return signed_in() if pinned is None else pinned


def signed_in() -> str:
    """Email of the signed-in person, whatever this request or job is pinned to."""
    global _seen
    from config import paths, token_vault

    if paths.is_web_child():
        return ""
    session, token = Path(paths.get_local_config_dir()) / KEY_FILE, Path(paths.get_google_oauth_token_path())
    stamp = (_stamp(session), _stamp(token))
    if not stamp[0][1] or not stamp[1][1]:
        return ""
    with _lock:
        if _seen and _seen[0] == stamp:
            return _seen[1]
    try:
        record = json.loads(token_vault.read_secret_text(session))
        grant = grant_id(json.loads(token_vault.read_secret_text(token)).get("refresh_token"))
        email = str(record.get("email") or email_of(record.get("key"))).lower()
        if not grant or record.get("google_binding") != grant or record.get("blocked"):
            email = ""
    except Exception:  # noqa: BLE001 - an unreadable session names nobody
        return ""
    with _lock:
        _seen = (stamp, email)
    return email


@contextmanager
def person_scope(email: "str | None"):
    """Everything inside uses this person's files and key ("" - nobody), even after another sign-in."""
    token = _SCOPE.set(email)
    try:
        yield
    finally:
        _SCOPE.reset(token)


def settings_folder():
    """The settings folder itself, whoever is signed in: only for the one-time change."""
    return person_scope(_BASE)


# -- whose cache the settings folder is -------------------------------------------

def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def label(base: "str | os.PathLike") -> dict:
    """{'person': hash, 'checked': [hashes]}; empty while nobody has been signed in on this computer."""
    data = _read(Path(base) / LABEL_FILE)
    checked = data.get("checked")
    return {"person": str(data["person"]), "checked": [str(x) for x in checked] if isinstance(checked, list) else []} \
        if data.get("person") else {}


def write_label(base: "str | os.PathLike", person: str, checked: "list[str]") -> None:
    from config.paths import _atomic_write

    _atomic_write(Path(base) / LABEL_FILE, json.dumps({"person": person, "checked": sorted(set(checked))}).encode("utf-8"))


def _older_cache_of(base: Path) -> "str | None":
    """Whose list an older version left in the settings folder: hash, "unknown", or None when nothing was synced."""
    for name in ("settings_sync.json", "account_snapshots_sent.json"):
        email = _read(base / name).get("email")
        if isinstance(email, str) and "@" in email:
            return person_id(email)
    state = _read(base / "server_accounts.json")
    seeded = [e for e in state.get("seeded_for") or [] if isinstance(e, str)]
    if len(seeded) == 1:
        return person_id(seeded[0])
    return "unknown" if state.get("names") or seeded else None


def settle(base: "str | os.PathLike", email: str) -> None:
    """Label the settings folder once: the person whose list it holds, else the first person who signs in."""
    if email and not label(base):
        write_label(base, _older_cache_of(Path(base)) or person_id(email), [])


def folder(base: "str | os.PathLike") -> Path:
    """The folder of the current person's files."""
    from config import paths

    base = Path(base)
    if paths.is_web_child():
        return base
    email = current()
    if email == _BASE:
        return base
    owner = label(base).get("person")
    if not email:
        name = SIGNED_OUT if owner else ""
    else:
        me = person_id(email)
        name = "" if (owner or _older_cache_of(base) or me) == me else me
    if not name:
        return base
    path = base / FOLDER / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def tag(base: "str | os.PathLike | None" = None) -> str:
    """What a page is stamped with: empty for the settings folder, otherwise the folder it was built from."""
    from config import paths

    base = Path(base or paths.get_local_config_dir())
    path = folder(base)
    return "" if path == base else path.name
