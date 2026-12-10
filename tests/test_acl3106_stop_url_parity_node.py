"""ACL-3106: the page script reads a lock address exactly like `graph.classify_stop_url` (one table, run in Node).

The real helper JS runs in Node with a fake `location` and `document` per row (skip when Node is absent, as
tests/test_acl1756_page_helper_node.py does). Synthetic addresses only; no network.
"""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import pytest

from src.fb_api import token_capture as tc
from src.fb_api.graph import classify_stop_url
from tests.test_acl3106_false_checkpoint import ADVISORY, LOCK


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3106 tests must not reach the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


# Every row of the Python table (with a host: a page always has one), plus rows the two readings used to differ on.
EXTRA = [
    ("www.facebook.com", "/settings/two_factor_x/", ""),
    ("www.facebook.com", "/groups/x/checkpoint/", ""),
    ("www.facebook.com", "/two_step/x", ""),
    ("www.facebook.com", "/login.php", "login"),
    ("www.facebook.com", "/recover/x", "login"),
    ("accountscenter.facebook.com", "/hacked-protection/start", ""),
]
PARITY = [(h, p, w) for h, p, w in LOCK + ADVISORY + EXTRA]

# ACL-3106 Q4: a password field (`pass`: none | plain | dialog) on an Ads Manager page vs any other page.
PASSWORD = [
    ("adsmanager.facebook.com", "/adsmanager/manage/campaigns", "dialog", "ads_manager"),
    ("adsmanager.facebook.com", "/adsmanager/manage/campaigns", "plain", "login"),
    ("www.facebook.com", "/", "plain", "login"),
    ("www.facebook.com", "/", "dialog", "login"),        # a dialog is exempt on Ads Manager only
    ("www.facebook.com", "/adsmanager/manage/campaigns", "dialog", "login"),   # ...on its own host only
    ("adsmanager.facebook.com", "/adsmanager/manage/campaigns", "noclosest", "login"),
    ("www.facebook.com", "/login/", "none", "login"),
]

_HARNESS = r"""
const ROWS = __ROWS__;
const out = [];
for (const r of ROWS) {
  const loc = { href: 'https://' + r.hostname + r.pathname, hostname: r.hostname, pathname: r.pathname };
  const field = r.pass === 'none' ? null : r.pass === 'noclosest' ? {}
    : { closest: (sel) => (sel === '[role="dialog"]' && r.pass === 'dialog') ? {} : null };
  const doc = { readyState: 'complete', scripts: [], documentElement: { innerHTML: '' },
                querySelector: (sel) => sel === 'input[name="pass"]' ? field : null };
  const perf = { getEntriesByType: () => [] };
  const G = {};
  const fn = new Function('globalThis','location','document','performance','fetch','URL','URLSearchParams', HELPER);
  fn(G, loc, doc, perf, async () => { throw new Error('no fetch in this test'); }, URL, URLSearchParams);
  out.push(G[NAME].state().kind);
}
process.stdout.write(JSON.stringify(out));
"""


def _node() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    return node


@lru_cache(maxsize=1)
def _kinds(rows: tuple) -> tuple:
    name = "__acl_parity"
    src = (_HARNESS.replace("__ROWS__", json.dumps([{"hostname": h, "pathname": p, "pass": pw} for h, p, pw in rows]))
           .replace("NAME", json.dumps(name)).replace("HELPER", json.dumps(tc.helper_source(name))))
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as fh:
        fh.write(src)
        script = fh.name
    try:
        done = subprocess.run([_node(), script], capture_output=True, encoding="utf-8", timeout=60)
    finally:
        Path(script).unlink(missing_ok=True)
    assert done.returncode == 0, done.stderr[-2000:]
    return tuple(json.loads(done.stdout))


ALL_ROWS = tuple([(h, p, "none") for h, p, _ in PARITY] + [(h, p, pw) for h, p, pw, _ in PASSWORD]
                 + [("www.facebook.com", "/foo/login/", "none")])


def _kind_of(row: tuple) -> str:
    return _kinds(ALL_ROWS)[ALL_ROWS.index(row)]


def _python_as_page(want: str, host: str, path: str) -> set[str]:
    return {want} if want else {"other", "ads_manager"}


@pytest.mark.parametrize("host, path, want", PARITY)
def test_the_page_script_reads_every_address_like_python(host, path, want):
    assert classify_stop_url(path, host) == want                     # the table is Python's own answer
    assert _kind_of((host, path, "none")) in _python_as_page(want, host, path)


@pytest.mark.parametrize("host, path, pw, want", PASSWORD)
def test_a_password_dialog_on_ads_manager_is_not_a_logout(host, path, pw, want):
    assert _kind_of((host, path, pw)) == want


@pytest.mark.xfail(strict=True, reason="pre-existing: the page script reads /login anywhere in the path, Python only "
                                       "at the start; login semantics are out of ACL-3106 scope")
def test_known_login_difference_outside_the_first_segment():
    assert _kind_of(("www.facebook.com", "/foo/login/", "none")) in _python_as_page(
        classify_stop_url("/foo/login/", "www.facebook.com"), "", "")


def test_the_page_script_takes_the_lock_table_from_python():
    from src.fb_api.graph import LOCK_FIRST_SEGMENTS, LOCK_HOSTS

    src = tc.helper_source("n")
    assert f"const LOCK_HOSTS = {json.dumps(list(LOCK_HOSTS))};" in src
    assert f"const LOCK_FIRST = {json.dumps(list(LOCK_FIRST_SEGMENTS))};" in src
    assert "__LOCK_HOSTS__" not in src and "__LOCK_FIRST__" not in src
