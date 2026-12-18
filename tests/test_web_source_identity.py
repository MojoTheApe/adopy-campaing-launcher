import json
from pathlib import Path
import subprocess

import pytest

from scripts.acl_web_export import export
from src import web_source_identity as identity


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


@pytest.fixture()
def released_tree(tmp_path):
    checkout = tmp_path / "source"
    checkout.mkdir()
    git(checkout, "init", "-q")
    git(checkout, "config", "user.name", "Synthetic Tester")
    git(checkout, "config", "user.email", "tester@example.invalid")
    git(checkout, "config", "core.autocrlf", "false")
    (checkout / "serve.py").write_bytes(b"print('fixture')\n")
    (checkout / "data").mkdir()
    (checkout / "data" / "example.bin").write_bytes(b"\x00\xff\r\n")
    (checkout / "data.txt").write_bytes(b"prefix tests tree ordering\n")
    git(checkout, "add", ".")
    git(checkout, "commit", "-qm", "Synthetic export")
    return checkout, git(checkout, "rev-parse", "HEAD"), git(checkout, "rev-parse", "HEAD^{tree}")


def test_export_verifies_actual_commit_tree_and_rejects_changed_file(tmp_path, released_tree):
    checkout, sha, tree = released_tree
    output = tmp_path / "export"
    result = export(checkout, sha, output)
    assert result == {"sha": sha, "short": sha[:12], "tag": f"source-{sha}", "tree": tree}
    assert identity.verify_export(output) == result
    (output / "data" / "example.bin").write_bytes(b"changed")
    with pytest.raises(ValueError, match="file differs"):
        identity.verify_export(output)


def test_missing_file_and_override_commit_are_rejected(tmp_path, released_tree):
    checkout, sha, _ = released_tree
    output = tmp_path / "export"
    export(checkout, sha, output)
    proof = output / identity.PROOF_FILE
    document = json.loads(proof.read_text())
    document["files"] = [row for row in document["files"] if row[0] != "serve.py"]
    proof.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="commit tree"):
        identity.verify_export(output)
    document["sha"] = "0" * 40
    proof.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="source commit"):
        identity.verify_export(output)


def test_export_cannot_overwrite_an_existing_install(tmp_path, released_tree):
    checkout, sha, _ = released_tree
    output = tmp_path / "existing"
    output.mkdir()
    marker = output / "keep.txt"
    marker.write_text("synthetic existing file")
    with pytest.raises(FileExistsError):
        export(checkout, sha, output)
    assert marker.read_text() == "synthetic existing file"


def test_proof_cannot_escape_export_root(tmp_path, released_tree):
    checkout, sha, _ = released_tree
    output = tmp_path / "export"
    export(checkout, sha, output)
    proof = output / identity.PROOF_FILE
    document = json.loads(proof.read_text())
    document["files"][0][0] = "../unrelated"
    proof.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported export path"):
        identity.verify_export(output)
