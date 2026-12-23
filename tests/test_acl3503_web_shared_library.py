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


@pytest.mark.parametrize("content", ["", "ACL_LIBRARY_TOKEN=\n", "ACL_LIBRARY_TOKEN=dpapi:v1:broken\n"])
def test_a_missing_key_is_an_error_and_nothing_is_saved_locally(server, content):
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
