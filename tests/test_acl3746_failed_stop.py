"""ACL-3746: a stop Multilogin did not carry out does not make the dashboard forget that it opened the window.

The registry and the stop journal of the server, with the listener between them; Multilogin and processes are doubles."""
from __future__ import annotations

import pytest

from tests.test_acl3739_close_read_profile import _chip, _close, _in_thread, _kept, _read, world  # noqa: F401


def opened_by_a_read(rig, warmed=False):
    rig.reg._stops.on_stop(rig.reg.forget_stopped)          # как в warm.registry()
    assert _in_thread(lambda: _read(rig, "Acc1")) == "ok"
    if warmed:                                              # окно уже взято в реестр тёплым действием
        rig.reg.register(rig.pid1, account="Acc1", port=9222, dashboard_started=False)
    assert _chip(rig)["closable"] is True


def stop_fails(rig, how, then=None):
    def close(entry, label):
        rig.hand = then
        if how == "error":
            raise RuntimeError("MLX 500")
        return "still_running"

    works = rig.reg._close_window
    rig.reg.set_closer(close)
    answer = _close(rig)
    rig.reg.set_closer(works)
    return answer


@pytest.mark.parametrize("warmed", [False, True])
@pytest.mark.parametrize("how", ["error", "still_running"])
def test_close_can_be_pressed_again_after_a_failed_stop(world, how, warmed):  # noqa: F811
    rig = world
    opened_by_a_read(rig, warmed)
    answer = stop_fails(rig, how)
    assert answer["ok"] is False and answer["code"] == "stop_failed", answer
    assert _chip(rig)["closable"] is True and len(_kept(rig)) == 1
    assert _close(rig)["code"] == "closed" and rig.closed == ["Acc1"] and _kept(rig) == []


@pytest.mark.parametrize("warmed", [False, True])
@pytest.mark.parametrize("then", [("none", None), ("no_port", None), ("port", 9555)])
def test_a_window_that_is_gone_or_not_the_same_is_forgotten(world, then, warmed):  # noqa: F811
    rig = world
    opened_by_a_read(rig, warmed)
    stop_fails(rig, "error", then)
    rig.hand = ("port", 9222)                # даже тот же порт после этого — уже не наше окно
    assert _chip(rig)["closable"] is False
    assert _close(rig)["code"] == "not_ours" and rig.closed == []
