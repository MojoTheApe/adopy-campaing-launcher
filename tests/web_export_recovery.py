"""Offline Windows rehearsal for two trusted, reviewed Web commits."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.acl_web_export import export


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    if args.previous == args.candidate or not __debug__:
        parser.error("Require distinct trusted commits and enabled assertions")
    base = args.root.resolve()
    base.mkdir(exist_ok=False)
    for sha in (args.previous, args.candidate):
        export(ROOT, sha, base / sha)
    protected = {}
    for index, sha in enumerate((args.previous, args.candidate, args.candidate, args.previous)):
        source = base / sha
        data = base / f"run-{index}"
        subprocess.run([sys.executable, "-B", str(source / "tests/web_staging_preview.py"),
                        "--root", str(data), "--expected", sha, "--check-only"],
                       check=True, cwd=source)
        backup = data / "archive-backup.sqlite3"
        archive = data / "workspace/archive.sqlite3"
        assert digest(archive) == digest(backup)
        protected.update({backup: digest(backup), archive: digest(archive)})
        assert all(digest(path) == original for path, original in protected.items())
    print("Start, switch, restart and rollback passed with unchanged archive pairs")


if __name__ == "__main__":
    main()
