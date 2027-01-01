"""ACL-3178: accounts removed from the Builder of one country ("hidden in Builder").

The Builder lists an account in a country from two sources: the statistics
workbook (it spent there) and the account links (connected by hand). Unlinking
removes only the second source, so a workbook account would come back on the
next refresh. Removing an account from the Builder is therefore a view setting
of the Builder itself: per buyer, per machine, per country.

Nothing else changes: the account map, the Accounts tab, the workbook, LQA and
Keitaro history and Meta keep the account. Linking the account to the country
again (``/account-links`` link, used by «+ Account» and the account map) shows it
again, otherwise "Add" would silently do nothing.

File format: ``{"v": 1, "buyers": {"<buyer key or ''>": {"<country>|<account>": "<label>", ...}}}``.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable

from config.paths import _atomic_write, get_builder_hidden_path, machine_file_lock

_lock = threading.RLock()
_log = logging.getLogger(__name__)


@contextmanager
def _transaction():
    with _lock:
        lock_path = Path(get_builder_hidden_path()).with_suffix(".lock")
        with machine_file_lock(lock_path):
            yield


def _norm(text) -> str:
    return " ".join(str(text or "").split())


def _buyer_key(buyer: str | None) -> str:
    """The default buyer and "no buyer" share one set, like the Builder drafts."""
    key = _norm(buyer).casefold()
    if not key:
        return ""
    try:
        from src.web.buyer import default_cm

        if key == _norm(default_cm()).casefold():
            return ""
    except Exception:  # noqa: BLE001 - no buyer config means the default set
        pass
    return key


def _country_key(country: str) -> str:
    """The form posts the full name, account links may hold the code: "Saudi Arabia" = "SA".
    An unknown name stays itself (no 2-letter guess that could collide with a real code)."""
    from src.analysis_agent.country_names import COUNTRY_CODES

    name = _norm(country)
    if len(name) == 2 and name.isalpha():
        return name.casefold()
    code = COUNTRY_CODES.get(name.casefold())
    return (code or name).casefold()


def _account_key(account: str) -> str:
    """One account under both names of an explicit rule (ACL-3075), else case and spaces only."""
    from src.analysis_agent.account_names import account_key, rule_split

    label = _norm(account)
    return account_key(label) if rule_split(label) else label.casefold()


def key(country: str, account: str) -> str:
    return f"{_country_key(country)}|{_account_key(account)}"


def _read_all(*, for_write: bool = False) -> dict[str, dict[str, str]]:
    """Unreadable or missing file → nothing hidden: showing every account beats
    losing accounts to a broken view setting. ``for_write`` (ACL-3195): a file that
    exists but cannot be read raises, so it is never replaced by an empty list."""
    path = get_builder_hidden_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        if for_write and isinstance(exc, OSError):
            raise
        _log.warning("ACL-3178: %s is unreadable; nothing is hidden in the builder", path, exc_info=True)
        return {}
    buyers = data.get("buyers") if isinstance(data, dict) else None
    if not isinstance(buyers, dict):
        _log.warning("ACL-3178: %s has no buyers map; nothing is hidden in the builder", path)
        return {}
    out: dict[str, dict[str, str]] = {}
    for buyer, items in buyers.items():
        if isinstance(buyer, str) and isinstance(items, dict):
            out[buyer] = {k: v for k, v in items.items()
                          if isinstance(k, str) and "|" in k and isinstance(v, str)}
    return out


def _keep_broken_copy() -> None:
    """Before the first write over a file we could not read, keep it next to it: the
    next hide would otherwise replace every buyer's list without a trace."""
    path = get_builder_hidden_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("buyers"), dict):
            return
    except FileNotFoundError:
        return
    except ValueError:  # an OSError propagates: a file that cannot be read is left alone
        pass
    try:
        os.replace(path, f"{path}.bad-{time.strftime('%Y%m%d-%H%M%S')}")
    except OSError:
        _log.warning("ACL-3178: could not keep a copy of the broken %s", path, exc_info=True)


def _write_all(buyers: dict[str, dict[str, str]]) -> None:
    _keep_broken_copy()
    clean = {b: dict(sorted(v.items())) for b, v in buyers.items() if v}
    _atomic_write(get_builder_hidden_path(),
                  json.dumps({"v": 1, "buyers": clean}, ensure_ascii=False, indent=2).encode("utf-8"))


def load(buyer: str | None) -> set[str]:
    return set(_read_all().get(_buyer_key(buyer), {}))


def labels_in(buyer: str | None, country: str) -> list[str]:
    """Labels hidden in one country for this buyer, for the Builder counter."""
    prefix = _country_key(country) + "|"
    items = _read_all().get(_buyer_key(buyer), {})
    return sorted((label for k, label in items.items() if k.startswith(prefix)), key=str.casefold)


def is_hidden(buyer: str | None, country: str, account: str, hidden: set[str] | None = None) -> bool:
    return key(country, account) in (load(buyer) if hidden is None else hidden)


def _labels(accounts: Iterable[str]) -> list[str]:
    return [_norm(a) for a in accounts if _norm(a)]


def hide(buyer: str | None, country: str, accounts: Iterable[str]) -> list[str]:
    """Hide accounts in one country for this buyer. Returns the labels newly hidden."""
    labels = _labels(accounts)
    if not _norm(country) or not labels:
        return []
    with _transaction():
        all_buyers = _read_all(for_write=True)
        bkey = _buyer_key(buyer)
        current = dict(all_buyers.get(bkey, {}))
        changed = []
        for label in labels:
            k = key(country, label)
            if k not in current:
                current[k] = label
                changed.append(label)
        if changed:
            all_buyers[bkey] = current
            _write_all(all_buyers)
        return changed


def unhide(buyer: str | None, country: str, accounts: Iterable[str]) -> list[str]:
    """Show accounts again in one country for this buyer. Returns the labels that were hidden."""
    labels = _labels(accounts)
    if not _norm(country) or not labels:
        return []
    with _transaction():
        all_buyers = _read_all(for_write=True)
        bkey = _buyer_key(buyer)
        current = dict(all_buyers.get(bkey, {}))
        changed = []
        for label in labels:
            k = key(country, label)
            if k in current:
                del current[k]
                changed.append(label)
        if changed:
            all_buyers[bkey] = current
            _write_all(all_buyers)
        return changed


def stamp() -> str:
    """File stamp for render cache keys: any change re-renders the Builder."""
    try:
        st = Path(get_builder_hidden_path()).stat()
    except OSError:
        return "-"
    return f"{st.st_mtime_ns}:{st.st_size}"
