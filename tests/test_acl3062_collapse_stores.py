"""ACL-3062 task 3: data stored under the dropped name follows the kept name; conflicts skip the pair."""
from __future__ import annotations

import csv
import json
import socket
from pathlib import Path

import pytest

from src.web import account_collapse as ac

HEAD = ["account_name", "ad_account_id", "profile_id"]
KEEP, DROP = "KLD_BFM_901", "FacebookMKTOBFM901"
PAIR = {"keep": KEEP, "drop": DROP}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*_a, **_kw):
        raise AssertionError("ACL-3062 collapse must not touch the network")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(tmp_path / "ad_account_map.csv"))
    with open(tmp_path / "ad_account_map.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEAD)
        w.writerow([DROP, "act_100000001", ""])
        w.writerow([KEEP, "act_100000001", "p-901"])
    return tmp_path


def put(cfg: Path, name: str, data) -> None:
    (cfg / name).write_text(json.dumps(data), encoding="utf-8")


def get(cfg: Path, name: str):
    return json.loads((cfg / name).read_text(encoding="utf-8"))


def twice(cfg: Path, move) -> None:
    """Every store move is idempotent: the second call leaves the files byte for byte."""
    move(dict(PAIR))
    first = {p.name: p.read_bytes() for p in cfg.iterdir() if p.is_file()}
    move(dict(PAIR))
    assert {p.name: p.read_bytes() for p in cfg.iterdir() if p.is_file()} == first


def map_names(cfg: Path) -> list[str]:
    with open(cfg / "ad_account_map.csv", encoding="utf-8-sig", newline="") as f:
        return [r["account_name"] for r in csv.DictReader(f)]


# -- links and Available --

def test_links_move_and_dedupe_kw_and_kuwait(cfg):
    from src.web import account_links

    (cfg / "account_links.csv").write_text(
        "account_name,kind,value\n"
        f"{DROP},country,KW\n{KEEP},country,Kuwait\n{DROP},country,Chile\n{DROP},asset,App A\nOther 1,country,KW\n",
        encoding="utf-8")
    twice(cfg, ac._move_links)
    got = [(r["account_name"], r["kind"], r["value"]) for r in account_links.load()]
    assert got == [(KEEP, "country", "KW"), (KEEP, "country", "Chile"), (KEEP, "asset", "App A"),
                   ("Other 1", "country", "KW")]


def test_available_hidden_union_under_keep(cfg):
    from src.web import account_links

    (cfg / "available_hidden.csv").write_text(f"account_name,hidden_at\n{DROP},t1\nOther,t2\n", encoding="utf-8")
    twice(cfg, ac._move_available_hidden)
    assert sorted(r["account_name"] for r in account_links._load_hidden_rows()) == [KEEP, "Other"]
    (cfg / "available_hidden.csv").write_text(f"account_name,hidden_at\n{DROP},t1\n{KEEP},t0\n", encoding="utf-8")
    ac._move_available_hidden(dict(PAIR))
    assert [r["account_name"] for r in account_links._load_hidden_rows()] == [KEEP]


# -- Accounts tab hidden flag (owner rule) --

@pytest.mark.parametrize("hidden, after", [
    ([DROP, KEEP], True),        # both hidden → stays hidden
    ([KEEP], False),             # only the kept name hidden → the visible twin wins
    ([DROP], False),             # only the dropped name hidden → the flag goes away
    ([], False),
])
def test_hidden_flag_rule(cfg, hidden, after):
    from src.web import hidden_accounts

    put(cfg, "hidden_accounts.json", {"hidden": [h.lower() for h in hidden] + ["other"]})
    pair = {**PAIR, "hidden": ac.hidden_after(KEEP, DROP)}
    assert pair["hidden"] is after
    ac._move_hidden(pair)
    ac._move_hidden(pair)
    assert hidden_accounts.is_hidden(KEEP) is after
    assert not hidden_accounts.is_hidden(DROP) and hidden_accounts.is_hidden("Other")


def test_damaged_hidden_file_is_not_overwritten(cfg):
    (cfg / "hidden_accounts.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(ac.StoreBusy):
        ac._move_hidden({**PAIR, "hidden": False})
    assert (cfg / "hidden_accounts.json").read_text(encoding="utf-8") == "{broken"


# -- notes --

def test_notes_move(cfg):
    put(cfg, "account_notes.json", {"notes": {DROP: "pay on Monday", "Other": "x"}, "countries": {"KW": "c"}})
    twice(cfg, ac._move_notes)
    assert get(cfg, "account_notes.json") == {"notes": {KEEP: "pay on Monday", "Other": "x"}, "countries": {"KW": "c"}}


def test_same_note_under_both_names_is_one(cfg):
    put(cfg, "account_notes.json", {"notes": {DROP: "same", KEEP: "same"}, "countries": {}})
    assert ac.store_conflicts(KEEP, DROP) == []
    ac._move_notes(dict(PAIR))
    assert get(cfg, "account_notes.json")["notes"] == {KEEP: "same"}


def test_different_notes_skip_the_pair_and_touch_nothing(cfg):
    put(cfg, "account_notes.json", {"notes": {DROP: "a", KEEP: "b"}, "countries": {}})
    before = (cfg / "account_notes.json").read_bytes()
    out = ac.run_once()
    assert out["done"] == [] and "different notes" in out["skipped"][0]["reason"]
    assert (cfg / "account_notes.json").read_bytes() == before
    assert map_names(cfg) == [DROP, KEEP]


# -- builder drafts --

def _drafts(forms, removed=None, saved_at=1000):
    data = {"forms": forms}
    if removed is not None:
        data["removed"] = removed
    return {"docs": {"keep": {"saved_at": saved_at, "data": data}, "ui": {"saved_at": 5, "data": {"open": True}}}}


def test_drafts_rekey_every_buyer_file_with_tombstones(cfg):
    form = {"touched": 900, "campaigns": [{"id": "c1", "name": "x"}]}
    put(cfg, "builder_drafts.json", _drafts({f"Kuwait|{DROP}": form, "Chile|Other": {"campaigns": []}}))
    put(cfg, "builder_drafts.buyer_b-0123abcd.json", _drafts({f"Chile|{DROP}": form}))
    put(cfg, "builder_drafts.keep.older.json", {"saved_at": 1, "data": {"forms": {f"Kuwait|{DROP}": form}}})
    put(cfg, "builder_drafts.buyer_b-0123abcd.keep.older.json",
        {"saved_at": 1, "data": {"forms": {f"Chile|{DROP}": form}}})
    twice(cfg, ac._move_drafts)
    doc = get(cfg, "builder_drafts.json")["docs"]["keep"]
    assert set(doc["data"]["forms"]) == {f"Kuwait|{KEEP}", "Chile|Other"}
    assert doc["data"]["forms"][f"Kuwait|{KEEP}"] == form
    tomb = doc["data"]["removed"]
    assert set(tomb) == {f"Kuwait|{DROP}", f"Kuwait|{DROP}#c1"} and doc["saved_at"] >= tomb[f"Kuwait|{DROP}"]
    assert set(get(cfg, "builder_drafts.buyer_b-0123abcd.json")["docs"]["keep"]["data"]["forms"]) == {f"Chile|{KEEP}"}
    assert set(get(cfg, "builder_drafts.keep.older.json")["data"]["forms"]) == {f"Kuwait|{KEEP}"}
    assert set(get(cfg, "builder_drafts.buyer_b-0123abcd.keep.older.json")["data"]["forms"]) == {f"Chile|{KEEP}"}


def test_browser_resave_does_not_restore_dropped_form_key(cfg):
    from src.web import builder_drafts

    form = {"touched": 900, "campaigns": [{"id": "c1", "name": "x"}]}
    put(cfg, "builder_drafts.json", _drafts({f"Kuwait|{DROP}": form}))
    ac._move_drafts(dict(PAIR))
    server = builder_drafts.load("")["keep"]["data"]
    browser = {"forms": {f"Kuwait|{DROP}": form}}       # the localStorage copy still has the old key
    merged = builder_drafts.merge_keep(server, browser)
    assert set(merged["forms"]) == {f"Kuwait|{KEEP}"}


def test_drafts_for_one_country_under_both_names_skip_the_pair(cfg):
    put(cfg, "builder_drafts.json", _drafts({f"Kuwait|{DROP}": {"campaigns": []}, f"Kuwait|{KEEP}": {"campaigns": []}}))
    before = (cfg / "builder_drafts.json").read_bytes()
    out = ac.run_once()
    assert out["done"] == [] and "builder drafts for Kuwait" in out["skipped"][0]["reason"]
    assert (cfg / "builder_drafts.json").read_bytes() == before


# -- build status --

def test_draft_status_move_and_conflict(cfg):
    verdict = {"state": "ready", "ts": "t"}
    put(cfg, "draft_status.json", {DROP: verdict})
    twice(cfg, ac._move_draft_status)
    assert get(cfg, "draft_status.json") == {KEEP: verdict}
    put(cfg, "draft_status.json", {DROP: verdict, KEEP: {"state": "failed", "ts": "u"}})
    assert ac.store_conflicts(KEEP, DROP) == ["different build status"]


# -- caches --

def test_spend_readings_and_status_follow_keep(cfg):
    put(cfg, "account_spend.json", {
        f"{DROP}|2026-12-01|2026-12-10": {"account": DROP, "spend": 5},
        f"{KEEP}|2026-12-02|2026-12-10": {"account": KEEP, "spend": 7},
        f"{DROP}|2026-12-02|2026-12-10": {"account": DROP, "spend": 9},
        f"status|{DROP}": {"state": "active"},
        "Other|2026-12-01|2026-12-10": {"account": "Other"}})
    twice(cfg, ac._move_spend)
    assert get(cfg, "account_spend.json") == {
        f"{KEEP}|2026-12-01|2026-12-10": {"account": KEEP, "spend": 5},
        f"{KEEP}|2026-12-02|2026-12-10": {"account": KEEP, "spend": 7},
        f"status|{KEEP}": {"state": "active"},
        "Other|2026-12-01|2026-12-10": {"account": "Other"}}


def test_inventory_moves_if_keep_lacks(cfg):
    put(cfg, "campaign_inventory.json", {DROP: {"snapshot": {"a": 1}}, "Other": {}})
    twice(cfg, ac._move_inventory)
    assert get(cfg, "campaign_inventory.json") == {KEEP: {"snapshot": {"a": 1}}, "Other": {}}


def test_inventory_move_takes_the_stores_machine_lock(cfg, monkeypatch):
    from contextlib import contextmanager

    from config import paths

    taken = []
    real = paths.machine_file_lock

    @contextmanager
    def spy(path, *a, **kw):
        taken.append(str(path))
        with real(path, *a, **kw):
            yield

    monkeypatch.setattr(paths, "machine_file_lock", spy)
    put(cfg, "campaign_inventory.json", {DROP: {"snapshot": {"a": 1}}})
    ac._move_inventory(dict(PAIR))
    assert any(t.endswith("campaign_inventory.lock") for t in taken), taken


def test_country_totals_count_once_after_collapse(cfg):
    put(cfg, "country_splits.json", {
        f"{DROP}|2026-12-01|2026-12-10": {"account": DROP, "rows": [{"country": "KW", "spend": 3}]},
        f"{KEEP}|2026-12-01|2026-12-10": {"account": KEEP, "rows": [{"country": "KW", "spend": 3}]}})
    twice(cfg, ac._move_splits)
    assert list(get(cfg, "country_splits.json")) == [f"{KEEP}|2026-12-01|2026-12-10"]


def test_damaged_cache_is_left_alone(cfg, caplog):
    (cfg / "campaign_inventory.json").write_text("{broken", encoding="utf-8")
    ac._move_inventory(dict(PAIR))
    assert (cfg / "campaign_inventory.json").read_text(encoding="utf-8") == "{broken"
    assert "not valid JSON" in caplog.text


# -- refresh queue (S4) --

def test_refresh_entries_rekeyed_without_forgetting_stops(cfg, monkeypatch):
    from src.analysis_agent import account_refresh

    monkeypatch.setattr(account_refresh, "forget_accounts", lambda *a, **k: pytest.fail("forget_accounts"))
    state = {"version": 1, "seq": 3, "entries": {DROP: [1, 2, DROP, False]}, "running": None,
             "rows": {DROP: {"state": "idle"}, KEEP: {"state": "failed"}}, "halt": None, "sweep": None,
             "windows_done": {}}
    put(cfg, "account_refresh.json", state)
    twice(cfg, ac._move_refresh)
    got = get(cfg, "account_refresh.json")
    assert got["entries"] == {KEEP: [1, 2, KEEP, False]}
    assert got["rows"] == {KEEP: {"state": "failed"}}


# -- rules --

def test_rule_naming_the_dropped_label_skips_the_pair(cfg):
    put(cfg, "rules.json", {"schema_version": 1, "rules": {"r1": {"id": "r1", "versions": [
        {"version": 1, "scope": {"accounts": [DROP], "objects": []}}]}}})
    out = ac.run_once()
    assert out["done"] == []
    assert out["skipped"][0]["reason"] == f"a rule names {DROP}; edit the rule, then restart"
    assert map_names(cfg) == [DROP, KEEP]


def test_rule_naming_the_kept_label_is_fine(cfg):
    put(cfg, "rules.json", {"schema_version": 1, "rules": {"r1": {"id": "r1", "versions": [
        {"version": 1, "scope": {"accounts": [KEEP], "objects": [{"account": KEEP, "id": "1"}]}}]}}})
    assert ac.run_once()["done"] == [PAIR]


# -- landings and domains (S5) --

def test_landings_move_under_keep(cfg):
    put(cfg, "account_landings.json", {DROP: [{"id": 2, "url": "https://lp.example.com/b", "percent": 100}],
                                       "Other": []})
    put(cfg, "account_domains.json", {DROP: "example.com"})
    twice(cfg, ac._move_landings)
    assert get(cfg, "account_landings.json") == {
        "Other": [], KEEP: [{"id": 2, "url": "https://lp.example.com/b", "percent": 100}]}
    assert get(cfg, "account_domains.json") == {KEEP: "example.com"}


def test_same_landings_under_both_names_are_one(cfg):
    put(cfg, "account_landings.json", {KEEP: [{"id": 1, "url": "https://lp.example.com/a", "percent": 70}],
                                       DROP: [{"id": 3, "url": "https://lp.example.com/a", "percent": 30}]})
    assert ac.store_conflicts(KEEP, DROP) == []
    ac._move_landings(dict(PAIR))
    assert get(cfg, "account_landings.json") == {KEEP: [{"id": 1, "url": "https://lp.example.com/a", "percent": 70}]}


def test_different_landings_skip_the_pair_and_keep_the_split(cfg):
    put(cfg, "account_landings.json", {KEEP: [{"id": 1, "url": "https://lp.example.com/a", "percent": 70}],
                                       DROP: [{"id": 2, "url": "https://lp.example.com/b", "percent": 100}]})
    before = (cfg / "account_landings.json").read_bytes()
    out = ac.run_once()
    assert out["done"] == [] and "different landings" in out["skipped"][0]["reason"]
    assert (cfg / "account_landings.json").read_bytes() == before


@pytest.mark.parametrize("name, body", [("draft_status.json", "{broken"), ("hidden_accounts.json", "{broken"),
                                        ("rules.json", "{broken"), ("account_refresh.json", '{"version": 9}')])
def test_unreadable_store_skips_the_pair_before_anything_moves(cfg, name, body):
    (cfg / name).write_text(body, encoding="utf-8")
    put(cfg, "account_notes.json", {"notes": {DROP: "n"}, "countries": {}})
    before = {p.name: p.read_bytes() for p in cfg.iterdir() if p.is_file()}
    out = ac.run_once()
    assert out["done"] == [] and out["skipped"][0]["reason"].startswith(("cannot read", "account refresh"))
    after = {p.name: p.read_bytes() for p in cfg.iterdir()
             if p.is_file() and p.name != "account_collapse.json" and not p.name.endswith(".lock")}
    assert after == before, "no half-moved pair"


def test_different_domains_skip_pair(cfg):
    put(cfg, "account_domains.json", {DROP: "example.com", KEEP: "example.org"})
    out = ac.run_once()
    assert out["done"] == [] and "different landing domains" in out["skipped"][0]["reason"]


# -- hub sync state --

def test_server_state_names_follow_keep(cfg):
    put(cfg, "server_accounts.json", {"names": [DROP, KEEP, "Other"], "etag": "e", "sync_hidden": [DROP],
                                      "placed": [DROP.lower()], "seeded_for": ["a"]})
    twice(cfg, ac._move_server_state)
    got = get(cfg, "server_accounts.json")
    assert got["names"] == [KEEP, "Other"] and got["sync_hidden"] == [KEEP]
    assert got["placed"] == [KEEP.lower()] and got["seeded_for"] == ["a"] and got["etag"] == "e"


# -- end to end --

def test_full_collapse_moves_every_store_once(cfg):
    put(cfg, "account_notes.json", {"notes": {DROP: "n"}, "countries": {}})
    put(cfg, "hidden_accounts.json", {"hidden": [DROP.lower(), KEEP.lower()]})
    (cfg / "account_links.csv").write_text(f"account_name,kind,value\n{DROP},country,KW\n", encoding="utf-8")
    assert ac.run_once()["done"] == [PAIR]
    assert map_names(cfg) == [KEEP]
    assert get(cfg, "account_notes.json")["notes"] == {KEEP: "n"}
    assert get(cfg, "hidden_accounts.json") == {"hidden": [KEEP.lower()]}
    assert (cfg / "account_links.csv").read_text(encoding="utf-8").splitlines()[1] == f"{KEEP},country,KW"
