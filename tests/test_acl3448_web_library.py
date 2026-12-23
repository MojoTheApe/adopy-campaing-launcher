"""ACL-3448: isolated server libraries, synthetic identities, no network."""
import asyncio

import pytest

from src.analysis_agent import ad_text_registry as texts, targeting_registry as targets
from src.analysis_agent import connection_settings, team_library as tl, team_library_connect as connect
from src.web import user_accounts


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(tl, "_backend_override", None)
    monkeypatch.setattr(tl, "_status", {})
    monkeypatch.setattr(tl, "GitHubBackend", lambda *a: pytest.fail("Desktop fallback"))
    monkeypatch.setenv("ACL_LIBRARY_TOKEN", "synthetic-desktop-value")
    monkeypatch.setenv("ACL_LIBRARY_REPO", "fixture/desktop")

    def select(root="staging", user="first"):
        shared = tmp_path / root / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        env = shared / ".env"
        env.touch()
        local = shared.parent / user
        local.mkdir(exist_ok=True)
        monkeypatch.setenv("ACL_CONFIG_DIR", str(local))
        monkeypatch.setenv("ACL_WEB_USER", user + "@example.invalid")
        monkeypatch.setenv("ACL_SHARED_ENV", str(env))
        return shared

    return select


def enable(shared):
    (shared / "team-library.enabled").write_text("local-v1", encoding="utf-8")


def test_managed_web_does_not_use_or_request_desktop_credentials(workspace):
    # Import before setting Web identity so the process-wide Desktop test app stays unguarded.
    from src.web import app
    shared = workspace()
    assert not tl.configured() and tl.backend() is None
    assert connect.state() == {"connected": False, "repo": "", "managed": True}
    assert not connection_settings.check_library()["configured"]
    user_accounts._ensure_library(lambda *a: pytest.fail("Hub credential request"), "fixture")
    assert not (shared / "team-library.sqlite3").exists()
    assert asyncio.run(app.api_team_library_connect(None)).status_code == 403
    assert asyncio.run(app.api_team_library_disconnect()).status_code == 403


def test_named_users_share_edits_in_one_root_only(workspace):
    enable(workspace())
    assert connection_settings.check_library()["ok"]
    targets.add("Fixture", "Fixture interest")
    texts.add("Copy", "Headline", "Body")
    workspace(user="second")
    targets.pull(force=True)
    texts.pull(force=True)
    assert targets.lookup("Fixture").interests == "Fixture interest"
    assert texts.lookup("Copy").body == "Body"
    targets.remove("Fixture")
    workspace()
    assert "Fixture" in tl.fetch("targets")["deleted"]
    targets.restore("Fixture")
    enable(workspace("separate"))
    assert tl.fetch("targets") == tl.empty("targets")
    assert tl.fetch("ad_texts") == tl.empty("ad_texts")
    workspace()
    assert "Fixture" in tl.fetch("targets")["targets"]


def test_stale_writer_rejected_and_storage_failure_is_generic(workspace):
    shared = workspace()
    enable(shared)
    first = tl.backend()
    path = "targets.json"
    old = first.get(path)
    workspace(user="second")
    second = tl.backend()
    assert second.put(path, old.text, old.sha, "fixture") == "1"
    with pytest.raises(tl.Conflict):
        first.put(path, old.text, old.sha, "stale")
    assert first.get(path).sha == "1"
    blocked = workspace("blocked")
    enable(blocked)
    (blocked / "team-library.sqlite3").mkdir()
    with pytest.raises(tl.LibraryError) as error:
        tl.fetch("targets")
    assert str(blocked) not in str(error.value)
    assert not connection_settings.check_library()["ok"]
    with pytest.raises(tl.LibraryError):
        first.get(path)
