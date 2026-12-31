"""ACL-3650: the suite reads none of this machine's settings and cannot reach the production Hub.

Nothing here sends a request: the refusals come from the guard's audit hook, raised before any name is looked up.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import acl_test_guard as guard
import acl_test_guard_plugin as plugin
from config import paths

ROOT = Path(__file__).resolve().parents[1]
HUB_HOST = "acl-hub.acl-hub.workers.dev"
EVENT_LOG_HOST = "acl-event-log.example.workers.dev"


def _protected() -> list[str]:
    return json.loads(os.environ[guard.PROTECTED_ENV])


def _hidden(path) -> bool:
    norm = os.path.normcase(os.path.abspath(path))
    return any(norm == p or norm.startswith(p + os.sep) for p in _protected())


def _run(code: str, **env) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**os.environ, **env},
                          capture_output=True, text=True, timeout=120)


def test_the_machine_folder_and_checkout_secrets_are_protected(monkeypatch):
    monkeypatch.delenv("ACL_CONFIG_DIR")  # even the default folder is the sandbox's
    if os.name == "nt":  # linux-ok: elsewhere the default folder is the protected one
        assert not _hidden(paths.get_local_config_dir())
    assert _hidden(Path.home() / ".config" / "acl" / ".env")
    assert _hidden(ROOT / ".env") and _hidden(ROOT / "config" / "token_accounts.json")
    for env_file in (paths.get_env_files() if os.name == "nt" else []):  # linux-ok: same reason
        assert not _hidden(env_file)
    for name in (".env", "config/token_accounts.json"):
        with pytest.raises(FileNotFoundError, match="hidden from tests"):
            open(ROOT / name, encoding="utf-8")


def test_the_addresses_point_at_a_closed_local_port():
    assert os.environ["ACL_HUB_URL"] == os.environ["ACL_EVENT_LOG_URL"] == guard.SINK


def test_the_app_in_a_child_process_reads_neither_the_machine_env_nor_its_tokens(tmp_path):
    """A planted "machine" stands for the real one, so the proof also works where there is none (CI)."""
    (tmp_path / ".env").write_text("MULTILOGIN_AUTOMATION_TOKEN_B=planted-token\n", encoding="utf-8")
    (tmp_path / "token_accounts.json").write_text('{"planted": "account"}', encoding="utf-8")
    out = _run(
        "import os\n"
        "import src.web.app\n"
        "from config import paths\n"
        "paths.load_env()\n"
        "print('MULTILOGIN_AUTOMATION_TOKEN_B' in os.environ)\n"
        "try:\n"
        "    open(paths.get_google_oauth_token_path()).read(); print('read')\n"
        "except FileNotFoundError:\n"
        "    print('hidden')\n",
        ACL_CONFIG_DIR=str(tmp_path),
        **{guard.PROTECTED_ENV: json.dumps([*_protected(), os.path.normcase(str(tmp_path))])})
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.split()[-2:] == ["False", "hidden"]


@pytest.mark.parametrize("event, args, host", [
    ("socket.getaddrinfo", (HUB_HOST, 443, 0, 0, 0), HUB_HOST),
    ("urllib.Request", (f"https://{EVENT_LOG_HOST}/api", None, {}, "POST"), EVENT_LOG_HOST),
    ("socket.connect", (None, (HUB_HOST, 443)), HUB_HOST),
])
def test_a_production_address_is_refused_and_named(event, args, host):
    with pytest.raises(guard.ProductionAddressRefused, match=host):
        sys.audit(event, *args)
    refused = guard.take_refusals()  # taken here, so this test itself does not fail
    assert len(refused) == 1 and host in refused[0] and "test_a_production_address" in refused[0]


def test_a_child_process_is_refused_even_without_the_test_address():
    env = {k: v for k, v in os.environ.items() if k not in ("ACL_HUB_URL", "ACL_EVENT_LOG_URL")}
    out = subprocess.run(
        [sys.executable, "-c", "import socket\ntry:\n    socket.create_connection(('guard-proof.invalid.workers.dev',"
                               " 443), 1)\nexcept OSError as exc:\n    print(type(exc).__name__)\n"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "ProductionAddressRefused", out.stderr[-2000:]
    refused = guard.take_refusals()
    assert len(refused) == 1 and "guard-proof.invalid.workers.dev" in refused[0]


def test_a_refusal_the_code_swallowed_still_fails_the_test(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_swallows.py").write_text(
        "import socket\n"
        "def test_swallows():\n"
        "    try:\n"
        f"        socket.getaddrinfo('{HUB_HOST}', 443)\n"
        "    except OSError:\n"
        "        pass\n", encoding="utf-8")
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "acl_test_guard_plugin", "-p",
                          "no:cacheprovider", "-c", "pytest.ini", "test_swallows.py"],
                         cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert out.returncode == 1, out.stdout + out.stderr
    assert "A test must not reach production" in out.stdout and HUB_HOST in out.stdout


def test_the_guard_works_while_a_test_patches_the_file_functions_and_clears_the_environment(monkeypatch):
    def patched(*args, **kwargs):
        raise AssertionError("the guard must not call a function a test can patch")

    with monkeypatch.context() as patch:
        for target, name in ((Path, "read_text"), (Path, "open"), (Path, "unlink"), (os, "open"), (os, "read"),
                             (os, "unlink"), (os.path, "abspath"), (os.path, "normcase")):
            patch.setattr(target, name, patched)
        patch.setattr("builtins.open", patched)
        patch.delenv(guard.LOG_ENV)
        with pytest.raises(guard.ProductionAddressRefused):
            sys.audit("socket.getaddrinfo", HUB_HOST, 443, 0, 0, 0)
        refused = guard.take_refusals()
    assert len(refused) == 1 and HUB_HOST in refused[0]


def test_under_xdist_a_refusal_after_a_workers_last_test_fails_the_run(monkeypatch, capsys):
    """xdist ignores a worker's exit status: the worker hands the names over, the controller fails and prints."""
    worker = SimpleNamespace(config=SimpleNamespace(workeroutput={}), exitstatus=0)
    monkeypatch.setattr(plugin, "_from_workers", [])
    monkeypatch.setattr(guard, "take_refusals", lambda: [f"refused {HUB_HOST}"])
    plugin.pytest_sessionfinish(worker)
    plugin.pytest_testnodedown(SimpleNamespace(workeroutput=worker.config.workeroutput), None)
    monkeypatch.setattr(guard, "take_refusals", lambda: [])
    controller = SimpleNamespace(config=SimpleNamespace(), exitstatus=0)
    plugin.pytest_sessionfinish(controller)
    assert controller.exitstatus == 1 and HUB_HOST in capsys.readouterr().out
