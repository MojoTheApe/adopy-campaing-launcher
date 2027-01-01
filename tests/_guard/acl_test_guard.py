"""ACL-3650: tests never read this machine's own settings and never reach the production Hub.

``install()`` runs from the root ``conftest.py`` for pytest and from the ``sitecustomize.py`` next to this file
for every Python process a test starts (the folder is put on PYTHONPATH). Standard library only.

* The first process moves the settings folder to a throwaway sandbox, drops tokens it inherited and points the
  Hub and event log addresses at a closed local port. A test that needs its own values sets them itself.
* Every process gets an audit hook: the machine's own settings folders and files look absent, and a
  connection to a production address raises at once and is written to the refusal log, which fails the test.

Not covered: requests or httpx sent through a proxy (only the proxy's name is seen), traffic of Chromium, node
and other non-Python programs, Python started with -I, -E or without PYTHONPATH, and packaging/windows/tests
(unittest, run only for a release).

Tests patch ``open``, ``Path`` and ``os`` functions, and the guard runs while those patches are still in place:
whatever it does after ``install()`` uses the functions captured here at import.
"""
from __future__ import annotations

import atexit
import errno
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

_open, _read, _write, _close, _unlink = os.open, os.read, os.write, os.close, os.unlink
_abspath, _normcase, _fsdecode = os.path.abspath, os.path.normcase, os.fsdecode

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SINK = "http://127.0.0.1:9"
#: The Hub and the event log are Cloudflare Workers.
PRODUCTION_SUFFIX = "workers.dev"
PROTECTED_ENV = "ACL_TEST_GUARD_PROTECTED"
LOG_ENV = "ACL_TEST_GUARD_LOG"
SANDBOX_ENV = "ACL_TEST_GUARD_SANDBOX"
_MACHINE_PREFIXES = ("ACL_HUB_", "ACL_EVENT_LOG_", "ACL_LIBRARY_", "ACL_LIMITED_QA_", "ACM_", "BI_MYSQL_",
                     "JIRA_", "META_", "MULTILOGIN_", "GSHEET_", "TG_")
_MACHINE_NAMES = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "SENTRY_AUTH_TOKEN",
                  "GOOGLE_CREDENTIALS_JSON", "ACL_CONFIG_DIR")
_CHECKOUT_FILES = (".env", "config/ad_account_map.csv", "config/google_credentials.json",
                   "config/oauth_client.json", "config/token_accounts.json")
_installed = False
_log = ""  # this process's refusal log; kept here because a test may clear the environment


class ProductionAddressRefused(OSError):
    """A test tried to reach the production Hub or event log."""


def _norm(path) -> str:
    return _normcase(_abspath(_fsdecode(path)))


def _machine_paths() -> list[str]:
    """This machine's settings folders and files, computed before anything is moved."""
    home = Path.home()
    folders = [home / "Library" / "Application Support" / "ACL", home / ".config" / "acl"]
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        base = Path(local)
        parts = base.parts
        if "Packages" in parts:  # a packaged app sees a virtual AppData\Local: protect the real one too
            base = Path(*parts[:parts.index("Packages")])
        folders += [Path(local) / "ACL", base / "ACL", *base.glob("Packages/*/LocalCache/Local/ACL")]
    if os.environ.get("ACL_CONFIG_DIR", "").strip():
        folders.append(Path(os.environ["ACL_CONFIG_DIR"].strip()))
    return sorted({_norm(p) for p in [*folders, *(ROOT / name for name in _CHECKOUT_FILES)]})


def _move_machine_settings() -> None:
    os.environ[PROTECTED_ENV] = json.dumps(_machine_paths())
    sandbox = Path(tempfile.mkdtemp(prefix="acl-test-machine-"))
    os.environ[SANDBOX_ENV] = str(sandbox)
    atexit.register(shutil.rmtree, str(sandbox), True)
    for name in list(os.environ):
        if name.upper().startswith(_MACHINE_PREFIXES) or name.upper() in _MACHINE_NAMES:
            del os.environ[name]
    config = sandbox / "config"
    config.mkdir()
    (config / ".env").write_text("", encoding="utf-8")  # present, so the checkout .env is never a fallback
    os.environ["ACL_CONFIG_DIR"] = str(config)
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.join(local, "ms-playwright"))
        os.environ["LOCALAPPDATA"] = str(sandbox / "local")
        os.makedirs(os.environ["LOCALAPPDATA"])
    os.environ["ACL_HUB_URL"] = SINK
    os.environ["ACL_EVENT_LOG_URL"] = SINK
    os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [str(HERE), os.environ.get("PYTHONPATH")]))


def _refuse(host: str) -> None:
    who = os.environ.get("PYTEST_CURRENT_TEST") or " ".join(sys.argv[:2])
    message = f"refused a connection to the production address {host} (test: {who})"
    try:
        log = _open(_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            _write(log, (message + "\n").encode("utf-8", "replace"))
        finally:
            _close(log)
    except OSError:
        pass
    raise ProductionAddressRefused(message)


def _is_production(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    host = str(host or "").rstrip(".").lower()
    return host == PRODUCTION_SUFFIX or host.endswith("." + PRODUCTION_SUFFIX)


def _audit_hook(protected: tuple[str, ...]):
    inside = tuple(p + os.sep for p in protected)
    exact = frozenset(protected)

    def hook(event: str, args: tuple) -> None:
        if event == "open":
            if isinstance(args[0], (str, bytes, os.PathLike)):
                path = _norm(args[0])
                if path in exact or path.startswith(inside):
                    raise FileNotFoundError(errno.ENOENT, "this machine's own settings are hidden from tests",
                                            _fsdecode(args[0]))
        elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
            if _is_production(args[0]):
                _refuse(str(args[0]))
        elif event == "socket.connect":  # connect((name, port)) resolves the name without the events above
            if isinstance(args[1], tuple) and args[1] and _is_production(args[1][0]):
                _refuse(str(args[1][0]))
        elif event == "urllib.Request":  # seen even when a proxy would resolve the name
            host = urlsplit(args[0]).hostname
            if _is_production(host):
                _refuse(host)

    return hook


def install() -> None:
    global _installed, _log
    if _installed:
        return
    _installed = True
    if not os.environ.get(PROTECTED_ENV):
        _move_machine_settings()
    _log = os.environ.get(LOG_ENV, "")
    sys.addaudithook(_audit_hook(tuple(json.loads(os.environ[PROTECTED_ENV]))))


def own_log() -> None:
    """A pytest process (each xdist worker too) keeps its own refusal log; its children write to it."""
    global _log
    _log = os.environ[LOG_ENV] = os.path.join(os.environ[SANDBOX_ENV], f"refused-{os.getpid()}.log")


def take_refusals() -> list[str]:
    """The refusals recorded since the last call."""
    try:
        log = _open(_log, os.O_RDONLY)
        try:
            data = b""
            while chunk := _read(log, 65536):
                data += chunk
        finally:
            _close(log)
        _unlink(_log)
    except OSError:
        return []
    return data.decode("utf-8", "replace").splitlines()
