"""ACL-3603: whose files this computer shows. As in Google Sheets, only the signed-in person decides.

The person is read from the Hub session (`user_session.json`), and only while it is bound to the current Google
grant: signed out, a failed sign-in or another grant is nobody. Each person has a separate cache of the Hub list on this
computer. The settings folder itself is the cache of the person whose list it already holds (`cache_people.json` says
which one, as a hash); everybody else has `people/<hash>/`. A Web workspace already belongs to one person and is
never split.
"""
from __future__ import annotations

import errno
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
#: A copy of the settings folder's work files made before this version changed anything (`before_update`).
BEFORE = "before"
_BEFORE = "*before"
#: What the one-time change reads: accounts, countries, settings and results. Never a credential.
WORK_FILES = ("account_links.csv", "hidden_accounts.json", "builder_hidden_accounts.json", "builder_drafts*.json",
              "builder_lifecycle*.json", "account_landings.json", "account_domains.json", "account_notes.json",
              "selected_cm.txt", "draft_status.json", "publish_history.jsonl", "limited_qa_requests_dev.json", "goals.json",
              "rules.json", "hub_pending_adds.json")

#: The person a request or a job belongs to; None - whoever is signed in now.
_SCOPE: ContextVar["str | None"] = ContextVar("acl_person", default=None)
_lock = threading.Lock()
_seen: tuple = ()
_known: tuple = ((), "")                          # ((stamp of the session, path of the token), email) of the last reading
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

    A file that is there and cannot be read for a moment (another process holds it) does not sign anybody out, as long as
    the session is the one that was read before: every sign-out and every sign-in rewrites it."""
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
    try:
        same = known[0] == (_stamp(session), str(token)) and _stamp(token)[1]
    except OSError:                              # not even its date is known: it may be on its way out
        same = False
    return known[1] if same else ""


def forget() -> None:
    """The session is about to change: what was read before says nothing any more."""
    global _seen, _known
    with _lock:
        _seen, _known = (), ((), "")


def _signed_in(session: Path, token: Path) -> str:
    global _seen, _known
    from config import token_vault

    stamp = (_stamp(session), _stamp(token))
    if not stamp[0][1] or not stamp[1][1]:
        forget()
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
        _seen, _known = (stamp, email), ((stamp[0], str(token)), email)
    return email


def must_sign_in() -> bool:
    """Nobody is signed in on Desktop, so there is no list to change. A computer that never had anybody signed in and has
    nothing to sign in with works without the Hub."""
    from config import paths

    if paths.is_web_child() or signed_in():
        return False
    return bool(label(paths.get_local_config_dir()).get("person")) or paths.is_valid_google_oauth_client(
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


def before_update():
    """The copy of the settings folder as this version found it. What one person's change does to the folder does not
    reach another person's change, so the order in which they sign in does not matter."""
    return person_scope(_BEFORE)


# -- whose cache the settings folder is -------------------------------------------

def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


#: `worker`: somebody worked here before this version, and it is not known who.
ANYBODY = "anybody"
#: `worker`: nobody has ever been signed in on this computer. The first person who signs in replaces it.
NOBODY = "nobody"


def label(base: "str | os.PathLike") -> dict:
    """{'person': hash, 'worker': hash | ANYBODY | NOBODY, 'checked': [hashes]}; empty until the computer was looked at.
    `person` - whose list the settings folder holds, empty while nobody has been signed in. `worker` - who was signed in
    when the computer got this version, or the first person ever (`first`); it never changes after that. `checked` - who
    has had the one-time change. `copied` - the work files of the version before are kept (`before_update`)."""
    data = _read(Path(base) / LABEL_FILE)
    checked = data.get("checked")
    return {"person": str(data["person"] or ""), "worker": str(data.get("worker") or ANYBODY),
            "checked": [str(x) for x in checked] if isinstance(checked, list) else [],
            "copied": data.get("copied") is True, "first": data.get("first") is True} if "person" in data else {}


def write_label(base: "str | os.PathLike", person: str, checked: "list[str]", worker: str = "",
                copied: bool = True, first: bool = False) -> None:
    from config.paths import _atomic_write

    _atomic_write(Path(base) / LABEL_FILE, json.dumps(
        {"person": person, "worker": worker or person, "checked": sorted(set(checked)), "copied": copied,
         "first": first}).encode("utf-8"))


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


def _readable(path: Path) -> "dict | None":
    """{} when there is no such file, None when it cannot be read."""
    return (_read(path) or None) if path.exists() else {}


