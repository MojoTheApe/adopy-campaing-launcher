"""ACL-2974: все адреса списка запущенных профилей отказали в соединении — «Multilogin не запущен»."""
from __future__ import annotations

import time
import uuid
from types import SimpleNamespace

import pytest

from src.fb_ads_rpa import profile_proxy_gate as gate
from src.fb_api import mlx_session
from src.fb_api import profile as prof
from tests.test_acl1812_warm_sessions import _three_minute_cooldown, rig  # noqa: F401 - fixtures

PID = str(uuid.uuid4())   # built at run time: no id literals in the source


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
    assert len(get.calls) == 1      # one host:port - the first refusal is enough


def test_reset_everywhere_is_unreachable(get):
    import requests
    get.default = requests.exceptions.ConnectionError(ConnectionResetError(10054, "reset"))
    assert prof.running_state(_launcher(), PID)[0] == "unreachable"
    assert len(get.calls) == 3


def test_reset_on_the_first_then_an_answer_is_not_unreachable(get):
    import requests
    get.answers["http://l/api/v2/profile/running"] = requests.exceptions.ConnectionError(
        ConnectionResetError(10054, "reset"))
    get.answers["http://l/api/v1/profile/running"] = _Resp(200, {"data": []})
    assert prof.running_state(_launcher(), PID) == ("not_running", None)


def test_timeout_is_not_unreachable(get):
    import requests
    get.default = requests.exceptions.ReadTimeout("read timed out")
    assert prof.running_state(_launcher(), PID)[0] == "unknown"
    get.default = requests.exceptions.ConnectTimeout("connect timed out")
    assert prof.running_state(_launcher(), PID)[0] == "unknown"


def test_http_status_is_not_unreachable(get):
    get.default = _Resp(500, {})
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
    # importing the app elsewhere loads this computer's own settings, with a Multilogin token that may have expired
    monkeypatch.delenv("MULTILOGIN_AUTOMATION_TOKEN_B", raising=False)
    monkeypatch.setattr(prof, "running_state", lambda l, p: ("unreachable", None))
    with mlx_session.scope(account="Doc1", batch="b-2974"):
        with pytest.raises(prof.ProfileError):
            prof.open_profile(PID, "F1", "B", launcher_factory=lambda i: _Boom(),
                              local_probe=lambda pid: ("none", None), sleep=lambda s: None)
        assert mlx_session.refusal("b-2974", "B", "Doc2") is None


SENTENCE = ("Multilogin is not running on this computer. Start the Multilogin app, "
            "then press Open profile again. Nothing was started.")


def _not_running():
    return prof.ProfileError(SENTENCE, code="mlx_not_running")


def test_aborted_connection_is_not_counted_as_not_running(get):
    import requests
    get.default = requests.exceptions.ConnectionError(ConnectionAbortedError(10053, "aborted"))
    assert prof.running_state(_launcher(), PID)[0] == "unknown"
    assert len(get.calls) == 3


def test_first_refusal_returns_at_once_under_three_seconds(monkeypatch):
    """Every refused connect costs ~2 s on Windows: only the first endpoint may be tried."""
    prof._RUNNING_ENDPOINT.clear()
    calls = []

    def slow_refuse(url, headers=None, timeout=None):
        calls.append(url)
        time.sleep(0.4)             # stands for the slow refused connect
        raise _refused()

    import requests
    monkeypatch.setattr(requests, "get", slow_refuse)
    began = time.monotonic()
    assert prof.running_state(_launcher(), PID) == ("unreachable", None)
    assert time.monotonic() - began < 3 and len(calls) == 1


def test_other_failure_on_the_first_endpoint_still_tries_the_next(get):
    get.answers["http://l/api/v2/profile/running"] = RuntimeError("boom")
    get.answers["http://l/api/v1/profile/running"] = _Resp(200, {"data": []})
    assert prof.running_state(_launcher(), PID) == ("not_running", None)


# --- the code reaches each path as it is, other accounts are untouched ---------------------

def test_warm_open_shows_the_code_and_sentence_on_that_account_only(rig):
    from tests.test_acl1812_warm_sessions import entry
    rig.start_error = _not_running()
    res = rig.reg.open_one("Acc", entry())
    assert res["ok"] is False and res["code"] == "mlx_not_running" and res["message"] == SENTENCE
    other = rig.reg.open_one("Other", entry(pid=str(uuid.uuid4()), label="Other"))
    assert other["code"] == "mlx_not_running"        # its own open asked MLX itself; nothing was latched
    assert rig.started == []


def test_auto_warm_chip_gets_the_code_and_its_text(monkeypatch):
    from src.fb_api import connection, warm
    from src.web import warm_api

    def prepare(reg, entry, label):
        raise warm.WarmError(SENTENCE, "mlx_not_running")

    monkeypatch.setattr(connection, "prepare_existing", prepare)
    code, started, _n = warm_api._start_quietly("Doc1", SimpleNamespace(), PID, SimpleNamespace(), {})
    assert code == "mlx_not_running" and started is False
    assert warm_api._WARM_CODES.get("mlx_not_running") == code
    assert warm_api.REFUSAL_TEXT[code] == "Multilogin is not running on this computer"


def _entry():
    return SimpleNamespace(ad_account_id="act_12345678", profile_id=PID, folder_id="", multilogin_instance="A")


def test_read_path_gives_the_code_not_start_failed(monkeypatch):
    from src.analysis_agent import account_spend_api as api
    from src.fb_api import connection
    monkeypatch.setattr(api._as, "_entry_for", lambda a: _entry())
    monkeypatch.setattr("src.analysis_agent.account_refresh_machine.verify_binding", lambda *a, **k: None)
    monkeypatch.setattr(connection, "prepare_existing", lambda *a, **k: False)

    def gated(entry, account, held):
        raise _not_running()

    monkeypatch.setattr(api, "_open_gated", gated)
    with pytest.raises(api.ApiReadError) as ei:
        with api._open_session("Doc1"):
            pass
    assert ei.value.code == "mlx_not_running" and str(ei.value) == SENTENCE


def test_publish_path_gives_the_code_not_start_failed(monkeypatch):
    from src.web import publish_api
    monkeypatch.setattr(publish_api, "_resolve_entry", lambda label: _entry())
    monkeypatch.setattr(publish_api.ApiPublisher, "_open_warm", lambda self, label, pid: False)
    monkeypatch.setattr(publish_api, "_cooldown", lambda label: (0.0, ""))

    def opener(*a, **k):
        raise _not_running()

    monkeypatch.setattr(publish_api, "_open_profile", opener)
    pub = publish_api.ApiPublisher(dry_run=True)
    with pytest.raises(publish_api.ApiPublishError) as ei:
        pub.open("Doc1")
    assert ei.value.code == "mlx_not_running" and SENTENCE in str(ei.value)
