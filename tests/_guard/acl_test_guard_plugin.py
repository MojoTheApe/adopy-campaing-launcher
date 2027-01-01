"""ACL-3650: the pytest side of ``acl_test_guard``: a refused production address fails the test that asked."""
from __future__ import annotations

import pytest

import acl_test_guard as guard

guard.install()
guard.own_log()
_from_workers: list[str] = []  # xdist controller: refusals its workers found after their last test


def _fail_if_refused() -> None:
    refused = guard.take_refusals()
    if refused:
        pytest.fail("A test must not reach production:\n" + "\n".join(refused), pytrace=False)


@pytest.fixture(autouse=True)
def _no_production_address():
    _fail_if_refused()  # collection or a wider fixture, before this test
    yield
    _fail_if_refused()  # also when the code under test swallowed the error


@pytest.hookimpl(optionalhook=True)  # an xdist hook; xdist may be absent
def pytest_testnodedown(node, error):
    _from_workers.extend(getattr(node, "workeroutput", {}).get("acl_refused", []))


def pytest_sessionfinish(session):
    refused = guard.take_refusals()  # after the last test: session fixtures, threads, child processes
    output = getattr(session.config, "workeroutput", None)
    if output is not None:  # an xdist worker: its exit status is ignored, the controller has to report
        output["acl_refused"] = refused
        return
    refused += _from_workers
    _from_workers.clear()
    if refused:
        print("\nA test must not reach production:\n" + "\n".join(refused))
        session.exitstatus = 1