def _somebody_was_here(base: Path, token: Path, google: str) -> bool:
    """Any trace of a person who was signed in before. Accounts queued without a sign-in name nobody: they are of whoever
    works on this computer."""
    if any((base / name).exists() for name in (KEY_FILE, FOLDER, "settings_sync.json", "account_snapshots_sent.json",
                                               "hub_pending_adds.bad")) \
            or token.with_name(token.stem + "_signed_out.flag").exists() or _older_cache_of(base):
        return True
    email = token.with_name(token.stem + "_email.json")      # saved with a grant: without that grant it is a trace
    if email.exists() and not (token.exists() and google
                               and str(_read(email).get("email") or "").strip().lower() == google.strip().lower()):
        return True
    synced, queue = _readable(base / "server_accounts.json"), _readable(base / "hub_pending_adds.json")
    if synced is None or queue is None or synced.get("etag"):
        return True
    if not queue:
        return False
    owners = {str(e) for part in ("by_email", "attention") if isinstance(queue.get(part), dict) for e in queue[part]}
    return owners != {""}                        # an empty queue was sent by somebody


def _worker_before(base: Path, google: str) -> str:
    """Who worked here before this version. `google` - whose Google grant this computer has, when that is known."""
    from config import paths

    if before := _session_before(base):
        return person_id(before)
    token = Path(paths.get_google_oauth_token_path())
    if _somebody_was_here(base, token, google) or (token.exists() and not google):
        return ANYBODY
    return NOBODY


class NotKept(OSError):
    """The copy of the older version's files could not be made. The text says why and what to do."""

    def __init__(self, name: str, exc: OSError):
        if isinstance(exc, PermissionError):
            why = f"{name} is open in another program or locked. Close that program."
        elif exc.errno == errno.ENOSPC:
            why = "the disk of this computer is full. Free some space."
        else:
            why = f"{name} could not be copied ({exc.strerror or type(exc).__name__}). Restart the computer."
        super().__init__(why)


def settle(base: "str | os.PathLike", email: str = "", *, google: str = "") -> None:
    """Look at the computer once, before the first change of the session record: who worked here, and a copy of the work
    files. The settings folder belongs to the person whose list it holds, else to the first person who signs in.
    `google` - whose Google grant is on the computer: where nobody was ever signed in, that is the first person, also
    when the Hub does not answer yet.

    Who worked here is saved first: the record is about to be replaced. A copy that fails is an error, and the next
    call makes it: no list is changed before."""
    base = Path(base)
    known = label(base)
    if not known:
        known = {"person": _older_cache_of(base) or "", "worker": _worker_before(base, google or email), "checked": [],
                 "copied": False, "first": False}
        write_label(base, **known)
    if known["worker"] == NOBODY and (google or email):
        known.update(worker=person_id(google or email), first=True)
        write_label(base, **known)
    if email and not known["person"]:
        known["person"] = person_id(email)
        write_label(base, **known)
    if not known["copied"]:
        _keep_copy(base)
        write_label(base, **{**known, "copied": True})


def _keep_copy(base: Path) -> None:
    from config import paths

    with settings_folder():
        accounts = Path(paths.get_ad_account_map_path())
    if not accounts.is_file():
        return
    copy = base / FOLDER / BEFORE
    for file, name in [(accounts, "ad_account_map.csv"),
                       *((f, f.name) for pattern in WORK_FILES for f in base.glob(pattern))]:
        try:
            paths._atomic_copy(file, copy / name)
        except OSError as exc:
            raise NotKept(file.name, exc) from exc


def _session_before(base: Path) -> str:
    """Email of the key in the session record of the version before, whether or not it still matches the Google grant.
    A record with an email is of this version: it does not say who worked here before."""
    from config import token_vault

    if not (base / KEY_FILE).is_file():
        return ""
    try:
        record = json.loads(token_vault.read_secret_text(base / KEY_FILE))
        return "" if "email" in record or "blocked" in record else email_of(record.get("key"))
    except (OSError, ValueError, AttributeError, TypeError, token_vault.VaultError):
        return ""                                # not known: nothing is assigned to anybody


def folder(base: "str | os.PathLike") -> Path:
    """The folder of the current person's files."""
    from config import paths

    base = Path(base)
    if paths.is_web_child():
        return base
    email = current()
    if email == _BASE:
        return base
    if email == _BEFORE:
        return base / FOLDER / BEFORE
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
