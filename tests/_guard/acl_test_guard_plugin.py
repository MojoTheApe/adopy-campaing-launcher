"""ACL-3650: the pytest side of ``acl_test_guard``: a refused production address fails the test that asked."""
from __future__ import annotations

import pytest

import acl_test_guard as guard

guard.install()
guard.own_log()


def _fail_if_refused() -> None:
    refused = guard.take_refusals()
    if refused:
        pytest.fail("A test must not reach production:\n" + "\n".join(refused), pytrace=False)


@pytest.fixture(autouse=True)
def _no_production_address():
    _fail_if_refused()  # collection or a wider fixture, before this test
    yield
    _fail_if_refused()  # also when the code under test swallowed the error


def pytest_sessionfinish(session):
    refused = guard.take_refusals()  # after the last test: session fixtures, threads, child processes
    if refused:
        print("\nA test must not reach production:\n" + "\n".join(refused))
        session.exitstatus = 1
