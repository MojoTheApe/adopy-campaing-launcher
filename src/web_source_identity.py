"""Verify an exported Web source tree against its actual Git commit.

This is Git object identity, not a publisher signature. Compare the returned
commit with the independently trusted release/source reference before rollout.
"""
from __future__ import annotations

import base64
from functools import lru_cache
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys

from src.packaged_runtime import build_identity


PROOF_FILE = "acl-web-source-proof.json"
_MAX_PROOF_BYTES = 8 * 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{40}")
_MODES = {"100644", "100755"}


def object_sha(kind: str, content: bytes) -> str:
    return hashlib.sha1(kind.encode("ascii") + b" " + str(len(content)).encode("ascii")
                        + b"\0" + content).hexdigest()


def path_parts(name: str) -> tuple[str, ...]:
    parts = tuple(name.split("/"))
    if (not parts or any(not part or part.casefold() in (".", "..", ".git") or "\\" in part or ":" in part
                         or part.endswith((" ", ".")) for part in parts)
            or PurePosixPath(name).is_absolute() or name.casefold() == PROOF_FILE.casefold()):
        raise ValueError("Unsupported export path")
    return parts


def _blob_sha(path: Path) -> str:
    with path.open("rb") as stream:
        size = path.stat().st_size
        digest = hashlib.sha1(f"blob {size}\0".encode("ascii"))
        read = 0
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            read += len(chunk)
        if read != size:
            raise ValueError("Export file changed during verification")
        return digest.hexdigest()


def _tree_hash(node: dict) -> str:
    entries = []
    for name, value in node.items():
        if isinstance(value, dict):
            mode, sha = "40000", _tree_hash(value)
            sort_name = (name + "/").encode("utf-8")
        else:
            mode, sha = value
            sort_name = name.encode("utf-8")
        record = (mode + " " + name).encode("utf-8") + b"\0" + bytes.fromhex(sha)
        entries.append((sort_name, record))
    return object_sha("tree", b"".join(record for _, record in sorted(entries)))


def verify_export(root: Path) -> dict[str, str]:
    """Validate all tracked export bytes, tree structure and raw commit object."""
    root = root.resolve()
    proof_file = root / PROOF_FILE
    if proof_file.is_symlink():
        raise ValueError("Invalid export proof")
    with proof_file.open("rb") as stream:
        raw = stream.read(_MAX_PROOF_BYTES + 1)
    if len(raw) > _MAX_PROOF_BYTES:
        raise ValueError("Oversized export proof")
    proof = json.loads(raw)
    if not isinstance(proof, dict) or proof.get("schema") != 1:
        raise ValueError("Invalid export proof")
    commit = base64.b64decode(proof["commit"], validate=True)
    commit_sha = object_sha("commit", commit)
    if proof.get("sha") != commit_sha:
        raise ValueError("Invalid source commit")
    header = commit.split(b"\n", 1)[0]
    if not re.fullmatch(rb"tree [0-9a-f]{40}", header):
        raise ValueError("Invalid commit tree")
    expected_tree = header[5:].decode("ascii")
    files = proof["files"]
    if not isinstance(files, list) or not files or len(files) > 20000:
        raise ValueError("Invalid source file inventory")
    node: dict = {}
    names: set[str] = set()
    directories: dict[str, str] = {}
    for row in files:
        name, mode, blob = row
        parts = path_parts(name)
        if name.casefold() in names or mode not in _MODES or not _SHA.fullmatch(blob):
            raise ValueError("Invalid source file inventory")
        names.add(name.casefold())
        for index in range(1, len(parts)):
            directory = "/".join(parts[:index])
            if directories.setdefault(directory.casefold(), directory) != directory:
                raise ValueError("Conflicting source directory names")
        path = root.joinpath(*parts)
        # Do not follow source symlinks or junctions outside the export root.
        if path.resolve() != path or any(parent.is_symlink() for parent in (path, *path.parents)
                                        if parent != root and root in parent.parents):
            raise ValueError("Unexpected source link")
        if not path.is_file() or _blob_sha(path) != blob:
            raise ValueError("Export source file differs")
        branch = node
        for part in parts[:-1]:
            branch = branch.setdefault(part, {})
            if not isinstance(branch, dict):
                raise ValueError("Invalid source tree")
        if parts[-1] in branch:
            raise ValueError("Invalid source tree")
        branch[parts[-1]] = (mode, blob)
    if _tree_hash(node) != expected_tree:
        raise ValueError("Export does not match commit tree")
    return {"sha": commit_sha, "short": commit_sha[:12], "tag": f"source-{commit_sha}", "tree": expected_tree}


@lru_cache(maxsize=4)
def _cached_source(root: Path) -> dict[str, str]:
    try:
        return verify_export(root)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def web_identity(root: Path) -> dict[str, str]:
    """Read only the executing Web artifact; never borrow Desktop or Git cwd."""
    if getattr(sys, "frozen", False):
        return build_identity()
    return dict(_cached_source(root.resolve()))
