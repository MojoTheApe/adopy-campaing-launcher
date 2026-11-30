"""ACL-2979: the start-turn and memory waits wake by event, the 2 s tick stays only as a safety net.

Fakes only: no Meta, no Multilogin. Real threads for the wake-up latency, a fake Condition for the clock test.
"""
import threading
import time

from src.fb_api import warm
from tests.test_acl1812_warm_sessions import Rig


def _real_clock(reg):
    reg._sleep = time.sleep
    reg._mono = time.monotonic


def test_next_profile_starts_within_half_a_second_of_mark_ready(tmp_path):
    reg = Rig(tmp_path).reg
    _real_clock(reg)
    other, mine = "p" + "1" * 6, "p" + "2" * 6
    reg._starting[other] = time.monotonic()
    done = {}

    def run():
        done["ok"] = reg._wait_start_turn(mine, lambda: False, None)
        done["at"] = time.monotonic()

    th = threading.Thread(target=run)
    th.start()
    time.sleep(0.3)                      # the waiter is asleep in the wait now
    t_ready = time.monotonic()
    reg.mark_ready(other)
    th.join(5)
    assert done.get("ok") is True
    assert done["at"] - t_ready < 0.5, done["at"] - t_ready


def test_forget_wakes_the_start_turn_too(tmp_path):
    reg = Rig(tmp_path).reg
    _real_clock(reg)
    other, mine = "p" + "3" * 6, "p" + "4" * 6
    reg._starting[other] = time.monotonic()
    done = {}

    def run():
        done["ok"] = reg._wait_start_turn(mine, lambda: False, None)
        done["at"] = time.monotonic()

    th = threading.Thread(target=run)
    th.start()
    time.sleep(0.3)
    t0 = time.monotonic()
    reg._forget(other, stopped=False)
    th.join(5)
    assert done.get("ok") is True and done["at"] - t0 < 0.5


def test_event_before_the_sleep_is_not_lost(tmp_path):
    reg = Rig(tmp_path).reg
    _real_clock(reg)
    mark = reg._wake_mark()
    reg._wake_up()                       # the event lands between the check and the sleep
    t0 = time.monotonic()
    reg._idle(mark)
    assert time.monotonic() - t0 < 0.5


class _FakeCond:
    """Stands in for the Condition: every wait is a 'wakeup' that moves the fake clock by its timeout."""

    def __init__(self, clock):
        self.clock, self.waits = clock, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def wait(self, timeout=None):
        self.waits.append(timeout)
        self.clock[0] += timeout

    def notify_all(self):
        pass


def test_no_busy_loop_and_cancellation_checked_every_two_seconds(tmp_path):
    reg = Rig(tmp_path).reg
    reg._sleep = time.sleep              # the event path
    clock = [1000.0]
    reg._mono = lambda: clock[0]
    cond = _FakeCond(clock)
    reg._wake = cond
    other = "p" + "5" * 6
    reg._starting[other] = clock[0]
    checks = []

    def cancelled():
        checks.append(clock[0])
        return clock[0] >= 1020.0

    assert reg._wait_start_turn("p" + "6" * 6, cancelled, None) is False
    assert set(cond.waits) == {2.0}                  # never a shorter (spinning) wait, never longer
    assert len(cond.waits) <= 11                     # 20 s / 2 s: no busy loop
    gaps = [b - a for a, b in zip(checks, checks[1:])]
    assert gaps and max(gaps) <= 2.0                 # cancellation looked at least every 2 s


def test_memory_wait_wakes_by_event(tmp_path):
    from tests.test_acl2283_requeue_under_load import _mem
    level = [95]
    rig = Rig(tmp_path, reg_memory=lambda: _mem(level[0]))
    reg = rig.reg
    _real_clock(reg)
    done = {}

    def run():
        with warm.job_wait(lambda: False, lambda v: None):
            done["r"] = reg._wait_for_memory(lambda: False)
            done["at"] = time.monotonic()

    th = threading.Thread(target=run)
    th.start()
    time.sleep(0.3)
    level[0] = 10                                     # memory freed; the release path wakes the wait
    t0 = time.monotonic()
    reg._wake_up()
    th.join(5)
    assert done.get("r") == "" and done["at"] - t0 < 0.5
