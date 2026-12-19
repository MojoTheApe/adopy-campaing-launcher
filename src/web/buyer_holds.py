"""ACL-3173: buyer holds ("with the buyer on their own PC").

A buyer takes an account's Multilogin profile to their own PC. The server stops the profile and writes a
hold here; until confirmed return, no server operation may open that profile.

The store sits next to the profile leases (`profile_lease._lease_root() / "holds"`), with the same
contract: same OS user, same machine. One file per profile, `<sha256(profile key)>.json`, plus
`audit.jsonl`.

Rules:
- Hold writes and deletions share the profile lease file. Damaged-record recovery locks it by filename.
  A refused server operation ("skip") only appends to the audit (ACL-3173 B1).
- Expiry is an attention deadline, never proof the local profile closed. The sweeper records
  `expire` and preserves the blocking record for reconciliation.
- Fail closed: a hold file that exists but cannot be read, parsed or understood counts as held,
  for that profile only. Only a missing file means "not held".
- Not the same thing as ACL-2091 account-block holds (`src/fb_api/account_blocks.py`), which are
  about Meta. Both refuse server work independently.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, Iterator
from uuid import uuid4

from src.fb_ads_rpa import profile_lease
from src.fb_ads_rpa.profile_lease import ProfileLeaseError

log = logging.getLogger(__name__)

VERSION = 1
DEFAULT_HOURS = 8.0
MIN_HOURS = 1.0
MAX_HOURS = 72.0
AUDIT_FILE = "audit.jsonl"
DAMAGED_MESSAGE = "The account is held; the hold record is damaged. Tell the admin."

#: Tests replace this with a fake clock.
now = lambda: datetime.now(timezone.utc)  # noqa: E731


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse(value: Any) -> datetime:
    moment = datetime.fromisoformat(str(value))
    if moment.tzinfo is None:
        raise ValueError("naive time")
    return moment


def display_name(email: str) -> str:
    """ACL-3173 Q4: the part of the email before `@`."""
    return str(email or "").split("@", 1)[0] or "unknown"


@dataclass
class Hold:
    profile_key: str
    account: str
    by_email: str
    by_role: str
    taken_at: str
    expires_at: str
    node_id: str = ""
    problem: dict | None = None
    job_id: str = ""
    profile: dict = field(default_factory=dict)
    #: True when the file exists but could not be understood (fail closed).
    damaged: bool = False
    #: The file name stem (sha256 of the key): how an admin returns a damaged hold whose key is unknown.
    file_id: str = field(default="", compare=False)

    @property
    def name(self) -> str:
        return display_name(self.by_email)

    def expires(self) -> datetime:
        return _parse(self.expires_at)

    def until(self) -> str:
        """Local HH:MM of the expiry (what the buyer sees)."""
        try:
            return self.expires().astimezone().strftime("%H:%M")
        except (TypeError, ValueError):
            return "?"

    def expired(self, at: datetime | None = None) -> bool:
        if self.damaged:
            return False
        try:
            return self.expires() <= (at or now())
        except (TypeError, ValueError):
            return False

    def message(self) -> str:
        if self.damaged:
            return DAMAGED_MESSAGE
        if self.expired():
            return "The buyer hold expired. Confirm that the profile is closed before returning it."
        return (f"This account is with buyer {self.name} on their own PC until {self.until()}. "
                "The server will not open it until it is returned.")

    def to_json(self) -> dict:
        data = asdict(self)
        data.pop("damaged")
        data.pop("file_id")
        return {"v": VERSION, **data}

    def public(self) -> dict:
        """What the UI may show (no email)."""
        return {"held": True, "account": self.account, "by": self.name, "until": self.until(),
                "expires_at": self.expires_at, "taken_at": self.taken_at, "problem": self.problem,
                "profile": dict(self.profile), "damaged": self.damaged, "expired": self.expired()}


class ProfileHeld(ProfileLeaseError):
    """A server operation reached a profile that is with a buyer. Not "busy": do not retry."""

    def __init__(self, hold: Hold) -> None:
        super().__init__(hold.message())
        self.hold = hold


# ---------------------------------------------------------------- settings


def hold_hours() -> float:
    raw = os.environ.get("ACL_HOLD_HOURS", "").strip()
    if not raw:
        return DEFAULT_HOURS
    try:
        hours = float(raw)
    except ValueError:
        hours = -1.0
    if not (MIN_HOURS <= hours <= MAX_HOURS):
        log.warning("ACL_HOLD_HOURS=%r is outside %s-%s hours; using %s", raw, MIN_HOURS, MAX_HOURS, DEFAULT_HOURS)
        return DEFAULT_HOURS
    return hours


# ---------------------------------------------------------------- files


def root() -> Path:
    # Read at call time: tests (and the conftest) replace `_lease_root`.
    return profile_lease._lease_root() / "holds"


def _path(key: str) -> Path:
    return root() / (profile_lease.profile_file_id(key) + ".json")


def _damaged(key: str, path: Path | None = None) -> Hold:
    return Hold(profile_key=key, account="", by_email="", by_role="", taken_at="", expires_at="", damaged=True,
                file_id=path.stem if path is not None else "")


def _read(path: Path, key: str | None) -> Hold | None:
    """The hold in `path`, expired or not. None only when the file does not exist."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        log.warning("Cannot read the buyer hold file %s; treating the profile as held", path.name)
        return _damaged(key or "", path)
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("v") != VERSION:
            raise ValueError("unknown version")
        hold = Hold(profile_key=str(data["profile_key"]), account=str(data.get("account") or ""),
                    by_email=str(data["by_email"]), by_role=str(data.get("by_role") or ""),
                    taken_at=str(data["taken_at"]), expires_at=str(data["expires_at"]),
                    node_id=str(data.get("node_id") or ""),
                    problem=data.get("problem") if isinstance(data.get("problem"), dict) else None,
                    job_id=str(data.get("job_id") or ""),
                    profile=data.get("profile") if isinstance(data.get("profile"), dict) else {})
        _parse(hold.expires_at)
        _parse(hold.taken_at)
        if key is not None and hold.profile_key != key:
            raise ValueError("profile key mismatch")
    except (ValueError, KeyError, TypeError):
        log.warning("The buyer hold file %s is damaged; treating the profile as held", path.name)
        return _damaged(key or "", path)
    hold.file_id = path.stem
    return hold


