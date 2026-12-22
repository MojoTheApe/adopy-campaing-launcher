"""Offline preflight for dynamic Multilogin inventory on a local Web Staging Hub."""
import argparse
import json
import re
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from dotenv.parser import parse_stream


_WORKER_PINS = {"HUB_URL", "WEB_ONBOARDING_ENV", "WEB_APPROVED_INVENTORY"}
_SHARED_PINS = {"ACL_HUB_URL", "WEB_ONBOARDING_HUB", "WEB_ONBOARDING_ENV"}


def _pins(path, keys):
    """Inspect each binding before dotenv can silently replace an earlier pin."""
    pins = {}
    with path.open(encoding="utf-8-sig") as stream:
        for binding in parse_stream(stream):
            if binding.error:
                raise ValueError("Malformed dotenv")
            key = binding.key
            if key is None or key.upper() not in keys:
                continue
            if key not in keys or key in pins or not binding.value or "\x00" in binding.value:
                raise ValueError("Ambiguous or invalid pin")
            pins[key] = binding.value
    return pins


def _canonical_origin(hub):
    if not re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost|\[::1\]):[1-9][0-9]{0,4}", hub):
        return False
    # URL.origin omits the default port, so an explicit default never matches.
    origin = urlsplit(hub)
    return origin.port != (443 if origin.scheme == "https" else 80)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)


def _valid(row):
    fields = {"user_email", "country", "account_name", "ad_account_id", "resolve"}
    return (isinstance(row, dict) and set(row) == fields
            and all(isinstance(v, str) for v in row.values())
            and row["resolve"] == "multilogin"
            and re.fullmatch(r"[A-Za-z0-9_-]{2,100}", row["account_name"])
            and re.fullmatch(r"[A-Z]{2}", row["country"])
            and re.fullmatch(r"[1-9][0-9]{0,29}", row["ad_account_id"])
            and re.fullmatch(r"[^@\s]+@[^@\s]+", row["user_email"])
            and row["user_email"] == row["user_email"].lower())


def _name_key(name, groups):
    """Mirror Hub nameKey for single-token inventory names."""
    word = name.lower()
    for index, prefixes in enumerate(groups):
        for prefix in prefixes:
            if word.startswith(prefix) and len(word) > len(prefix):
                return index, word[len(prefix):]
    return word


def _prefix_groups():
    config = _read(Path(__file__).resolve().parents[1] / "config/account_name_rules.json")
    rules = config["rules"]
    if not isinstance(rules, list) or not rules:
        raise ValueError("Invalid name rules")
    for rule in rules:
        prefixes = rule["prefixes"]
        if (not isinstance(prefixes, list) or len(prefixes) < 2
                or not all(isinstance(p, str) and p.strip() for p in prefixes)):
            raise ValueError("Invalid name prefixes")
        yield sorted((p.strip().lower() for p in prefixes), key=len, reverse=True)


def _check_rows(rows, buyer, name, country, ad_id):
    if not isinstance(rows, list) or not rows or not all(map(_valid, rows)):
        return "Invalid or unsupported inventory. Expected dynamic entries only."
    groups = list(_prefix_groups())
    names = {_name_key(row["account_name"], groups) for row in rows}
    if len(names) != len(rows) or len({row["ad_account_id"] for row in rows}) != len(rows):
        return "Ambiguous inventory. Reconcile duplicate names or account IDs."
    query = _name_key(name, groups)
    numeric = re.fullmatch(r"[0-9]+", name)
    matches = [row for row in rows if row["user_email"] == buyer
               and (_name_key(row["account_name"], groups) == query
                    or (numeric and row["account_name"].endswith(name)))]
    if len(matches) > 1:
        return "Ambiguous inventory. Reconcile matching names for this buyer."
    if not matches or matches[0] != dict(user_email=buyer, account_name=name, country=country,
                                         ad_account_id=ad_id, resolve="multilogin"):
        return "No exact approved match. Verify the recipient, full name, country and account ID."
    return None


def check(base, expected, buyer, name, country, ad_id, *, candidate=None, now_ms=None):
    """Return a safe status. Never derive expected ownership from the inventory."""
    try:
        root = base / "root"
        gateway = _read(root / "gateway/gateway.json")
        shared = _pins(root / "shared/.env", _SHARED_PINS)
        worker = tomllib.loads((base / "local.toml").read_text(encoding="utf-8-sig"))["vars"]
        local = _pins(base / ".dev.vars", _WORKER_PINS)
        if local.keys() & worker.keys():
            return False, "Conflicting Worker settings."
        worker.update(local)
        inv = _read(candidate) if candidate else json.loads(worker["WEB_APPROVED_INVENTORY"], object_pairs_hook=_unique)
        if not isinstance(inv, dict) or set(inv) != {"hub", "environment", "verified_ms", "rows"}:
            return False, "Invalid inventory format."
        hub = gateway["hub_url"]
        if (not _canonical_origin(hub) or not expected or expected.strip() != expected
                or not (hub == shared["ACL_HUB_URL"] == shared["WEB_ONBOARDING_HUB"] == worker["HUB_URL"] == inv["hub"])
                or not (expected == shared["WEB_ONBOARDING_ENV"] == worker["WEB_ONBOARDING_ENV"] == inv["environment"])):
            return False, "Wrong environment or local Hub origin."
        error = _check_rows(inv["rows"], buyer, name, country, ad_id)
        if error:
            return False, error
        stamp = inv["verified_ms"]
        now = time.time_ns() // 1_000_000 if now_ms is None else now_ms
        if type(stamp) is not int or not 0 < stamp <= now:
            return False, "Invalid verification timestamp."
        left = stamp + 3_600_000 - now
        if left <= 0:
            return False, "Inventory expired. Obtain a fresh independently verified snapshot."
        return True, f"Offline match, {left // 1000}s remaining. Live Hub and provider checks still required."
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return False, "Cannot validate configuration or inventory."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--expected", type=Path, required=True, help="Protected independently reviewed request JSON")
    parser.add_argument("--candidate", type=Path)
    args = parser.parse_args()
    try:
        request = _read(args.expected)
        ok, message = check(args.base, request["environment"], request["user_email"], request["account_name"],
                            request["country"], request["ad_account_id"], candidate=args.candidate)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        ok, message = False, "Invalid expected request."
    print("Candidate:" if args.candidate else "Configured:", message)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
