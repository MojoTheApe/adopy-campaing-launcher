"""ACL-3124: repair bare Keitaro links saved on this machine, once per start.

Until ACL-3124 Generate returned ``https://tkr.<domain>/<alias>`` without the Facebook query, and buyers saved
that link in the account map. Ads published with it reach Keitaro without the ad set and the ad, so deposits lose
their attribution. At start-up this module adds the missing pairs (``fb_query.with_fb_query``) to:

- the account map (``tracking_link`` and the legacy ``link`` cells);
- the Generate records (``limited_qa.repair_tracking_urls``).

Builder drafts and ``Upload FB.xlsx`` are not rewritten: publish adds the query to whatever link they carry.

Nothing to change -> nothing written (a second start is a no-op). Something to change -> the original bytes go to
``<file>.acl3124-<YYYYmmdd-HHMMSS>.bak`` first; if the backup fails, the file is not written. The log carries
counts only, never links or account names. A failure here never stops the dashboard.
"""
from __future__ import annotations

import csv
import json
import logging
from datetime import datetime
from pathlib import Path

from config.paths import get_ad_account_map_path, write_csv_atomic
from src.keitaro import fb_query as _fq
from src.meta_campaign_agent.ad_account_map import parse_tracking_links

_log = logging.getLogger(__name__)
_REPO_ROOT = Path(__file__).resolve().parents[2]
_LINK_COLUMNS = ("tracking_link", "link")


def _backup(path: Path, now: datetime) -> Path:
    """Copy the file byte for byte next to itself; raises when the copy cannot be made."""
    path = Path(path)
    data = path.read_bytes()
    base = f"{path.name}.acl3124-{now.strftime('%Y%m%d-%H%M%S')}"
    for n in range(100):
        target = path.with_name(f"{base}.bak" if n == 0 else f"{base}-{n}.bak")
        try:
            with open(target, "xb") as fh:
                fh.write(data)
            return target
        except FileExistsError:
            continue
    raise FileExistsError(f"no free backup name for {path.name}")


def _inside_repository(path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(_REPO_ROOT)
    except OSError:
        return False


def _write_map(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    write_csv_atomic(path, fieldnames, rows)


def repair_account_map(path: Path, now: datetime) -> int:
    """Add the Facebook query to the Keitaro links of the map; returns how many cells changed."""
    path = Path(path)
    if _inside_repository(path):
        _log.info("ACL-3124: the account map is inside the repository; it is not rewritten at start")
        return 0
    if not path.is_file():
        return 0
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        fieldnames = list(reader.fieldnames or [])
    # A rewrite would drop surplus cells (key None) and merge repeated column names: leave such a map alone.
    if len(set(fieldnames)) != len(fieldnames) or any(None in row for row in rows):
        _log.warning("ACL-3124: %s has repeated columns or rows longer than the header; its links were not "
                     "repaired", path.name)
        return 0
    changed = 0
    for row in rows:
        # ACL-3225: the per-country links (a JSON object) get the same query; an unreadable cell is left alone
        links = parse_tracking_links(row.get("tracking_links"))
        if links:
            fixed_links = {k: _fq.with_fb_query(v) if v else v for k, v in links.items()}
            if fixed_links != links:
                row["tracking_links"] = json.dumps(fixed_links, ensure_ascii=False, sort_keys=True)
                changed += sum(fixed_links[k] != links[k] for k in links)
        for col in _LINK_COLUMNS:
            value = row.get(col)
            if not isinstance(value, str):
                continue
            fixed = _fq.with_fb_query(value.strip())
            if fixed != value.strip():
                row[col] = fixed
                changed += 1
    if changed:
        saved = _backup(path, now)
        try:
            _write_map(path, fieldnames, rows)
        except OSError as exc:
            _log.warning("ACL-3124: %s was not rewritten (%s); the original is in %s", path.name,
                         exc.strerror or type(exc).__name__, saved.name)
            raise
    return changed


def _reason(exc: Exception) -> str:
    """Error type and the OS reason with the file name, never the file content (links, account names)."""
    if isinstance(exc, OSError) and exc.strerror:
        name = Path(exc.filename).name if isinstance(exc.filename, str) else ""
        return f"{type(exc).__name__}: {exc.strerror}" + (f" ({name})" if name else "")
    return type(exc).__name__


def run_once(now: datetime | None = None) -> dict[str, int]:
    """Repair the map and the Generate records; each part fails on its own and never raises."""
    from src.web import limited_qa

    now = now or datetime.now()
    counts = {"map": 0, "generate": 0}
    try:
        counts["map"] = repair_account_map(Path(get_ad_account_map_path()), now)
    except Exception as exc:  # noqa: BLE001 — the start of the dashboard matters more
        _log.warning("ACL-3124: the account map links were not repaired (%s)", _reason(exc))
    try:
        counts["generate"] = limited_qa.repair_tracking_urls(lambda p: _backup(p, now))
    except Exception as exc:  # noqa: BLE001
        _log.warning("ACL-3124: the Generate records were not repaired (%s)", _reason(exc))
    if counts["map"] or counts["generate"]:
        _log.info("ACL-3124: repaired %d map link(s), %d Generate record(s)", counts["map"], counts["generate"])
    return counts
