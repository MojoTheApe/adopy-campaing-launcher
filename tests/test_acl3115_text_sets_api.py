"""ACL-3115: `/api/ad-text-sets` — list and save Type text sets. No network: MemoryBackend or no token."""
from __future__ import annotations

import asyncio
import socket

import pytest
from fastapi.testclient import TestClient

from src.analysis_agent import ad_text_registry as ar
from src.analysis_agent import ad_text_sets as sets
from src.analysis_agent import team_library as tl
from src.web import app as web


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3115 tests must not reach the network")

    real_connect = socket.socket.connect

    def loopback_only(self, address, *a):
        # The event loop's own socketpair (Windows) connects to 127.0.0.1; nothing else may.
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return real_connect(self, address, *a)
        raise AssertionError("ACL-3115 tests must not reach the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture(autouse=True)
def machine(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "selected_cm.txt").write_text("Synthetic buyer", encoding="utf-8")
    monkeypatch.setenv("ACL_CONFIG_DIR", str(cfg))
    for name in ("ACL_LIBRARY_REPO", "ACL_LIBRARY_TOKEN", "ACL_LIBRARY_BRANCH"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(tl, "_status", {})
    tl.use_backend(None)
    yield cfg
    tl.use_backend(None)


@pytest.fixture
def client():
    return TestClient(web.app, base_url="http://127.0.0.1")


@pytest.fixture
def team():
    backend = tl.MemoryBackend()
    for kind, (path, _) in tl.FILES.items():
        if kind != "ad_text_sets":
            backend.files[path] = (tl._dump(tl.empty(kind)), f"seed-{kind}")
    tl.use_backend(backend)
    return backend


SET = {"action": "add", "name": "Promo", "bodies": ["Body 1", "Body 2"], "headlines": ["Head"], "descriptions": []}


def test_get_lists_sets_with_scope_and_library_status_locally(client):
    sets.add("Zeta", ["z"], [], [])
    sets.add("alpha", ["a"], ["h"], ["d"])
    r = client.get("/api/ad-text-sets")
    body = r.json()
    assert r.status_code == 200 and body["ok"] is True and body["scope"] == "local"
    assert [s["name"] for s in body["sets"]] == ["alpha", "Zeta"]
    assert body["sets"][0] == {"name": "alpha", "bodies": ["a"], "headlines": ["h"], "descriptions": ["d"],
                               "added_by": "Synthetic buyer", "added_at": body["sets"][0]["added_at"]}
    assert body["library"]["connected"] is False


def test_get_lists_sets_with_scope_and_library_status_in_the_team(client, team):
    sets.add("Promo", ["b"], [], [])
    body = client.get("/api/ad-text-sets").json()
    assert body["scope"] == "team" and body["library"]["ok"] is True
    assert [s["name"] for s in body["sets"]] == ["Promo"]


class Flaky(tl.MemoryBackend):
    down = False

    def get(self, path):
        if self.down:
            raise tl.LibraryError("GitHub is unreachable: timed out. Try again when the connection is restored.")
        return super().get(path)


def test_get_when_github_is_down_answers_from_the_local_copy_with_the_error(client):
    backend = Flaky()
    tl.use_backend(backend)
    sets.add("Promo", ["b"], [], [])
    backend.down = True
    r = client.get("/api/ad-text-sets")
    body = r.json()
    assert r.status_code == 200 and body["ok"] is True
    assert body["library"]["ok"] is False and "unreachable" in body["library"]["error"]
    assert body["library"]["synced_at"]
    assert [s["name"] for s in body["sets"]] == ["Promo"]


def test_get_with_a_damaged_local_file_is_503_with_text(client, machine):
    (machine / "ad_text_sets.json").write_text("{broken", encoding="utf-8")
    r = client.get("/api/ad-text-sets")
    assert r.status_code == 503 and r.json()["ok"] is False and "could not be read" in r.json()["error"]
    assert client.get("/api/ad-copy").status_code == 200


def test_a_failed_sets_route_does_not_break_ad_copy_or_ad_texts(client, monkeypatch):
    ar.add("Text", "Head", "Body")

    def boom():
        raise RuntimeError("secret internals")

    monkeypatch.setattr(sets, "list_sets", boom)
    r = client.get("/api/ad-text-sets")
    assert r.status_code == 500 and r.json() == {"ok": False, "error": "Could not load the text sets. Try again."}
    copy = client.get("/api/ad-copy")
    assert copy.status_code == 200 and [x["ad_title"] for x in copy.json()["rows"]] == ["Text"]
    texts = client.get("/api/ad-texts")
    assert texts.status_code == 200 and [x["name"] for x in texts.json()["texts"]] == ["Text"]


def test_post_add_local_and_team_scopes(client, team):
    tl.use_backend(None)
    r = client.post("/api/ad-text-sets", json=SET)
    assert r.status_code == 200 and r.json()["scope"] == "local" and r.json()["already"] is False
    assert r.json()["set"]["bodies"] == ["Body 1", "Body 2"]
    tl.use_backend(team)
    r = client.post("/api/ad-text-sets", json={**SET, "name": "Other", "bodies": ["Other"]})
    assert r.status_code == 200 and r.json()["scope"] == "team"
    assert "Other" in tl._parse("ad_text_sets", team.get("ad_text_sets.json"))["sets"]


def test_post_add_twice_is_already(client):
    client.post("/api/ad-text-sets", json=SET)
    r = client.post("/api/ad-text-sets", json=SET)
    assert r.status_code == 200 and r.json()["already"] is True and r.json()["set"]["name"] == "Promo"


def test_post_validation_error_is_400_with_the_reason(client):
    r = client.post("/api/ad-text-sets", json={**SET, "bodies": [], "headlines": []})
    assert r.status_code == 400 and r.json()["ok"] is False
    assert r.json()["error"].startswith("Type a primary text or a headline first")
    client.post("/api/ad-text-sets", json=SET)
    r = client.post("/api/ad-text-sets", json={**SET, "name": "Copy"})
    assert r.status_code == 400 and r.json()["error"] == "This set already exists as “Promo”."


@pytest.mark.parametrize("payload", [
    [], "text", {"action": "add"}, {**SET, "action": "update"}, {**SET, "name": 5},
    {**SET, "bodies": "Body"}, {**SET, "headlines": [1]}, {**SET, "descriptions": None},
])
def test_post_bad_body_shape_is_400(client, payload):
    r = client.post("/api/ad-text-sets", json=payload)
    assert r.status_code == 400 and r.json()["ok"] is False
    assert r.json()["error"] == "Expected an object with a name and three lists of text"
    assert sets.list_sets() == []


def test_post_invalid_json_is_400(client):
    r = client.post("/api/ad-text-sets", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json()["ok"] is False


def test_post_unexpected_error_is_500_without_internals(client, monkeypatch, caplog):
    def boom(*a):
        raise RuntimeError("secret internals ghp_TOKENVALUE")

    monkeypatch.setattr(sets, "add", boom)
    r = client.post("/api/ad-text-sets", json=SET)
    assert r.status_code == 500 and r.json() == {"ok": False, "error": "Could not save the text set. Try again."}
    assert "secret" not in r.text
    assert "Body 1" not in caplog.text


@pytest.mark.parametrize("action, fn, text", [
    ("delete", "remove", "Could not remove the text set. It is still in the library."),
    ("restore", "restore", "Could not restore the text set. It is still removed."),
])
def test_unexpected_remove_or_restore_error_does_not_talk_about_saving(client, monkeypatch, action, fn, text):
    def boom(*a):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(sets, fn, boom)
    r = client.post("/api/ad-text-sets", json={"action": action, "name": "Promo"})
    assert r.status_code == 500 and r.json() == {"ok": False, "error": text}


def test_post_delete_and_restore(client):
    client.post("/api/ad-text-sets", json=SET)
    r = client.post("/api/ad-text-sets", json={"action": "delete", "name": "Promo"})
    assert r.status_code == 200 and r.json()["removed"] == "Promo" and r.json()["scope"] == "local"
    assert client.get("/api/ad-text-sets").json()["sets"] == []
    r = client.post("/api/ad-text-sets", json={"action": "restore", "name": "Promo"})
    assert r.status_code == 200 and r.json()["set"]["name"] == "Promo"
    r = client.post("/api/ad-text-sets", json={"action": "delete", "name": "Nope"})
    assert r.status_code == 400 and "no text set “Nope”" in r.json()["error"]


def test_routes_do_not_take_the_lock_on_the_event_loop(client, monkeypatch):
    """The file lock and GitHub are reached only in worker threads, never on the event loop."""
    seen = []

    def on_loop():
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    real_add, real_list = sets.add, sets.list_sets
    monkeypatch.setattr(sets, "add", lambda *a: (seen.append(on_loop()), real_add(*a))[1])
    monkeypatch.setattr(sets, "list_sets", lambda: (seen.append(on_loop()), real_list())[1])
    monkeypatch.setattr(sets, "pull", lambda **kw: (seen.append(on_loop()), tl.status("ad_text_sets"))[1])
    assert client.post("/api/ad-text-sets", json=SET).status_code == 200
    assert client.get("/api/ad-text-sets").status_code == 200
    assert seen and not any(seen)

