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


def test_raw_object_export_ignores_checkout_line_ending_conversion(tmp_path, released_tree):
    checkout, _, _ = released_tree
    (checkout / ".gitattributes").write_bytes(b"*.ps1 text eol=crlf\n")
    (checkout / "demo.ps1").write_bytes(b"Write-Output synthetic\n")  # linux-ok: PowerShell filename and content are synthetic Git blob bytes, never executed
    git(checkout, "add", ".")
    git(checkout, "commit", "-qm", "Export conversion fixture")
    sha = git(checkout, "rev-parse", "HEAD")
    output = tmp_path / "export"
    export(checkout, sha, output)
    assert (output / "demo.ps1").read_bytes() == b"Write-Output synthetic\n"  # linux-ok: PowerShell filename and content are synthetic Git blob bytes, never executed
    assert identity.verify_export(output)["sha"] == sha


@pytest.mark.parametrize("name", [
    "NUL.py", "src/CON.txt", "AUX", "COM1.bin", "LPT9.py", "COM¹.txt",
    "src/bad:name.py", "src/question?.py", "src/pipe|.py", "src/\\alternate.py",
    "src/leading\x02control.py", "src/dot.", "src/trailing ", "../escape", "a/" * 65 + "z",
])
def test_invalid_windows_paths_are_rejected_as_strings(name):
    with pytest.raises(ValueError, match="Unsupported export path"):
        identity.path_parts(name)


def test_unlisted_code_and_bytecode_invalidate_the_proof(tmp_path, released_tree):
    checkout, sha, _ = released_tree
    output = tmp_path / "export"
    export(checkout, sha, output)
    (output / "shadow.py").write_text("synthetic")
    with pytest.raises(ValueError, match="Unexpected export artifact"):
        identity.verify_export(output)
    (output / "shadow.py").unlink()
    (output / "__pycache__").mkdir()
    (output / "__pycache__" / "serve.cpython-312.pyc").write_bytes(b"synthetic")
    with pytest.raises(ValueError, match="Unexpected export artifact"):
        identity.verify_export(output)


def test_separate_virtual_environment_is_not_source_identity(tmp_path, released_tree):
    checkout, sha, _ = released_tree
    output = tmp_path / "export"
    export(checkout, sha, output)
    environment = output / ".venv"
    environment.mkdir()
    (environment / "separate-environment-fixture").write_text("synthetic")
    assert identity.verify_export(output)["sha"] == sha


def test_running_web_identity_uses_verified_export_not_desktop_git(tmp_path, released_tree, monkeypatch):
    import sys
    import serve_gateway
    from src.web import acl_update

    checkout, sha, _ = released_tree
    output = tmp_path / "export"
    export(checkout, sha, output)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(serve_gateway, "_root", output)
    monkeypatch.setattr(acl_update, "_ROOT", output)
    monkeypatch.setenv("ACL_WEB_USER", "buyer@example.invalid")
    monkeypatch.setattr(acl_update, "_installed", {"sha": "a" * 40, "tag": "desktop-test"})
    assert serve_gateway._version() == acl_update.installed()["tag"] == f"source-{sha}"


@pytest.mark.parametrize("state", ["verified", "missing", "modified"])
def test_web_zip_home_identity(tmp_path, released_tree, monkeypatch, state):
    from zipfile import ZipFile

    from scripts.acl_web_export import export_zip
    from src.web import acl_update
    from src.web.app import templates

    checkout, sha, _ = released_tree
    archive = tmp_path / "web.zip"
    assert export_zip(checkout, sha, archive)["sha"] == sha
    with pytest.raises(FileExistsError):
        export_zip(checkout, sha, archive)
    root = tmp_path / sha
    with ZipFile(archive) as bundle:
        bundle.extractall(root)
    if state == "missing":
        (root / identity.PROOF_FILE).unlink()
    elif state == "modified":
        (root / "serve.py").write_bytes(b"changed")

    monkeypatch.setenv("ACL_WEB_USER", "buyer@example.invalid")
    monkeypatch.setattr(acl_update, "_ROOT", root)
    badge = acl_update.release_badge()
    assert badge == {"channel": "web"}
    source = (Path(__file__).parents[1] / "src/web/templates/report.html").read_text(encoding="utf-8")
    start = source.index("{%- set rel = installed_release or {} %}")
    end = source.index("</dl>", start)
    html = templates.env.from_string(source[start:end]).render(
        installed_release=acl_update.installed(), release_badge=badge, report={"date": "2026-12-22"},
        web_role=lambda request: "admin", request=None)
    # ACL-3526: Web has no Version row; an Admin reads it in the "Last updated" tooltip.
    assert 'id="acl-version"' not in html and "acl-release-gap" not in html
    assert "unknown build" not in html
    if state == "verified":
        assert f"Version: source-{sha}" in html
    else:
        assert "Version: Unverified Web build" in html and sha[:12] not in html
