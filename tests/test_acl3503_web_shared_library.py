"""Web can use the same shared library as the Desktop app. Synthetic identities and keys, no network."""
import json

import pytest

from src.analysis_agent import ad_text_registry as texts, connection_settings, targeting_registry as targets
from src.analysis_agent import team_library as tl
from src.fb_ads_rpa import enrich_draft  # noqa: F401  (subscribes the registries)


@pytest.fixture
def server(tmp_path, monkeypatch):
    remote, made = tl.MemoryBackend(), []
    remote.files["targets.json"] = (json.dumps({"version": 1, "deleted": {}, "targets": {
        "Day": {"name": "Day", "interests": "Day trading"}}}), "s1")
    remote.files["ad_texts.json"] = (json.dumps(tl.empty("ad_texts")), "s1")
    monkeypatch.setattr(tl, "_backend_override", None)
    monkeypatch.setattr(tl, "_status", {})
    monkeypatch.setattr(tl, "GitHubBackend", lambda *a: made.append(a) or remote)
    monkeypatch.setenv("ACL_LIBRARY_TOKEN", "workspace-value")
    monkeypatch.setenv("ACL_LIBRARY_REPO", "fixture/workspace")
    shared = tmp_path / "shared"
    shared.mkdir()
    env = shared / ".env"
    env.write_text("ACL_LIBRARY_TOKEN=server-value\n", encoding="utf-8")
    monkeypatch.setenv("ACL_SHARED_ENV", str(env))

    def user(name):
        local = tmp_path / name
        local.mkdir(exist_ok=True)
        monkeypatch.setenv("ACL_CONFIG_DIR", str(local))
        monkeypatch.setenv("ACL_WEB_USER", name + "@example.invalid")

    user("first")
    (shared / "team-library.enabled").write_text("github-v1", encoding="utf-8")
    return type("Server", (), {"remote": remote, "made": made, "env": env, "shared": shared, "user": staticmethod(user)})


def test_desktop_records_are_visible_and_usable_in_a_build(server):
    assert targets.pull(force=True)["ok"]
    assert [t.name for t in targets.all_targets()] == ["Day"]
    assert targets.resolve_interests("Day") == "Day trading"
    assert connection_settings.check_library()["ok"]


def test_the_key_and_repository_come_from_the_server_file_only(server):
    tl.fetch("targets")
    assert set(server.made) == {(tl.DEFAULT_REPO, "server-value", tl.DEFAULT_BRANCH)}


def test_an_edit_reaches_the_shared_library_and_the_next_user(server):
    targets.pull(force=True)
    targets.add("Night", "Night trading")
    texts.add("Copy", "Headline", "Body")
    assert "Night" in json.loads(server.remote.files["targets.json"][0])["targets"]
    assert all("example.invalid" not in message for message in server.remote.commits)
    server.user("second")
    targets.pull(force=True)
    texts.pull(force=True)
    assert targets.lookup("Night").interests == "Night trading"
    assert texts.lookup("Copy").body == "Body"
    targets.remove("Night")
    assert "Night" in tl.fetch("targets")["deleted"]


@pytest.mark.parametrize("content", ["ACL_LIBRARY_TOKEN=dpapi:v1:broken\n"])
def test_a_broken_server_key_is_an_error_and_nothing_is_saved_locally(server, content):
    server.env.write_text(content, encoding="utf-8")
    assert tl.configured()
    state = targets.pull(force=True)
    assert state["connected"] and not state["ok"] and "key on the Web server" in state["error"]
    with pytest.raises(targets.TargetingError, match="Nothing was saved"):
        targets.add("Night", "Night trading")
    assert targets.all_targets() == [] and not server.made
    assert not connection_settings.check_library()["ok"]


def test_web_author_is_never_the_windows_user_of_the_server(server, monkeypatch):
    from src.web import buyer
    monkeypatch.setattr(buyer, "get_selected_cm", lambda: "")
    monkeypatch.setenv("USERNAME", "server-operator")
    assert tl.author() == "first"
    monkeypatch.setattr(buyer, "get_selected_cm", lambda: "Selected")
    assert tl.author() == "first", "a lead who looks at a buyer signs with the own name"


REPO, FIRST, SECOND = "Fixture/library", "first_" + "a" * 24, "second_" + "b" * 24