def get(key: str) -> Hold | None:
    """A hold remains blocking through expiry until confirmed return."""
    return _read(_path(key), key)


def _require_lease(key: str) -> None:
    if not profile_lease.profile_lock(key).held_by_current_thread():
        raise RuntimeError("A buyer hold is written or deleted only while holding the profile lease")


def _replace_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def close_revision(profile_id: str) -> str | None:
    """The last buyer handoff's revision, shared by all processes on the server."""
    try:
        key = profile_lease.physical_profile_key(profile_id)
    except ProfileLeaseError:
        return ""
    try:
        return _path(key).with_suffix(".close-revision").read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError):
        return None  # Cannot prove a deferred close still belongs to this opening.


def put(hold: Hold) -> None:
    """Save a hold after the profile was stopped. The caller holds the profile lease."""
    _require_lease(hold.profile_key)
    path = _path(hold.profile_key)
    # Keep the revision after return or expiry. A process can miss the entire hold
    # interval, but cannot adopt or execute a deferred close of the stopped window.
    _replace_text(path.with_suffix(".close-revision"), uuid4().hex)
    _replace_text(path, json.dumps(hold.to_json(), ensure_ascii=False, indent=1))


def delete(key: str) -> bool:
    """Remove a hold file (True when there was one). The caller holds the profile lease."""
    _require_lease(key)
    try:
        _path(key).unlink()
        return True
    except FileNotFoundError:
        return False


def new_hold(*, profile_key: str, account: str, email: str, role: str, node_id: str = "",
             problem: dict | None = None, job_id: str = "", profile: dict | None = None) -> Hold:
    taken = now()
    return Hold(profile_key=profile_key, account=account, by_email=str(email).strip().lower(), by_role=role,
                taken_at=_iso(taken), expires_at=_iso(taken + timedelta(hours=hold_hours())),
                node_id=node_id, problem=problem, job_id=job_id, profile=dict(profile or {}))


def _files() -> list[Path]:
    try:
        return sorted(p for p in root().glob("*.json") if p.is_file())
    except OSError as exc:
        log.error("Cannot list the buyer holds folder (errno %s)", getattr(exc, "errno", None))
        return []


def store_problem() -> str:
    """Plain text when the holds folder exists but cannot be listed (then every hold read fails closed)."""
    try:
        if not root().exists():
            return ""
        list(root().glob("*.json"))
        return ""
    except OSError as exc:
        return f"The buyer holds folder cannot be read (errno {getattr(exc, 'errno', None)}). Tell the admin."


def active() -> list[Hold]:
    """Every active hold on this machine (damaged ones included: they refuse work)."""
    out = []
    for path in _files():
        hold = _read(path, None)
        if hold is not None:
            out.append(hold)
    return out


