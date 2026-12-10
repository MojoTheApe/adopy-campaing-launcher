"""ACL-3167: a test never inherits the Rules trigger subscriptions of an earlier app start.

The dashboard startup (`app._warm_on_startup`) calls `rules_runtime.install()` when the
API backend is on. That subscribes the real rules engine to every saved inventory
snapshot and every new workbook, process-wide, and nothing unsubscribes it. A later
test in the same xdist worker that saves a snapshot (`ci.put_result`) then queued a real
evaluation into its own store: on Linux CI the ACL-1822 rules page showed
"statistics are not available" instead of the seeded suggestion, and `[data-apply]`
never rendered.
"""
from __future__ import annotations

import socket
from types import SimpleNamespace

import pytest

from src.analysis_agent import campaign_inventory as ci
from src.web import cache, rules_runtime


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3167 tests must not reach the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


class FakeEngine:
    def __init__(self):
        self.calls = []

    def enqueue(self, trigger, key):
        self.calls.append((trigger, key))


@pytest.fixture(scope="module", autouse=True)
def _an_earlier_app_start_left_its_subscriptions():
    """What an earlier test's dashboard startup leaves behind, restored after this module."""
    saved = (list(ci._RESULT_LISTENERS), list(cache._BUILD_LISTENERS), rules_runtime._INSTALLED)
    rules_runtime._INSTALLED = False
    rules_runtime.install()
    assert rules_runtime._on_snapshot in ci._RESULT_LISTENERS
    yield
    ci._RESULT_LISTENERS[:] = saved[0]
    cache._BUILD_LISTENERS[:] = saved[1]
    rules_runtime._INSTALLED = saved[2]


@pytest.fixture
def engine(monkeypatch):
    fake = FakeEngine()
    monkeypatch.setattr(rules_runtime, "_ENGINE", fake)
    return fake


def test_each_test_starts_without_rules_subscriptions():
    assert rules_runtime._on_snapshot not in ci._RESULT_LISTENERS
    assert rules_runtime._on_workbook not in cache._BUILD_LISTENERS
    assert rules_runtime._INSTALLED is False


def test_a_saved_snapshot_queues_no_rules_evaluation(engine):
    ci._notify_result(SimpleNamespace(account="Acc"))  # noqa: SLF001
    cache._notify_new_source(("bi", "r1"))  # noqa: SLF001
    assert engine.calls == []


def test_install_inside_a_test_still_wires_both_triggers(engine):
    rules_runtime.install()
    ci._notify_result(SimpleNamespace(account="Acc"))  # noqa: SLF001
    cache._notify_new_source(("bi", "r2"))  # noqa: SLF001
    assert engine.calls == [("snapshot", "Acc"), ("workbook", "('bi', 'r2')")]
