"""Verify an exported Web source tree against its actual Git commit.

This is Git object identity, not a publisher signature. Compare the returned
commit with the independently trusted release/source reference before rollout.
"""
from __future__ import annotations

import base64
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys

from src.packaged_runtime import build_identity


PROOF_FILE = "acl-web-source-proof.json"
_MAX_PROOF_BYTES = 8 * 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{40}")
_MODES = {"100644", "100755"}
_DOS_DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[1-9¹²³])", re.IGNORECASE)
_WINDOWS_INVALID = re.compile(r'[<>:"\\|?*\x00-\x1f\x7f-\x9f]')


def object_sha(kind: str, content: bytes) -> str:
    return hashlib.sha1(kind.encode("ascii") + b" " + str(len(content)).encode("ascii")
                        + b"\0" + content).hexdigest()


def path_parts(name: str) -> tuple[str, ...]:
    parts = tuple(name.split("/"))
    if (not parts or len(parts) > 64 or len(name) > 4096
            or any(not part or len(part) > 255 or part.casefold() in (".", "..", ".git")
                   or _WINDOWS_INVALID.search(part) or part.endswith((" ", "."))
                   or _DOS_DEVICE.fullmatch(part.split(".", 1)[0].rstrip(" ")) for part in parts)
            or PurePosixPath(name).is_absolute() or parts[0].casefold() == ".venv"
            or name.casefold() == PROOF_FILE.casefold()):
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


def _redirected(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)


def _verify_inventory(root: Path, files: set[str], directories: set[str]) -> None:
    """An unknown source, executable or cache can shadow the proven files."""
    pending = [root]
    allowed_files = files | {PROOF_FILE}
    allowed_paths = allowed_files | directories | {".venv"}
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                relative = path.relative_to(root).as_posix()
                if relative not in allowed_paths:
                    raise ValueError("Unexpected export artifact")
                if _redirected(path):
                    raise ValueError("Unexpected source link")
                if relative == ".venv":
                    if not entry.is_dir(follow_symlinks=False):
                        raise ValueError("Invalid isolated Python environment")
                    continue  # Dependencies have their own acceptance boundary.
                if entry.is_dir(follow_symlinks=False) and relative in directories:
                    pending.append(path)
                elif not entry.is_file(follow_symlinks=False) or relative not in allowed_files:
                    raise ValueError("Unexpected export artifact")



def tree_identity(files: list) -> tuple[str, set[str], set[str]]:
    """Validate every inventory path before reading or writing source files."""
    if not isinstance(files, list) or not files or len(files) > 20000:
        raise ValueError("Invalid source file inventory")
    node: dict = {}
    names: set[str] = set()
    exact_names: set[str] = set()
    directories: dict[str, str] = {}
    for row in files:
        name, mode, blob = row
        parts = path_parts(name)
        if name.casefold() in names or name.casefold() in directories or mode not in _MODES or not _SHA.fullmatch(blob):
            raise ValueError("Invalid source file inventory")
        names.add(name.casefold())
        exact_names.add(name)
        for index in range(1, len(parts)):
            directory = "/".join(parts[:index])
            if directory.casefold() in names or directories.setdefault(directory.casefold(), directory) != directory:
                raise ValueError("Conflicting source directory names")
        branch = node
        for part in parts[:-1]:
            branch = branch.setdefault(part, {})
            if not isinstance(branch, dict):
                raise ValueError("Invalid source tree")
        if parts[-1] in branch:
            raise ValueError("Invalid source tree")
        branch[parts[-1]] = (mode, blob)
    return _tree_hash(node), exact_names, set(directories.values())


def verify_export(root: Path) -> dict[str, str]:
    """Validate all tracked export bytes, tree structure and raw commit object."""
    root = root.resolve()
    proof_file = root / PROOF_FILE
    if _redirected(proof_file):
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
    tree, names, directories = tree_identity(files)
    if tree != expected_tree:
        raise ValueError("Export does not match commit tree")
    _verify_inventory(root, names, directories)
    for name, _, blob in files:
        path = root.joinpath(*path_parts(name))
        if path.resolve() != path or any(_redirected(parent) for parent in (path, *path.parents)
                                        if parent != root and root in parent.parents):
            raise ValueError("Unexpected source link")
        if not path.is_file() or _blob_sha(path) != blob:
            raise ValueError("Export source file differs")
    return {"sha": commit_sha, "short": commit_sha[:12], "tag": f"source-{commit_sha}", "tree": expected_tree}


@lru_cache(maxsize=4)
def _cached_source(root: Path) -> dict[str, str]:
    try:
        return verify_export(root)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return {}


def web_identity(root: Path) -> dict[str, str]:
    """Read only the executing Web artifact; never borrow Desktop or Git cwd."""
    if getattr(sys, "frozen", False):
        return build_identity()
    return dict(_cached_source(root.resolve()))