def by_email(email: str) -> list[Hold]:
    want = str(email or "").strip().lower()
    return [h for h in active() if not h.damaged and h.by_email == want]


# ---------------------------------------------------------------- audit


def audit(event: str, *, hold: Hold, **fields: Any) -> None:
    """One JSON line per take/return/expire/skip. Never raises (logged instead)."""
    line = {"time": _iso(now()), "event": event, "profile_key": hold.profile_key, "account": hold.account,
            "by": hold.by_email, **fields}
    try:
        root().mkdir(parents=True, exist_ok=True)
        with open(root() / AUDIT_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        log.exception("Could not write the buyer hold audit (%s)", event)


def audit_lines() -> list[dict]:
    try:
        lines = (root() / AUDIT_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def skips(hold: Hold) -> dict:
    """How many server operations this hold refused (from the audit, B1) and the last one."""
    rows = [r for r in audit_lines() if r.get("event") == "skip" and r.get("profile_key") == hold.profile_key
            and str(r.get("time") or "") >= hold.taken_at]
    last = rows[-1] if rows else {}
    return {"count": len(rows), "last_what": last.get("what", ""), "last_at": last.get("time", "")}


def record_skip(hold: Hold, what: str) -> None:
    """Audit-only (B1): never rewrites the hold file."""
    audit("skip", hold=hold, what=str(what or "")[:120])


# ---------------------------------------------------------------- enforcement

_bypass = threading.local()


@contextmanager
def bypass() -> Iterator[None]:
    """Only take/return/sweep: lets this thread take the lease of a held profile."""
    depth = getattr(_bypass, "depth", 0)
    _bypass.depth = depth + 1
    try:
        yield
    finally:
        _bypass.depth = depth


def bypassed() -> bool:
    return getattr(_bypass, "depth", 0) > 0


def check(key: str, what: str = "") -> None:
    """Raise ProfileHeld when the profile is with a buyer (records the skip). No-op inside `bypass()`."""
    if bypassed():
        return
    hold = get(key)
    if hold is None:
        from src.web import profile_ownership
        profile_ownership.check_profile(key)
        return
    record_skip(hold, what or threading.current_thread().name)
    raise ProfileHeld(hold)


def check_profile_id(profile_id: str, what: str = "", *, provider: str = "multilogin") -> None:
    """Same check by a raw profile id (any case); an id that is not a valid key is left to the caller."""
    try:
        key = profile_lease.physical_profile_key(profile_id, provider=provider)
    except ProfileLeaseError:
        return
    check(key, what)


def delete_damaged(file_id: str) -> bool:
    """Remove an unreadable legacy hold under the same OS lock."""
    from src.web import profile_ownership
    if profile_ownership.enabled():
        return False  # An unknown physical profile cannot be centrally reconciled by file id.
    name = str(file_id or "").strip().lower()
    try:
        lock = profile_lease.lock_profile_file(name)
    except ValueError:
        return False
    path = root() / (name + ".json")
    with lock:
        hold = _read(path, None)
        if hold is None or not hold.damaged:
            return False
        path.unlink()
        audit("return", hold=hold, damaged=True)
        return True


def held_profile_id(profile_id: str) -> Hold | None:
    """The hold of a raw profile id without recording a skip (coordinator, UI)."""
    try:
        key = profile_lease.physical_profile_key(profile_id)
    except ProfileLeaseError:
        return None
    return get(key)


# ---------------------------------------------------------------- sweeper


def sweep() -> list[Hold]:
    """Audit expired holds under their lease; preserve them until closure is reconciled."""
    gone = []
    for path in _files():
        hold = _read(path, None)
        if hold is None or hold.damaged or not hold.expired():
            continue
        try:
            lease = profile_lease.profile_lock(hold.profile_key)
        except ProfileLeaseError:
            continue
        with bypass():
            if not lease.acquire(blocking=False):
                continue
            try:
                again = _read(path, hold.profile_key)
                if again is None or again.damaged or again.taken_at != hold.taken_at or not again.expired():
                    continue
                marker = path.with_suffix(".expire-revision")
                revision = close_revision(again.profile_key) or again.taken_at
                try:
                    try:
                        if marker.read_text(encoding="utf-8") == revision:
                            continue
                    except FileNotFoundError:
                        pass
                    _replace_text(marker, revision)
                except (OSError, UnicodeError) as exc:
                    # One damaged marker never stops the round or removes its hold.
                    log.warning("Could not mark an expired buyer hold (errno %s)", getattr(exc, "errno", None))
                    continue
                audit("expire", hold=again)
                gone.append(again)
            finally:
                lease.release()
    return gone