@pytest.fixture
def hub(server, monkeypatch):
    """No key in the server file: the workspace asks the Hub with the employee's own key."""
    from src.web import user_accounts as ua
    server.env.write_text("", encoding="utf-8")
    state = type("Hub", (), {"asked": [], "answer": (200, {}, {"repo": REPO, "token": FIRST}), "rejects": set()})()

    def http(method, url, headers, body):
        state.asked.append((method, url, headers["Authorization"]))
        if isinstance(state.answer, Exception):
            raise state.answer
        return state.answer

    class GitHub:
        def __init__(self, repo, token, branch):
            server.made.append((repo, token, branch))
            self.token = token

        def _do(self, name, *args):
            if self.token in state.rejects:
                raise tl.GitHubBackend._fail(self, 401, b"{}", "read")
            return getattr(server.remote, name)(*args)

        get = lambda self, *a: self._do("get", *a)  # noqa: E731
        put = lambda self, *a: self._do("put", *a)  # noqa: E731
        _fail = _REAL_FAIL

    from src.analysis_agent import web_team_library
    monkeypatch.setattr(web_team_library, "_access", {})
    monkeypatch.setattr(tl, "GitHubBackend", GitHub)
    monkeypatch.setattr(ua, "_urllib_http", http)
    monkeypatch.setattr(ua, "load_key", lambda: "employee-key")
    monkeypatch.setenv("ACL_HUB_URL", "https://hub.example.invalid")
    return state


_REAL_FAIL = tl.GitHubBackend._fail


def test_the_key_comes_from_the_hub_once_and_stays_in_memory(server, hub, tmp_path):
    assert tl.configured() and not hub.asked, "showing a page must not call the Hub"
    assert targets.pull(force=True)["ok"]
    targets.add("Night", "Night trading")
    assert hub.asked == [("GET", "https://hub.example.invalid/v1/library-access", "Bearer employee-key")]
    assert set(server.made) == {(REPO, FIRST, tl.DEFAULT_BRANCH)}
    assert "Night" in json.loads(server.remote.files["targets.json"][0])["targets"]
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and FIRST.encode() in p.read_bytes()]


def test_a_replaced_key_is_picked_up_without_a_restart(server, hub):
    tl.fetch("targets")
    hub.rejects.add(FIRST)
    hub.answer = (200, {}, {"repo": REPO, "token": SECOND})
    targets.add("Night", "Night trading")
    assert "Night" in json.loads(server.remote.files["targets.json"][0])["targets"]
    assert len(hub.asked) == 2


@pytest.mark.parametrize("answer", [None, OSError("down")])
def test_a_refused_key_is_reported_when_the_hub_has_no_other(server, hub, answer):
    tl.fetch("targets")
    hub.rejects.add(FIRST)
    hub.answer = answer or hub.answer
    with pytest.raises(tl.LibraryError, match="expired") as err:
        tl.fetch("targets")
    assert FIRST not in str(err.value) and len(hub.asked) == 2


@pytest.mark.parametrize("answer, text", [
    ((401, {}, {"error": "unauthorized"}), "Reload the page"),
    ((403, {}, {"error": "forbidden"}), "does not allow"),
    ((503, {}, {"error": "not configured"}), "not set in ACL Hub"),
    ((200, {}, {"repo": "bad repo", "token": FIRST}), "unusable"),
    ((200, {}, {"repo": REPO, "token": "bad\r\nvalue"}), "unusable"),
    ((502, {}, None), "unusable"),
    (OSError("address and employee-key"), "unreachable"),
])
def test_without_a_key_from_the_hub_nothing_is_saved_and_the_next_try_works(server, hub, answer, text):
    good, hub.answer = hub.answer, answer
    state = targets.pull(force=True)
    assert state["connected"] and not state["ok"] and text in state["error"]
    assert "employee-key" not in state["error"] and FIRST not in state["error"]
    with pytest.raises(targets.TargetingError, match="Nothing was saved"):
        targets.add("Night", "Night trading")
    assert targets.all_targets() == [] and not server.made
    hub.answer = good
    assert targets.pull(force=True)["ok"]


def test_one_employee_never_uses_the_key_given_to_another(server, hub):
    tl.fetch("targets")
    server.user("second")
    hub.answer = (403, {}, {"error": "forbidden"})
    with pytest.raises(tl.LibraryError, match="does not allow"):
        tl.fetch("targets")
