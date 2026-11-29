"""ACL-2974: все адреса списка запущенных профилей отказали в соединении — «Multilogin не запущен»."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.fb_ads_rpa import profile_proxy_gate as gate
from src.fb_api import mlx_session
from src.fb_api import profile as prof

PID = "11111111-2222-3333-4444-555555555555"


class _Resp:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


def _launcher():
    cfg = SimpleNamespace(launcher_base_v2="http://l/api/v2", launcher_base_v1="http://l/api/v1")
    return SimpleNamespace(config=cfg, _headers=lambda: {})


@pytest.fixture
def get(monkeypatch):
    prof._RUNNING_ENDPOINT.clear()
    box = SimpleNamespace(calls=[], default=None, answers={})

    def fake(url, headers=None, timeout=None):
        box.calls.append(url)
        r = box.answers.get(url, box.default)
        if isinstance(r, BaseException):
            raise r
        return r

    import requests
    monkeypatch.setattr(requests, "get", fake)
    yield box
    prof._RUNNING_ENDPOINT.clear()


def _refused():
    import requests
    return requests.exceptions.ConnectionError(ConnectionRefusedError(10061, "actively refused"))


def test_refused_everywhere_is_unreachable(get):
    get.default = _refused()
    assert prof.running_state(_launcher(), PID) == ("unreachable", None)
    assert len(get.calls) == 3


def test_reset_everywhere_is_unreachable(get):
    import requests
    get.default = requests.exceptions.ConnectionError(ConnectionResetError(10054, "reset"))
    assert prof.running_state(_launcher(), PID)[0] == "unreachable"


def test_timeout_is_not_unreachable(get):
    import requests
    get.default = requests.exceptions.ReadTimeout("read timed out")
    assert prof.running_state(_launcher(), PID)[0] == "unknown"
    get.default = requests.exceptions.ConnectTimeout("connect timed out")
    assert prof.running_state(_launcher(), PID)[0] == "unknown"


def test_http_status_is_not_unreachable(get):
    get.default = _Resp(500, {})
    assert prof.running_state(_launcher(), PID)[0] == "unknown"


def test_one_endpoint_not_refused_is_not_unreachable(get):
    get.answers["http://l/api/v2/profile/running"] = _refused()
    get.answers["http://l/api/v1/profile/running"] = _Resp(503, {})
    get.answers["http://l/api/v2/profiles/running"] = _refused()
    assert prof.running_state(_launcher(), PID)[0] == "unknown"


class _Boom:
    def start_profile(self, *a, **k):
        raise AssertionError("start must not be called")


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(gate, "ensure_profile_has_proxy", lambda *a, **k: None)
    from src.fb_api import launch, stop_log
    monkeypatch.setattr(stop_log, "wait_or_refusal", lambda *a, **k: "")
    monkeypatch.setattr(launch, "_record", lambda *a, **k: None)
    events = []
    import src.acl_event_log as log
    monkeypatch.setattr(log, "emit", lambda t, p=None, **kw: events.append((t, p, kw)))
    return events


def test_open_stops_with_mlx_not_running_and_starts_nothing(world, monkeypatch):
    monkeypatch.setattr(prof, "running_state", lambda l, p: ("unreachable", None))
    slept = []
    with mlx_session.scope(account="Doc1"):
        with pytest.raises(prof.ProfileError) as ei:
            prof.open_profile(PID, "F1", "B", launcher_factory=lambda i: _Boom(),
                              local_probe=lambda pid: ("none", None), sleep=slept.append)
    assert ei.value.code == "mlx_not_running"
    assert str(ei.value) == ("Multilogin is not running on this computer. Start the Multilogin app, "
                             "then press Open profile again. Nothing was started.")
    assert slept == []
    assert len(world) == 1 and world[0][1]["outcome"] == "mlx_not_running"


def test_open_not_running_does_not_latch_the_batch(world, monkeypatch):
    monkeypatch.setattr(prof, "running_state", lambda l, p: ("unreachable", None))
    with mlx_session.scope(account="Doc1", batch="b-2974"):
        with pytest.raises(prof.ProfileError):
            prof.open_profile(PID, "F1", "B", launcher_factory=lambda i: _Boom(),
                              local_probe=lambda pid: ("none", None), sleep=lambda s: None)
        assert mlx_session.refusal("b-2974", "B", "Doc2") is None


def test_warm_open_keeps_the_code_not_start_failed():
    """Кнопка Open profile: ProfileError из open_profile -> код остаётся `mlx_not_running`."""
    import inspect

    from src.fb_api import warm
    src = inspect.getsource(warm)
    # путь `except ProfileError` отдаёт её код как есть (а не `start_failed`)
    assert "code = getattr(exc, \"code\", \"\") or \"profile_error\"" in src
    assert "_result(False, msg, code)" in src


def test_auto_warm_chip_maps_mlx_not_running():
    from src.web import warm_api
    assert warm_api._WARM_CODES["mlx_not_running"] == "mlx_not_running"
    assert "not running" in warm_api.REFUSAL_TEXT["mlx_not_running"]
