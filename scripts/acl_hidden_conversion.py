"""ACL-3601: turn old "hidden" marks into removals in the ACL Hub, once.

    python scripts/acl_hidden_conversion.py                      dry run: counts per person, nothing is written
    python scripts/acl_hidden_conversion.py --names FILE         dry run that also writes the account names to FILE
    python scripts/acl_hidden_conversion.py --apply --copy FILE  saves the rows to FILE, then removes them (runs once)
    python scripts/acl_hidden_conversion.py --rollback           puts back what the apply removed

An account the person took into use again after the mark (assigned or added again, or put into a country) is kept.
Needs ACL_HUB_URL and ACL_HUB_OWNER_KEY. The output and FILE name people: keep them out of the repository.
Run it only with the owner's approval, after the new Hub is deployed.
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Callable

Post = Callable[[str, bytes, dict], tuple]


def _http_post(url: str, body: bytes, headers: dict) -> tuple:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - the Hub address of the operator
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}


def _names_the_repository(path: Path) -> bool:
    """Inside this checkout or any other checkout of this repository, however the path is spelled."""
    text = str(path)
    for prefix, plain in (("\\\\?\\UNC\\", "\\\\"), ("\\\\?\\", ""), ("\\\\.\\", "")):
        if text.upper().startswith(prefix):
            text = plain + text[len(prefix):]
            break
    target = Path(text).resolve()
    if target.is_relative_to(Path(__file__).resolve().parents[1]):
        return True
    return any((folder / ".git").exists() and ((folder / "deploy" / "acl-hub").is_dir() or (folder / "serve.py").is_file())
               for folder in (target, *target.parents))


def main(argv: list[str] | None = None, *, post: Post | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rollback", action="store_true")
    parser.add_argument("--copy", type=Path, help="new file for the rows as they are now; required with --apply")
    parser.add_argument("--names", type=Path, help="new file for the account names of both groups")
    args = parser.parse_args(argv)
    for path in (args.names, args.copy):
        if path is not None and _names_the_repository(path):
            print("The file names people: choose a place outside the repository.")
            return 1
    if args.names is not None and args.names.exists():
        print("--names needs the name of a new file.")
        return 1
    if args.apply and (args.copy is None or args.copy.exists()):
        print("--apply needs --copy with the name of a new file.")
        return 1
    base = (os.environ.get("ACL_HUB_URL") or "").strip().rstrip("/")
    key = (os.environ.get("ACL_HUB_OWNER_KEY") or "").strip()
    if not base or not key:
        print("Set ACL_HUB_URL and ACL_HUB_OWNER_KEY (see deploy/acl-hub/README.md).")
        return 1
    post = post or _http_post

    def call(what: str) -> "dict | None":
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "acl-operator"}
        try:
            status, data = post(f"{base}/api/hidden-conversion", json.dumps({"mode": what}).encode("utf-8"), headers)
        except (urllib.error.URLError, OSError) as exc:
            print(f"Network error: {type(exc).__name__}. Check the state with a dry run before trying again.")
            return None
        if status != 200:
            print(f"Hub answered {status}: {data.get('error', '')}")
            return None
        return data

    if args.rollback:
        done = call("rollback")
        if done is None:
            return 2
        print(f"Rolled back: {done['accounts']} account(s), {done['countries']} countr(y/ies), "
              f"{done['marks']} mark(s) of kept accounts.")
        return 0

    plan = call("dry_run")
    if plan is None:
        return 2
    for person in plan["people"]:
        print(f"{person['user_email']}: {person['marks']} mark(s); will be removed: {person['accounts']} account(s), "
              f"{person['countries']} countr(y/ies) with them; kept, in use again: {person['kept']}")
    total = sum(p["accounts"] for p in plan["people"])
    kept = sum(p["kept"] for p in plan["people"])
    print(f"Total: {len(plan['people'])} person(s), {total} account(s) to remove, {kept} kept.")
    for reason, count in sorted(Counter(r["reason"] for r in plan["kept"]).items()):
        print(f"Kept, {reason}: {count}")
    if args.names is not None:
        with open(args.names, "x", encoding="utf-8") as fh:
            fh.write("Will be removed\n")
            fh.writelines(f"  {r['user_email']}: {r['account_name']}\n" for r in plan["assignments"])
            fh.write("Kept, in use again\n")
            fh.writelines(f"  {r['user_email']}: {r['account_name']} | marked {r['marked_at']} | "
                          f"{r['use']} {r['used_at']} | {r['reason']}\n" for r in plan["kept"])
        print(f"Names written to {args.names}")
    if plan.get("state") and not plan["state"].get("rolled_back_at"):
        print(f"Already applied at {plan['state']['applied_at']}.")
        return 2 if args.apply else 0
    if not args.apply:
        print("Dry run: nothing was changed.")
        return 0
    with open(args.copy, "x", encoding="utf-8") as fh:
        json.dump({key: plan[key] for key in ("assignments", "links", "kept")}, fh, ensure_ascii=False, indent=2)
    done = call("apply")
    if done is None:
        return 2
    print(f"Applied: {done['accounts']} account(s), {done['countries']} countr(y/ies). Copy: {args.copy}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
