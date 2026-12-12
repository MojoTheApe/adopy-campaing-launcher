"""ACL-3115: saved text sets in the team library (kind `ad_text_sets`).

A set is the primary texts, headlines and descriptions typed in Type mode, under one name.
All tests use MemoryBackend or no token at all: no GitHub, no hub, no network.
"""
from __future__ import annotations

import json
import socket

import pytest

from src.analysis_agent import ad_text_registry as ar
from src.analysis_agent import ad_text_sets as sets
from src.analysis_agent import targeting_registry as tr
from src.analysis_agent import team_library as tl
from src.analysis_agent import team_library_connect as tlc
from src.analysis_agent import team_library_seed as seed
from src.fb_api import form_templates as ft

TOKEN = "ghp_" + "SETS" * 4 + "1234567890abcdef"   # synthetic, never a real token


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3115 tests must not reach the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture(autouse=True)
def machine(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "selected_cm.txt").write_text("Synthetic buyer", encoding="utf-8")
    monkeypatch.setenv("ACL_CONFIG_DIR", str(cfg))
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    from config import paths, token_vault

    monkeypatch.setattr(paths, "get_machine_env_path", lambda: str(env_file))
    monkeypatch.setattr(token_vault, "available", lambda: True)
    monkeypatch.setattr(token_vault, "protect_bytes", lambda b: b"SEAL" + bytes(x ^ 0x5A for x in b))
    monkeypatch.setattr(token_vault, "unprotect_bytes", lambda b: bytes(x ^ 0x5A for x in b[4:]))
    for name in ("ACL_LIBRARY_REPO", "ACL_LIBRARY_TOKEN", "ACL_LIBRARY_BRANCH"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(tl, "_status", {})
    tl.use_backend(None)
    tlc._pending.clear()
    yield cfg
    tl.use_backend(None)
    tlc._pending.clear()


def seeded(backend):
    for kind, (path, _) in tl.FILES.items():
        if kind != "ad_text_sets":
            backend.files[path] = (tl._dump(tl.empty(kind)), f"seed-{kind}")
    return backend


@pytest.fixture
def team():
    backend = seeded(tl.MemoryBackend())
    tl.use_backend(backend)
    return backend


def remote_sets(backend) -> dict:
    return tl._parse("ad_text_sets", backend.get("ad_text_sets.json"))


# ── locally, without a token ────────────────────────────────────────────────
def test_add_and_list_a_set_locally(machine):
    s, already = sets.add("  Spring  promo ", ["Body  one", "", "Body two\n\nline"], ["Head 1", " "], ["Desc"])
    assert already is False and sets.scope() == "local"
    assert s["name"] == "Spring promo"
    assert s["bodies"] == ["Body one", "Body two\n\nline"] and s["headlines"] == ["Head 1"]
    assert s["descriptions"] == ["Desc"] and s["added_by"] == "Synthetic buyer" and s["added_at"]
    saved = json.loads((machine / "ad_text_sets.json").read_text(encoding="utf-8"))
    assert list(saved["sets"]) == ["Spring promo"]
    assert [x["name"] for x in sets.list_sets()] == ["Spring promo"]


def test_same_name_and_same_content_is_already_saved():
    sets.add("Promo", ["Body"], ["Head"], [])
    s, already = sets.add("promo ", ["body"], ["HEAD"], [])
    assert already is True and s["name"] == "Promo"
    assert len(sets.list_sets()) == 1


def test_other_name_same_content_is_refused_naming_the_existing_set():
    sets.add("Promo", ["Body"], ["Head"], [])
    with pytest.raises(sets.TextSetError, match="This set already exists as “Promo”"):
        sets.add("Other", ["Body"], ["Head"], [])


def test_same_name_other_content_is_refused():
    sets.add("Promo", ["Body"], ["Head"], [])
    with pytest.raises(sets.TextSetError, match="The name “Promo” is already taken by another set"):
        sets.add("Promo", ["Another body"], ["Head"], [])


@pytest.mark.parametrize("args, message", [
    (("N", ["b"] * 6, [], []), "at most 5 primary texts"),
    (("N", [], ["h"] * 6, []), "at most 5 headlines"),
    (("N", ["b"], [], ["d"] * 6), "at most 5 descriptions"),
    (("N", ["x" * 1025], [], []), "Primary text 1 is longer than 1024"),
    (("N", ["b"], ["ok", "x" * 256], []), "Headline 2 is longer than 255"),
    (("N", ["b"], [], ["x" * 256]), "Description 1 is longer than 255"),
    (("N", [], [], ["only a description"]), "Type a primary text or a headline first"),
    (("N", [" "], [""], []), "Type a primary text or a headline first"),
    (("Two\nlines", ["b"], [], []), "single line"),
    (("N", ["bad\x07char"], [], []), "control characters"),
    (("", ["b"], [], []), "needs a name"),
    (("N" * 101, ["b"], [], []), "100 characters"),
    (("N", "not a list", [], []), "lists of text"),
    (("N", [1], [], []), "lists of text"),
])
def test_limits_are_checked(args, message):
    with pytest.raises(sets.TextSetError, match=message):
        sets.add(*args)
    assert sets.list_sets() == []


def test_remove_and_restore():
    sets.add("Promo", ["Body"], ["Head"], [])
    sets.remove("Promo")
    assert sets.list_sets() == []
    raw = json.loads((sets._store()).read_text(encoding="utf-8"))
    assert raw["deleted"]["Promo"]["deleted_by"] == "Synthetic buyer"
    restored = sets.restore("Promo")
    assert restored["name"] == "Promo" and [x["name"] for x in sets.list_sets()] == ["Promo"]
    sets.remove("Promo")
    sets.add("Copy", ["Body"], ["Head"], [])     # the same texts saved again under another name
    with pytest.raises(sets.TextSetError, match="This set already exists as “Copy”"):
        sets.restore("Promo")
    assert [x["name"] for x in sets.list_sets()] == ["Copy"]


def test_add_a_set_whose_name_is_in_recently_deleted(team):
    sets.add("Promo", ["Body"], ["Head"], [])
    sets.remove("Promo")
    s, already = sets.add("promo", ["New body"], [], [])
    assert not already and s["name"] == "promo"
    data = remote_sets(team)
    assert list(data["sets"]) == ["promo"] and data["deleted"] == {}


def test_missing_and_unknown_names_are_reported():
    with pytest.raises(sets.TextSetError, match="no text set “Nope”"):
        sets.remove("Nope")
    with pytest.raises(sets.TextSetError, match="not in Recently deleted"):
        sets.restore("Nope")


def test_a_damaged_local_file_is_left_as_it_is(machine):
    (machine / "ad_text_sets.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(sets.TextSetError, match="could not be read"):
        sets.list_sets()
    with pytest.raises(sets.TextSetError, match="could not be read"):
        sets.add("Promo", ["Body"], [], [])
    assert (machine / "ad_text_sets.json").read_text(encoding="utf-8") == "{broken"


# ── the team library ───────────────────────────────────────────────────────
def test_add_to_the_team_library_writes_only_the_sets_file(team):
    ar.add("Text", "Head", "Body")
    tr.add("Invest", "Finance")
    before = {p: team.files[p] for p in ("ad_texts.json", "targets.json", "form_templates.json")}
    commits = len(team.commits)
    s, already = sets.add("Promo", ["Body"], ["Head"], ["Desc"])
    assert sets.scope() == "team" and not already
    assert len(team.commits) == commits + 1 and "Promo" in team.commits[-1]
    sets.remove("Promo")
    sets.restore("Promo")
    assert {p: team.files[p] for p in before} == before
    assert list(remote_sets(team)["sets"]) == ["Promo"]
    assert [x["name"] for x in sets.list_sets()] == ["Promo"]      # the local read copy follows


def test_same_set_twice_in_the_team_makes_no_second_commit(team):
    sets.add("Promo", ["Body"], ["Head"], [])
    commits = len(team.commits)
    _, already = sets.add("Promo", ["Body"], ["Head"], [])
    assert already is True and len(team.commits) == commits


def test_missing_remote_sets_file_is_an_empty_library(team):
    assert team.get("ad_text_sets.json").text is None
    assert sets.pull(force=True)["ok"] is True
    assert sets.list_sets() == []
    sets.add("Promo", ["Body"], [], [])
    assert list(remote_sets(team)["sets"]) == ["Promo"]


def test_a_damaged_local_file_is_kept_aside_before_the_team_copy_replaces_it(team, machine):
    (machine / "ad_text_sets.pre-team-library.json").write_text("{}", encoding="utf-8")   # an older backup
    (machine / "ad_text_sets.json").write_text("{broken", encoding="utf-8")
    team.files["ad_text_sets.json"] = (tl._dump({"version": 1, "sets": {}, "deleted": {}}), "s0")
    assert sets.pull(force=True)["ok"] is True
    kept = list(machine.glob("ad_text_sets.damaged-*.json"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{broken"
    assert sets.list_sets() == []
    sets.pull(force=True)                              # a readable file is not copied again
    assert len(list(machine.glob("ad_text_sets.damaged-*.json"))) == 1


BAD = {"version": 1, "sets": {"Bad": {"name": "Bad", "bodies": "not a list", "headlines": [], "descriptions": []}},
       "deleted": {}}


def test_team_snapshot_with_a_bad_set_is_rejected_and_nothing_is_dropped(team, machine):
    sets.add("Mine", ["Body"], [], [])
    local_before = (machine / "ad_text_sets.json").read_text(encoding="utf-8")
    good = {"name": "Good", "bodies": ["b"], "headlines": [], "descriptions": []}
    remote = json.dumps({**BAD, "sets": {**BAD["sets"], "Good": good}})
    team.files["ad_text_sets.json"] = (remote, "bad-sha")
    status = sets.pull(force=True)
    assert status["ok"] is False and "damaged" in status["error"]
    assert (machine / "ad_text_sets.json").read_text(encoding="utf-8") == local_before
    with pytest.raises(sets.TextSetError, match="damaged.*Nothing was saved"):
        sets.add("Other", ["Other body"], [], [])
    assert team.files["ad_text_sets.json"] == (remote, "bad-sha")


@pytest.mark.parametrize("bad", [
    {"Bad": {"name": "Other", "bodies": ["b"], "headlines": [], "descriptions": []}},
    {"Bad": {"name": "Bad", "bodies": [], "headlines": [], "descriptions": []}},
    {"Bad": {"name": "Bad", "bodies": ["b"] * 6, "headlines": [], "descriptions": []}},
    {"Bad": {"name": "Bad", "bodies": [5], "headlines": [], "descriptions": []}},
    {"Bad": "not a record"},
])
def test_each_bad_record_rejects_the_whole_snapshot(bad):
    with pytest.raises(ValueError):
        tl.validate("ad_text_sets", {"version": 1, "sets": bad, "deleted": {}})


def test_a_set_both_active_and_deleted_is_refused():
    rec = {"name": "A", "bodies": ["b"], "headlines": [], "descriptions": []}
    with pytest.raises(ValueError, match="both active and deleted"):
        tl.validate("ad_text_sets", {"version": 1, "sets": {"A": rec},
                                     "deleted": {"A": {"data": rec, "deleted_by": "x", "deleted_at": "y"}}})


def test_a_bad_sets_file_does_not_affect_other_kinds(team):
    ar.add("Text", "Head", "Body")
    tr.add("Invest", "Finance")
    team.files["ad_text_sets.json"] = (json.dumps(BAD), "bad-sha")
    assert ar.pull(force=True)["ok"] is True
    assert tr.pull(force=True)["ok"] is True
    assert ft.pull(True)["ok"] is True
    assert sets.pull(force=True)["ok"] is False
    assert [t.name for t in ar.all_texts()] == ["Text"]


def test_unknown_fields_survive_a_write(team, machine):
    theirs = {"name": "Theirs", "bodies": ["b"], "headlines": [], "descriptions": [], "tags": ["x"]}
    team.files["ad_text_sets.json"] = (json.dumps({"version": 1, "sets": {"Theirs": theirs}, "deleted": {},
                                                   "future": {"k": 1}}), "s0")
    sets.add("Mine", ["Mine body"], [], [])
    data = remote_sets(team)
    assert data["sets"]["Theirs"]["tags"] == ["x"] and data["future"] == {"k": 1}
    local = json.loads((machine / "ad_text_sets.json").read_text(encoding="utf-8"))
    assert local["sets"]["Theirs"]["tags"] == ["x"]
    assert {x["name"] for x in sets.list_sets()} == {"Mine", "Theirs"}


def test_unknown_fields_survive_a_local_write(machine):
    (machine / "ad_text_sets.json").write_text(json.dumps({"version": 1, "deleted": {}, "sets": {
        "Old": {"name": "Old", "bodies": ["b"], "headlines": [], "descriptions": [], "tags": ["t"]}}}),
        encoding="utf-8")
    sets.add("New", ["n"], [], [])
    local = json.loads((machine / "ad_text_sets.json").read_text(encoding="utf-8"))
    assert local["sets"]["Old"]["tags"] == ["t"]


class Racing(tl.MemoryBackend):
    def __init__(self, sneak):
        super().__init__()
        self.sneak = sneak

    def put(self, path, text, sha, message):
        if self.sneak:
            sneak, self.sneak = self.sneak, None
            sneak(self)
        return super().put(path, text, sha, message)


def _other_machine_adds(name, bodies):
    def sneak(backend):
        remote = backend.get("ad_text_sets.json")
        data = tl._parse("ad_text_sets", remote)
        data["sets"][name] = {"name": name, "bodies": bodies, "headlines": [], "descriptions": []}
        tl.MemoryBackend.put(backend, "ad_text_sets.json", tl._dump(data), remote.sha, "other")
    return sneak


def test_concurrent_save_conflict_retries():
    backend = seeded(Racing(_other_machine_adds("Theirs", ["Their body"])))
    tl.use_backend(backend)
    sets.add("Mine", ["My body"], [], [])
    assert set(remote_sets(backend)["sets"]) == {"Mine", "Theirs"}


def test_concurrent_same_name_other_content_is_refused_on_the_retry():
    backend = seeded(Racing(_other_machine_adds("Promo", ["Their body"])))
    tl.use_backend(backend)
    with pytest.raises(sets.TextSetError, match="already taken"):
        sets.add("Promo", ["My body"], [], [])
    assert remote_sets(backend)["sets"]["Promo"]["bodies"] == ["Their body"]


class Uncertain(tl.MemoryBackend):
    """The PUT lands, but the answer is lost; the confirming read sees `confirm`."""

    def __init__(self):
        super().__init__()
        self.lose = 0
        self.hide_next_read = False

    def put(self, path, text, sha, message):
        sha = super().put(path, text, sha, message)
        if self.lose:
            self.lose -= 1
            self.hide_next_read = True
            raise tl.WriteUncertain("The save response was lost.")
        return sha

    def get(self, path):
        if self.hide_next_read:
            self.hide_next_read = False
            return tl.Remote(None, None)
        return super().get(path)


def test_uncertain_write_then_retry_is_already_saved():
    backend = seeded(Uncertain())
    tl.use_backend(backend)
    backend.lose = 1
    with pytest.raises(sets.TextSetError, match="Could not confirm"):
        sets.add("Promo", ["Body"], ["Head"], [])
    commits = len(backend.commits)
    s, already = sets.add("Promo", ["Body"], ["Head"], [])    # it was saved after all
    assert already is True and len(backend.commits) == commits


class Down(tl.MemoryBackend):
    def get(self, path):
        raise tl.LibraryError("GitHub is unreachable: timed out. Try again when the connection is restored.")


def test_offline_team_library_refuses_with_nothing_saved(machine):
    tl.use_backend(None)
    sets.add("Before", ["b"], [], [])
    local = (machine / "ad_text_sets.json").read_text(encoding="utf-8")
    tl.use_backend(Down())
    with pytest.raises(sets.TextSetError, match="GitHub is unreachable: timed out.*Nothing was saved"):
        sets.add("Promo", ["Body"], [], [])
    assert (machine / "ad_text_sets.json").read_text(encoding="utf-8") == local


def test_offline_team_library_remove_and_restore_say_what_did_not_happen(machine):
    tl.use_backend(None)
    sets.add("Before", ["b"], [], [])
    sets.add("Gone", ["g"], [], [])
    sets.remove("Gone")
    tl.use_backend(Down())
    with pytest.raises(sets.TextSetError, match="timed out.*Nothing was removed") as e:
        sets.remove("Before")
    assert "saved" not in str(e.value)
    with pytest.raises(sets.TextSetError, match="timed out.*The set is still removed") as e:
        sets.restore("Gone")
    assert "saved" not in str(e.value)


# ── connecting the library ─────────────────────────────────────────────────
@pytest.fixture
def fake_lib(monkeypatch):
    mem = seeded(tl.MemoryBackend())
    monkeypatch.setattr(tl.GitHubBackend, "check", lambda self: None)
    monkeypatch.setattr(tl, "backend", lambda: mem)
    return mem


def _offline(monkeypatch):
    monkeypatch.setattr(tl, "backend", lambda: None)


def test_connect_uploads_local_sets_without_duplicates(fake_lib, monkeypatch):
    team_copy = {"name": "Team copy", "bodies": ["Shared body"], "headlines": [], "descriptions": []}
    fake_lib.files["ad_text_sets.json"] = (tl._dump({"version": 1, "sets": {"Team copy": team_copy},
                                                     "deleted": {}}), "s0")
    _offline(monkeypatch)
    sets.add("Mine", ["My body"], ["My head"], [])
    sets.add("Same as team", ["shared body"], [], [])
    monkeypatch.setattr(tl, "backend", lambda: fake_lib)
    out = tlc.connect(TOKEN)
    assert out["added"]["ad_text_sets"] == 1
    assert "1 text set added" in tlc.summary(out["added"])
    assert set(remote_sets(fake_lib)["sets"]) == {"Team copy", "Mine"}
    sets.pull(force=True)
    assert {x["name"] for x in sets.list_sets()} == {"Team copy", "Mine"}


def test_connect_button_kinds_include_sets_so_local_sets_are_not_lost(fake_lib, monkeypatch):
    assert "ad_text_sets" in tlc._CONNECT_KINDS and "ad_text_sets" in tlc.AUTO_CONNECT_KINDS
    _offline(monkeypatch)
    sets.add("Mine", ["My body"], [], [])
    monkeypatch.setattr(tl, "backend", lambda: fake_lib)
    tlc.connect(TOKEN)
    sets.pull(force=True)
    assert [x["name"] for x in sets.list_sets()] == ["Mine"]


def test_connect_without_local_sets_makes_no_sets_commit(fake_lib, monkeypatch):
    out = tlc.connect(TOKEN)
    assert out["added"]["ad_text_sets"] == 0
    assert fake_lib.get("ad_text_sets.json").text is None
    assert not any("ad_text_sets" in c for c in fake_lib.commits)


def test_failed_sets_seed_is_retried_from_pending(fake_lib, monkeypatch):
    _offline(monkeypatch)
    sets.add("Mine", ["My body"], [], [])
    tr.add("Invest", "Finance")
    monkeypatch.setattr(tl, "backend", lambda: fake_lib)
    real_seed = seed.seed

    def failing(kind, **kw):
        if kind == "ad_text_sets":
            raise tl.LibraryError("Could not save to the team library: HTTP 502.")
        return real_seed(kind, **kw)

    monkeypatch.setattr(seed, "seed", failing)
    out = tlc.connect(TOKEN)
    assert out["seed_error"] and "ad_text_sets" not in out["added"]
    assert list(tlc._pending) == ["ad_text_sets"]
    monkeypatch.setattr(seed, "seed", real_seed)
    tlc._pending.clear()                               # a dashboard restart: only the pending file is left
    assert tlc.retry_pending() == {"ad_text_sets": 1}
    assert list(remote_sets(fake_lib)["sets"]) == ["Mine"] and not tlc._pending


def test_a_read_only_token_is_still_rolled_back_when_there_are_no_local_sets(fake_lib, monkeypatch, machine):
    """No local sets is not a successful write: a token that cannot save anything is not kept."""
    _offline(monkeypatch)
    tr.add("Invest", "Finance")
    monkeypatch.setattr(tl, "backend", lambda: fake_lib)

    def read_only(kind, **kw):
        raise tl.LibraryError("Could not save to the team library: the library token is missing access.")

    monkeypatch.setattr(seed, "seed", read_only)
    with pytest.raises(tlc.ConnectError, match="accepted for reading"):
        tlc.connect(TOKEN)
    assert TOKEN not in (machine.parent / ".env").read_text(encoding="utf-8")
    assert tlc.state()["connected"] is False


def test_damaged_local_sets_file_does_not_block_connect(fake_lib, monkeypatch, machine):
    _offline(monkeypatch)
    tr.add("Invest", "Finance")
    ar.add("Text", "Head", "Body")
    (machine / "ad_text_sets.json").write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(tl, "backend", lambda: fake_lib)
    out = tlc.connect(TOKEN)
    assert out["ok"] and out["added"]["targets"] == 1 and out["added"]["ad_texts"] == 1
    assert "text set library on this machine could not be read" in out["seed_error"]
    assert tlc.state()["connected"] is True


def test_an_earlier_damaged_sets_error_does_not_leak_into_the_next_connect(fake_lib, monkeypatch):
    """A sets-file error from an earlier Connect must not mark a later, clean Connect as failed."""
    tlc._snapshot_errors["ad_text_sets"] = tlc._SETS_UNREADABLE          # left over from an earlier call
    local = {"targets": {"version": 1, "targets": {}, "deleted": {}, "renamed": {}},
             "ad_texts": {"version": 1, "texts": {}, "deleted": {}}}
    monkeypatch.setattr(tlc, "_local_snapshots", lambda *a: dict(local))
    out = tlc.connect(TOKEN)
    assert out["ok"] and out["seeded"] and out["seed_error"] == ""


def test_summary_strings_with_and_without_sets():
    old = "Connected. 1 target and 2 ad texts added to the team library."
    assert tlc.summary({"targets": 1, "ad_texts": 2}) == old
    assert tlc.summary({"targets": 1, "ad_texts": 2, "ad_text_sets": 0}) == old
    assert tlc.summary({"targets": 1, "ad_texts": 2, "ad_text_sets": 3}) == \
        "Connected. 1 target, 2 ad texts and 3 text sets added to the team library."
    assert tlc.summary({"targets": 0, "ad_texts": 0, "ad_text_sets": 1}) == \
        "Connected. 0 targets, 0 ad texts and 1 text set added to the team library."
    assert tlc.summary({"targets": 0, "ad_texts": 0, "ad_text_sets": 0}).startswith("Connected. Nothing")
    assert tlc.summary({"targets": 1, "ad_texts": 0}, failed=True) == (
        "Connected, but not everything was added (1 target, 0 ad texts so far). Press Connect again to retry.")
    assert tlc.summary({"targets": 1, "ad_texts": 0, "ad_text_sets": 2}, failed=True) == (
        "Connected, but not everything was added (1 target, 0 ad texts, 2 text sets so far). "
        "Press Connect again to retry.")


def test_summary_without_sets_is_unchanged():
    assert tlc.summary({"targets": 1, "ad_texts": 2}) == \
        "Connected. 1 target and 2 ad texts added to the team library."


def test_background_sync_rejects_an_unknown_kind():
    from src.web import app as web

    with pytest.raises(ValueError):
        web._library_puller("nope")
    for kind in ("targets", "ad_texts", "form_templates", "ad_text_sets"):
        assert callable(web._library_puller(kind))
    assert web._LIBRARY_SYNC_KINDS == ("targets", "ad_texts", "form_templates")
