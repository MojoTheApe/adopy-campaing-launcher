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
import time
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
_known: tuple = ()                               # ((session, token), email) of the last successful reading
_unreadable_at = -60.0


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
    """(path, time, size); zeros when there is no such file. Another failure is raised: the file may be there."""
    try:
        st = os.stat(path)
        return str(path), st.st_mtime_ns, st.st_size
    except (FileNotFoundError, NotADirectoryError):
        return str(path), 0, 0


def current() -> str:
    """Email of the person whose files are used now; empty for nobody and in a Web workspace."""
    from config import paths

    if paths.is_web_child():
        return ""
    pinned = _SCOPE.get()
    return signed_in() if pinned is None else pinned


def signed_in() -> str:
    """Email of the signed-in person, whatever this request or job is pinned to.

    A file that is there and cannot be read for a moment (another process holds it) does not sign anybody out."""
    from config import paths, token_vault

    if paths.is_web_child():
        return ""
    session, token = Path(paths.get_local_config_dir()) / KEY_FILE, Path(paths.get_google_oauth_token_path())
    global _unreadable_at
    for attempt in range(3):
        try:
            return _signed_in(session, token)
        except (OSError, token_vault.VaultError):
            if attempt == 2 or time.monotonic() - _unreadable_at < 60:     # a lasting failure is not waited for each time
                break
            time.sleep(0.02)
    _unreadable_at = time.monotonic()
    known = _known
    return known[1] if known and known[0] == (session, token) else ""


def _signed_in(session: Path, token: Path) -> str:
    global _seen, _known
    from config import token_vault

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
    except FileNotFoundError:                    # removed since the look above
        return ""
    except (OSError, token_vault.VaultError):
        raise
    except Exception:  # noqa: BLE001 - a session or a token of an unknown shape names nobody
        return ""
    with _lock:
        _seen, _known = (stamp, email), ((session, token), email)
    return email


def must_sign_in() -> bool:
    """Nobody is signed in on Desktop, so there is no list to change. A computer that never had anybody signed in and has
    nothing to sign in with works without the Hub."""
    from config import paths

    if paths.is_web_child() or signed_in():
        return False
    return bool(label(paths.get_local_config_dir())) or paths.is_valid_google_oauth_client(
        paths.get_google_oauth_client_path())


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


#: `waiting`: nobody was signed in when the computer got this version, so the next person who signs in had the list.
ANYBODY = "anybody"


def label(base: "str | os.PathLike") -> dict:
    """{'person': hash, 'checked': [hashes], 'waiting': hash | ANYBODY | ''}; empty while nobody has been signed in on
    this computer. `waiting` - who worked with the list before this version and has not had the one-time change yet."""
    data = _read(Path(base) / LABEL_FILE)
    checked = data.get("checked")
    return {"person": str(data["person"]), "checked": [str(x) for x in checked] if isinstance(checked, list) else [],
            "waiting": str(data.get("waiting") or "")} if data.get("person") else {}


def write_label(base: "str | os.PathLike", person: str, checked: "list[str]", waiting: str = "") -> None:
    from config.paths import _atomic_write

    _atomic_write(Path(base) / LABEL_FILE, json.dumps(
        {"person": person, "checked": sorted(set(checked)), **({"waiting": waiting} if waiting else {})}).encode("utf-8"))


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
    """Label the settings folder once: the person whose list it holds, else the first person who signs in.

    This is also the only moment that still shows who worked here before this version: the session record of the
    older one. A sign-out or a new sign-in replaces the record, so the label keeps the answer until it is used."""
    base = Path(base)
    if not email or label(base):
        return
    owner, me = _older_cache_of(base), person_id(email)
    before = _session_before(base)
    waiting = person_id(before) if before else ANYBODY if owner else ""
    write_label(base, owner or me, [], waiting if waiting != (owner or me) else "")


def _session_before(base: Path) -> str:
    """Email of the key in the session record, whether or not it still matches the Google grant."""
    from config import token_vault

    if not (base / KEY_FILE).is_file():
        return ""
    try:
        return email_of(json.loads(token_vault.read_secret_text(base / KEY_FILE)).get("key"))
    except (ValueError, AttributeError):
        return ""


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
