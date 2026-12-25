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
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.web_source_identity import PROOF_FILE, object_sha, path_parts, tree_identity, verify_export


def export(checkout: Path, sha: str, output: Path) -> dict[str, str]:
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Provide the full independently trusted Git commit SHA")

    def git(*args: str, data: bytes | None = None) -> bytes:
        return subprocess.check_output(["git", "-C", str(checkout), *args], input=data)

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
    tree, _, _ = tree_identity(entries)
    if commit.split(b"\n", 1)[0] != b"tree " + tree.encode("ascii"):
        raise ValueError("Source inventory differs from the requested Git tree")
    # git archive may apply checkout attributes (e.g. CRLF conversion).
    # Read exact raw Git objects instead, in bounded batches.
    output.mkdir(parents=True, exist_ok=False)
    for start in range(0, len(entries), 32):
        batch = entries[start:start + 32]
        request = b"".join((blob + "\n").encode("ascii") for _, _, blob in batch)
        result = io.BytesIO(git("cat-file", "--batch", data=request))
        for name, _, blob in batch:
            actual, kind, size = result.readline().decode("ascii").split()
            if actual != blob or kind != "blob":
                raise ValueError("Unexpected Git export object")
            content = result.read(int(size))
            if result.read(1) != b"\n" or object_sha("blob", content) != blob:
                raise ValueError("Export altered tracked source bytes")
            target = output.joinpath(*path_parts(name))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        if result.read(1):
            raise ValueError("Unexpected Git export bytes")
    proof = {"schema": 1, "sha": sha, "commit": base64.b64encode(commit).decode("ascii"), "files": entries}
    (output / PROOF_FILE).write_text(json.dumps(proof, separators=(",", ":")), encoding="utf-8")
    return verify_export(output)


def export_zip(checkout: Path, sha: str, output: Path) -> dict[str, str]:
    """Package only the verified export, including its proof, at the ZIP root."""
    with TemporaryDirectory() as directory:
        root = Path(directory) / "source"
        result = export(checkout, sha, root)
        output.parent.mkdir(parents=True, exist_ok=True)
        with ZipFile(output, "x", compression=ZIP_DEFLATED) as archive:
            for path in root.rglob("*"):
                if path.is_file():
                    archive.write(path, path.relative_to(root).as_posix())
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--zip", action="store_true", help="Write a new portable ZIP instead of a directory")
    args = parser.parse_args()
    build = export_zip if args.zip else export
    print(json.dumps(build(args.checkout.resolve(), args.commit, args.output.resolve())))


if __name__ == "__main__":
    main()
