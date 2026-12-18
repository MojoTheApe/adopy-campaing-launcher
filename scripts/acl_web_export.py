"""Build a new Web source export from a trusted local Git commit, without deployment."""
from __future__ import annotations

import argparse
import base64
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.web_source_identity import PROOF_FILE, object_sha, path_parts, verify_export


def export(checkout: Path, sha: str, output: Path) -> dict[str, str]:
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Provide the full independently trusted Git commit SHA")

    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(checkout), *args])

    commit = git("cat-file", "commit", sha)
    if object_sha("commit", commit) != sha:
        raise ValueError("Commit object differs from requested SHA")
    entries = []
    for item in git("ls-tree", "-rz", "--full-tree", sha).split(b"\0"):
        if not item:
            continue
        fields, name = item.split(b"\t", 1)
        mode, kind, blob = fields.decode("ascii").split()
        path = name.decode("utf-8")
        path_parts(path)
        if kind != "blob" or mode not in ("100644", "100755"):
            raise ValueError("Unsupported source object")
        entries.append([path, mode, blob])
    expected = {name: blob for name, _, blob in entries}
    if len({name.casefold() for name in expected}) != len(entries):
        raise ValueError("Conflicting source paths")
    archive = git("archive", "--format=zip", sha)
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        names = [item.filename for item in bundle.infolist() if not item.is_dir()]
        if len(names) != len(expected) or set(names) != set(expected):
            raise ValueError("Export omits or duplicates tracked files")
        output.mkdir(parents=True, exist_ok=False)
        for name in names:
            content = bundle.read(name)
            if object_sha("blob", content) != expected[name]:
                raise ValueError("Export altered tracked source bytes")
            target = output.joinpath(*path_parts(name))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
    proof = {"schema": 1, "sha": sha, "commit": base64.b64encode(commit).decode("ascii"), "files": entries}
    (output / PROOF_FILE).write_text(json.dumps(proof, separators=(",", ":")), encoding="utf-8")
    return verify_export(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(export(args.checkout.resolve(), args.commit, args.output.resolve())))


if __name__ == "__main__":
    main()
