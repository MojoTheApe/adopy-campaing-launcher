"""ACL-3674: ports and start limit of the real-Windows-users acceptance. No task or account is made."""
import socket
import subprocess

import pytest

from tests import acl1309_ports as ports
from tests.acl2063_task_control import TaskControlError, run_task_control

NETSH = """
Protocol tcp Dynamic Port Range
---------------------------------
Start Port      : {start}
Number of Ports : 16384
"""


@pytest.mark.parametrize("start", [49152, 10000, 1100])
def test_ports_are_distinct_and_below_the_reported_range(start):
    chosen = ports.free_ports_below_dynamic_range(5, netsh_output=NETSH.format(start=start), usable=lambda p: True)
    assert len(set(chosen)) == 5 and all(1024 <= p < start for p in chosen)


def test_a_refused_port_is_replaced():
    refused = []

    def usable(port):
        if len(refused) < 3:
            refused.append(port)
            return False
        return True

    chosen = ports.free_ports_below_dynamic_range(5, netsh_output=NETSH.format(start=49152), usable=usable)
    assert len(chosen) == 5 and not set(chosen) & set(refused)


def test_no_room_or_unreadable_range_fails_loudly():
    with pytest.raises(AssertionError, match="fewer than 5"):
        ports.free_ports_below_dynamic_range(5, netsh_output=NETSH.format(start=1026), usable=lambda p: True)
    with pytest.raises(AssertionError, match="cannot read"):
        ports.dynamic_range_start("no numbers here")


def test_a_taken_port_is_not_usable():
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        assert not ports.can_bind(taken.getsockname()[1])


@pytest.mark.parametrize("operation, limit", [("create", 30), ("start", 90), ("status", 30), ("cleanup", 30)])
def test_only_start_has_the_longer_limit_and_is_run_once(monkeypatch, operation, limit):
    calls = []

    def run(command, **kwargs):
        calls.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(command, kwargs["timeout"], stderr=(
            b"ACL2063_TASK_PHASE:powershell.begin 1.4\nACL2063_TASK_PHASE:run.begin 3.0\n"
            b"ACL2063_TASK_PHASE:run.end not-a-number\n"))

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(TaskControlError) as caught:
        run_task_control("script", {"operation": operation})
    assert calls == [limit]
    assert str(caught.value) == (f"Controlled task {operation} timed out after {limit} seconds; phase=run.end; "
                                 "elapsed: powershell.begin@1.4s run.begin@3.0s")
