# -*- coding: utf-8 -*-
"""ACL-3634: статус, заметка и сохранённый список кампаний аккаунтов команды в веб-версии.

Читает и пишет шлюз из папки владельца и только по ответу Hub. Hub подменён, папки — временные,
имена выдуманные, ни Meta, ни профилей.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import socket
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.analysis_agent import campaign_inventory as ci  # noqa: E402
from src.analysis_agent.account_refresh_machine import binding_values  # noqa: E402
from src.web import account_notes as notes  # noqa: E402
from src.web import app as web  # noqa: E402
from src.web import operational_auth, team_accounts  # noqa: E402
from src.web_gateway import team_data  # noqa: E402
from src.web_gateway.children import user_dir  # noqa: E402
from src.web_gateway.config import load_config  # noqa: E402
from src.web_gateway.slots import SlotCoordinator  # noqa: E402
from src.web_gateway.slots_server import create_slots_app  # noqa: E402

TOKEN = "slot-token-for-tests"
LEAD, BUYER, MATE, OTHER_LEAD, ADMIN = (f"{n}@example.test" for n in ("lead", "buyer", "mate", "otherlead", "admin"))
ROLES = {LEAD: "team_lead", BUYER: "buyer", MATE: "buyer", OTHER_LEAD: "team_lead", ADMIN: "admin"}
KEYS = {email: f"key-{i}-secretvalue" for i, email in enumerate(ROLES)}
PROFILE = "550e8400-e29b-41d4-a716-446655440000"
ACT = "1234567890"
SECRET_PATH = r"C:\secret\machine\folder"  # linux-ok: invented text, never opened


def ref(n: str) -> str:
    return hashlib.sha256(n.encode()).hexdigest()


def row(owner: str, name: str, *, act: str = ACT, profile: str = PROFILE) -> dict:
    return {"user_email": owner, "account_name": name, "assignment_ref": ref(owner + name),
            "ad_account_id": act, "canonical_id": act, "profile_id": profile, "ready": True}


BUYER_ROW = row(BUYER, "Demo One")
MATE_ROW = row(MATE, "Demo Two", act="222", profile="6ba7b810-9dad-11d1-80b4-00c04fd430c8")
LEAD_ROW = row(LEAD, "Demo Lead", act="333")


class Hub:
    """Ответы `GET /v1/operational-scope`: у тимлида только свои люди."""

    def __init__(self):
        self.rows = [dict(BUYER_ROW), dict(MATE_ROW), dict(LEAD_ROW)]
        self.sees = {LEAD: {LEAD, BUYER, MATE}, OTHER_LEAD: {OTHER_LEAD}, ADMIN: set(ROLES)}
        self.fail = None
        self.calls = []

    def __call__(self, url, key):
        self.calls.append(url)
        if self.fail is not None:
            if isinstance(self.fail, Exception):
                raise self.fail
            return self.fail
        email = next((e for e, k in KEYS.items() if k == key), None)
        if email is None:
            return 401, {"error": "unauthorized"}
        seen = self.sees.get(email, {email})
        return 200, {"actor": {"email": email, "role": ROLES[email]},
                     "accounts": [r for r in self.rows if r["user_email"] in seen]}


def snapshot(account: str, **extra) -> dict:
    snap = ci.Snapshot(account=account, state="ok", finished_at="2026-12-01 10:00:00",
                       finished_at_utc="2026-12-01T08:00:00+00:00", currency="USD", account_status=1,
                       campaigns=[{"id": "1", "name": "Camp"}], adsets=[{"id": "2", "campaign_id": "1"}],
                       ads=[{"id": "3", "adset_id": "2"}, {"id": "4", "adset_id": "2"}],
                       insights={"campaign": {"1": {"spend": 5.0}}}, error=SECRET_PATH,
                       problems=[SECRET_PATH]).to_dict()
    snap.update(extra)
    return snap


@pytest.fixture
def cfg(tmp_path):
    return load_config(web_root=tmp_path / "web", desktop_dir=tmp_path / "desktop", total_mb=16000)


@pytest.fixture
def hub():
    return Hub()


@pytest.fixture
def client(cfg, hub):
    app = create_slots_app(SlotCoordinator(ceiling=2, per_holder_max=1, multilogin_limit=2), TOKEN)
    team_data.register(app, cfg, hub_url="https://hub.example.test", get=hub)
    return TestClient(app)


def seed(cfg, owner: str, account: str, *, binding=None, attempt=None, note=None, snap=None) -> Path:
    folder = user_dir(cfg, owner)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "campaign_inventory.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data[account] = {"snapshot": snap or snapshot(account), "attempt": attempt, "machine_binding": binding}
    path.write_text(json.dumps(data), encoding="utf-8")
    if note is not None:
        notes.set_note(account, note, path=folder / "account_notes.json")
    return folder


def call(client, path, who=None, body=None, token=TOKEN):
    headers = {"x-acl-slot-token": token}
    if who is not None:
        headers[team_data.KEY_HEADER] = KEYS.get(who, who)
    res = client.post(path, json=body or {}, headers=headers)
    return res.status_code, res.json()


def tree(cfg) -> dict:
    root = cfg.users_dir
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()} if root.exists() else {}


def by_ref(data):
    return {a["assignment_ref"]: a for a in data["accounts"]}


# ── чтение ─────────────────────────────────────────────────────────────

def test_a_lead_sees_campaigns_status_note_and_read_time_of_a_member(cfg, client):
    seed(cfg, BUYER, "Demo One", note="call them", binding=binding_values(f"act_{ACT}", PROFILE),
         attempt={"at_utc": "2026-12-02T09:00:00+00:00", "code": "rate_limited", "stop": "rate_limited",
                  "error": SECRET_PATH})
    code, data = call(client, "/team/accounts", LEAD)
    assert code == 200 and data["ok"]
    got = by_ref(data)[BUYER_ROW["assignment_ref"]]
    assert got == {"assignment_ref": BUYER_ROW["assignment_ref"], "account_name": "Demo One", "own": False,
                   "note": "call them", "saved_at": "2026-12-01T08:00:00+00:00",
                   "status": {"account_status": 1, "failed": {"code": "rate_limited", "stop": "rate_limited",
                                                              "at": "2026-12-02T09:00:00+00:00"}},
                   "counts": {"campaigns": 1, "adsets": 1, "ads": 2}}
    assert by_ref(data)[LEAD_ROW["assignment_ref"]]["own"] is True
    code, data = call(client, "/team/inventory", LEAD, {"assignment_ref": BUYER_ROW["assignment_ref"]})
    assert code == 200 and data["saved_at"] == "2026-12-01T08:00:00+00:00"
    snap = data["snapshot"]
    assert [c["name"] for c in snap["campaigns"]] == ["Camp"] and len(snap["ads"]) == 2
    assert snap["currency"] == "USD" and snap["insights"]["campaign"]["1"]["spend"] == 5.0
    assert "secret" not in json.dumps(data)


def test_an_older_failed_attempt_is_not_reported(cfg, client):
    seed(cfg, BUYER, "Demo One", attempt={"at_utc": "2026-11-01T00:00:00+00:00", "code": "x", "stop": ""})
    assert by_ref(call(client, "/team/accounts", LEAD)[1])[BUYER_ROW["assignment_ref"]]["status"]["failed"] is None


def test_a_record_under_another_name_of_the_same_account_is_found(cfg, client):
    seed(cfg, BUYER, "demo  one", note="spaced")
    got = by_ref(call(client, "/team/accounts", LEAD)[1])[BUYER_ROW["assignment_ref"]]
    assert got["note"] == "spaced" and got["counts"]["campaigns"] == 1


def test_a_never_read_account_is_listed_and_no_folder_appears(cfg, client):
    code, data = call(client, "/team/accounts", LEAD)
    got = by_ref(data)[MATE_ROW["assignment_ref"]]
    assert code == 200 and got["saved_at"] is None and got["note"] == "" and got["counts"] is None
    assert got["status"] == {"account_status": None, "failed": None}
    code, data = call(client, "/team/inventory", LEAD, {"assignment_ref": MATE_ROW["assignment_ref"]})
    assert code == 200 and data["snapshot"] is None and data["saved_at"] is None
    code, _ = call(client, "/team/note", LEAD, {"assignment_ref": MATE_ROW["assignment_ref"], "text": "", "was": ""})
    assert code == 200 and not cfg.users_dir.exists()


def test_a_changed_binding_counts_as_not_read(cfg, client):
    seed(cfg, BUYER, "Demo One", binding=binding_values("act_99999999", PROFILE))
    got = by_ref(call(client, "/team/accounts", LEAD)[1])[BUYER_ROW["assignment_ref"]]
    assert got["saved_at"] is None and got["counts"] is None and got["status"]["account_status"] is None
    assert call(client, "/team/inventory", LEAD,
                {"assignment_ref": BUYER_ROW["assignment_ref"]})[1]["snapshot"] is None


@pytest.mark.parametrize("hub_form", [ACT, "act_" + ACT])
def test_the_binding_of_the_owners_map_matches_either_hub_form(cfg, client, hub, hub_form):
    hub.rows[0]["ad_account_id"] = hub_form
    seed(cfg, BUYER, "Demo One", binding=binding_values(f"act_{ACT}", PROFILE))
    assert by_ref(call(client, "/team/accounts", LEAD)[1])[BUYER_ROW["assignment_ref"]]["counts"]["campaigns"] == 1


def test_a_broken_inventory_file_is_nothing_saved(cfg, client):
    folder = seed(cfg, BUYER, "Demo One")
    (folder / "campaign_inventory.json").write_text("{nope", encoding="utf-8")
    assert by_ref(call(client, "/team/accounts", LEAD)[1])[BUYER_ROW["assignment_ref"]]["saved_at"] is None


def test_each_owner_file_is_parsed_once_per_request(cfg, client, hub, monkeypatch):
    hub.rows.append(row(BUYER, "Demo Three"))
    seed(cfg, BUYER, "Demo One")
    seen = []
    real = ci.read_records
    monkeypatch.setattr(ci, "read_records", lambda path: seen.append(path) or real(path))
    assert call(client, "/team/accounts", LEAD)[0] == 200
    assert len(seen) == len(set(seen)) == 3


# ── отказы ─────────────────────────────────────────────────────────────

def _everything(client, who, assignment):
    return [call(client, "/team/inventory", who, {"assignment_ref": assignment}),
            call(client, "/team/note", who, {"assignment_ref": assignment, "text": "x", "was": "private note"})]


@pytest.mark.parametrize("who,target", [(BUYER, MATE_ROW), (OTHER_LEAD, BUYER_ROW), (ADMIN, BUYER_ROW)])
def test_strangers_are_refused_and_nothing_changes(cfg, client, who, target):
    seed(cfg, target["user_email"], target["account_name"], note="private note")
    before = tree(cfg)
    for code, data in _everything(client, who, target["assignment_ref"]):
        assert code == 403 and set(data) == {"ok", "error"} and "private" not in json.dumps(data)
    code, data = call(client, "/team/accounts", who)
    assert code == 200 and target["assignment_ref"] not in by_ref(data) and "private" not in json.dumps(data)
    assert tree(cfg) == before


def test_an_admin_and_a_buyer_get_own_rows_only_even_if_the_scope_holds_more(cfg, client, hub):
    hub.sees[BUYER] = {BUYER, MATE}
    hub.sees[ADMIN] = set(ROLES)
    assert set(by_ref(call(client, "/team/accounts", BUYER)[1])) == {BUYER_ROW["assignment_ref"]}
    assert call(client, "/team/accounts", ADMIN)[1]["accounts"] == []


@pytest.mark.parametrize("who,fail,status", [
    (None, None, 401), ("not-a-key", None, 401), (LEAD, (401, None), 401), (LEAD, (403, {"error": "no"}), 403),
    (LEAD, (500, None), 503), (LEAD, OSError("down"), 503), (LEAD, (200, None), 503),
    (LEAD, (200, {"actor": {"email": LEAD, "role": "root"}, "accounts": []}), 503),
    (LEAD, (200, {"actor": {"email": "", "role": "buyer"}, "accounts": []}), 503),
    (LEAD, (200, {"actor": {"email": LEAD, "role": "team_lead"}, "accounts": {}}), 503),
    (LEAD, (200, {"actor": {"email": LEAD, "role": "team_lead"}, "accounts": ["x"]}), 503),
    (LEAD, (200, {"actor": {"email": LEAD, "role": "team_lead"},
                  "accounts": [{**BUYER_ROW, "assignment_ref": "../.."}]}), 503),
])
def test_signed_out_hub_down_and_malformed_scope_give_no_data(cfg, client, hub, who, fail, status):
    seed(cfg, BUYER, "Demo One", note="private note")
    before = tree(cfg)
    hub.fail = fail
    for code, data in [call(client, "/team/accounts", who), *_everything(client, who, BUYER_ROW["assignment_ref"])]:
        assert code == status and set(data) == {"ok", "error"} and data["ok"] is False
    assert tree(cfg) == before


@pytest.mark.parametrize("bad", ["", "../../etc", "A" * 64, "g" * 64, ref("unknown"), None, 5, ["a"]])
def test_bad_refs_are_refused(cfg, client, bad):
    seed(cfg, BUYER, "Demo One", note="private note")
    before = tree(cfg)
    for code, data in _everything(client, LEAD, bad):
        assert code == 403 and set(data) == {"ok", "error"}
    assert tree(cfg) == before


def test_after_the_hub_drops_the_row_the_same_ref_is_refused(cfg, client, hub):
    seed(cfg, BUYER, "Demo One")
    body = {"assignment_ref": BUYER_ROW["assignment_ref"]}
    assert call(client, "/team/inventory", LEAD, body)[0] == 200
    hub.rows = [r for r in hub.rows if r["user_email"] != BUYER]
    assert call(client, "/team/inventory", LEAD, body)[0] == 403
    assert len(hub.calls) == 2                 # права не кэшируются


def test_several_servers_are_refused_because_the_folder_may_be_elsewhere(cfg, client):
    seed(cfg, BUYER, "Demo One", note="kept")
    cfg.gateway_dir.mkdir(parents=True, exist_ok=True)
    (cfg.gateway_dir / "nodes.json").write_text(json.dumps({"nodes": [{"id": "a"}, {"id": "b"}]}), encoding="utf-8")
    before = tree(cfg)
    body = {"assignment_ref": BUYER_ROW["assignment_ref"], "text": "new", "was": "kept"}
    for path in ("/team/accounts", "/team/inventory", "/team/note"):
        code, data = call(client, path, LEAD, body)
        assert (code, data) == (409, {"ok": False, "error": team_data.SEVERAL_SERVERS})
    assert tree(cfg) == before


def test_the_slot_token_is_still_required(cfg, client, hub):
    for path in ("/team/accounts", "/team/inventory", "/team/note"):
        assert call(client, path, LEAD, token="wrong")[0] == 403
    assert hub.calls == []


def test_keys_emails_notes_and_paths_are_not_logged(cfg, client, hub, caplog):
    caplog.set_level(logging.DEBUG, logger="src")
    seed(cfg, BUYER, "Demo One", note="private note")
    call(client, "/team/accounts", LEAD)
    call(client, "/team/note", LEAD, {"assignment_ref": BUYER_ROW["assignment_ref"], "text": "next note", "was": "no"})
    hub.fail = OSError(KEYS[LEAD] + BUYER)
    call(client, "/team/accounts", LEAD)
    text = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("src"))
    for secret in (KEYS[LEAD], BUYER, LEAD, "private note", "next note", str(cfg.users_dir)):
        assert secret not in text


# ── заметка: одна на владельца и тимлида ────────────────────────────────

class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def _run(coroutine):
    box = []
    t = threading.Thread(target=lambda: box.append(asyncio.run(coroutine)))
    t.start()
    t.join()
    return box[0].status_code, json.loads(box[0].body)


def _own_post(body):
    return _run(web.api_account_notes_set(_Req(body)))


@pytest.fixture
def as_buyer(cfg, monkeypatch):
    """Процесс самого байера: его папка и обычный маршрут заметок."""
    folder = user_dir(cfg, BUYER)
    monkeypatch.setenv("ACL_CONFIG_DIR", str(folder))

    async def visible(*labels):
        return None

    monkeypatch.setattr(operational_auth, "require_visible", visible)
    return folder


def test_one_note_for_the_buyer_and_the_lead(cfg, client, as_buyer):
    body = {"assignment_ref": BUYER_ROW["assignment_ref"]}
    notes.set_note("Other", "kept", path=as_buyer / "account_notes.json")
    notes.set_note("CR", "country kept", "country", path=as_buyer / "account_notes.json")
    code, data = call(client, "/team/note", LEAD, {**body, "text": "from the lead", "was": ""})
    assert (code, data["note"]) == (200, "from the lead")
    assert notes.load() == {"Other": "kept", "Demo One": "from the lead"}
    assert notes.load_countries() == {"CR": "country kept"}
    assert _own_post({"account": "Demo One", "text": "from the buyer\r\nsecond", "was": "from the lead"})[0] == 200
    assert by_ref(call(client, "/team/accounts", LEAD)[1])[BUYER_ROW["assignment_ref"]]["note"] \
        == "from the buyer\r\nsecond"
    code, data = call(client, "/team/note", LEAD, {**body, "text": "", "was": "from the buyer\nsecond"})
    assert code == 200 and notes.load() == {"Other": "kept"}


def test_an_outdated_was_is_refused_with_the_current_text_on_both_routes(cfg, client, as_buyer):
    path = as_buyer / "account_notes.json"
    notes.set_note("Demo One", "current", path=path)
    before = path.read_bytes()
    code, data = call(client, "/team/note", LEAD,
                      {"assignment_ref": BUYER_ROW["assignment_ref"], "text": "mine", "was": "old"})
    assert (code, data["ok"], data["note"]) == (409, False, "current")
    code, data = _own_post({"account": "Demo One", "text": "mine", "was": "old"})
    assert (code, data) == (409, {"ok": False, "error": "The note changed meanwhile", "text": "current"})
    code, data = _own_post({"account": "Demo One", "text": "", "was": ""})
    assert code == 409 and path.read_bytes() == before
    assert _own_post({"account": "Demo One", "text": "x", "was": 5})[0] == 400
    assert _own_post({"account": "Demo One", "text": "no was still overwrites"})[0] == 200


def test_the_team_note_edits_the_existing_note_of_the_same_account(cfg, client):
    folder = seed(cfg, BUYER, "demo one", note="old")
    code, _ = call(client, "/team/note", LEAD,
                   {"assignment_ref": BUYER_ROW["assignment_ref"], "text": "new", "was": "old"})
    assert code == 200 and notes.load(folder / "account_notes.json") == {"demo one": "new"}


def test_simultaneous_saves_with_the_same_was_have_one_winner(cfg, client):
    codes, start = [], threading.Barrier(6)

    def save(i):
        start.wait()
        codes.append(call(client, "/team/note", LEAD,
                          {"assignment_ref": BUYER_ROW["assignment_ref"], "text": f"note {i}", "was": ""})[0])

    threads = [threading.Thread(target=save, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [200, 409, 409, 409, 409, 409]


def test_a_corrupt_note_file_is_set_aside_not_lost(cfg, client):
    folder = user_dir(cfg, BUYER)
    folder.mkdir(parents=True)
    (folder / "account_notes.json").write_text("{broken", encoding="utf-8")
    code, data = call(client, "/team/note", LEAD,
                      {"assignment_ref": BUYER_ROW["assignment_ref"], "text": "new", "was": ""})
    assert code == 200 and data["warning"] and str(folder) not in json.dumps(data)
    assert [p.read_text(encoding="utf-8") for p in folder.glob("*.corrupt-*")] == ["{broken"]


@pytest.mark.parametrize("patch", [{"text": 5}, {"was": None}, {"text": "x" * (notes.MAX_NOTE_LEN + 1)}])
def test_bad_note_bodies_write_nothing(cfg, client, patch):
    body = {"assignment_ref": BUYER_ROW["assignment_ref"], "text": "t", "was": "", **patch}
    assert call(client, "/team/note", LEAD, body)[0] == 400
    assert tree(cfg) == {}


# ── дашборд ребёнка ────────────────────────────────────────────────────

def _routes(person_email, monkeypatch, remote):
    monkeypatch.setenv("ACL_WEB_USER", person_email)
    monkeypatch.setattr(operational_auth, "_named_key", lambda: (person_email, KEYS[person_email]))
    monkeypatch.setattr(team_accounts, "_remote", lambda: remote)


class _Via:
    """RemoteSlots._http_post поверх TestClient шлюза."""

    def __init__(self, client):
        self.client = client

    def _http_post(self, path, body, *, headers=None, timeout=None):
        res = self.client.post(path, json=body, headers={"x-acl-slot-token": TOKEN, **(headers or {})})
        return res.status_code, res.json()


def test_dashboard_routes_reach_the_gateway(cfg, client, monkeypatch):
    seed(cfg, BUYER, "Demo One")
    _routes(LEAD, monkeypatch, _Via(client))
    code, data = _run(web.api_team_accounts())
    assert code == 200 and len(data["accounts"]) == 3
    code, data = _run(web.api_team_accounts_inventory(BUYER_ROW["assignment_ref"]))
    assert code == 200 and data["snapshot"]["campaigns"]
    body = {"assignment_ref": BUYER_ROW["assignment_ref"], "text": "hi", "was": ""}
    assert _run(web.api_team_accounts_note(_Req(body)))[0] == 200
    code, data = _run(web.api_team_accounts_note(_Req(body)))
    assert (code, data["note"]) == (409, "hi")
    assert _run(web.api_team_accounts_note(_Req([1])))[0] == 400


def test_desktop_answers_that_team_data_is_on_the_website(monkeypatch):
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    for answer in (web.api_team_accounts(), web.api_team_accounts_inventory(""),
                   web.api_team_accounts_note(_Req({}))):
        code, data = _run(answer)
        assert code == 409 and "website" in data["error"]


@pytest.mark.parametrize("remote", [None, "down", "refused"])
def test_an_unreachable_gateway_is_503(monkeypatch, remote):
    class Down:
        def _http_post(self, *a, **k):
            if remote == "down":
                raise OSError("refused")
            return 403, {"error": "slot token required"}

    _routes(LEAD, monkeypatch, None if remote is None else Down())
    code, data = _run(web.api_team_accounts())
    assert (code, data) == (503, {"ok": False, "error": "Team accounts could not be loaded. Try again."})


def test_signed_out_child_is_refused_before_the_gateway(monkeypatch):
    monkeypatch.setenv("ACL_WEB_USER", LEAD)

    def refuse():
        raise operational_auth.Denied(403, "Sign in to your authorized Web workspace.")

    monkeypatch.setattr(operational_auth, "_named_key", refuse)
    assert _run(web.api_team_accounts())[0] == 403


def test_over_a_real_loopback_server_with_the_child_client(cfg, hub):
    import uvicorn

    import serve_gateway
    from src.web.profile_slots import RemoteSlots

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = create_slots_app(SlotCoordinator(ceiling=2, per_holder_max=1, multilogin_limit=2), TOKEN)
    team_data.register(app, cfg, hub_url="https://hub.example.test", get=hub)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None))
    assert serve_gateway.start_slots_server(server)
    try:
        remote = RemoteSlots(f"http://127.0.0.1:{port}", TOKEN, "holder", start_thread=False)
        status, data = remote._http_post("/team/accounts", {}, headers={team_data.KEY_HEADER: KEYS[LEAD]},
                                         timeout=15)
        assert status == 200 and len(data["accounts"]) == 3
    finally:
        server.should_exit = True
        server.acl_thread.join(10)


def test_the_gateway_build_registers_the_routes(tmp_path, monkeypatch):
    import serve_gateway

    monkeypatch.setenv("ACL_HUB_URL", "https://hub.example.test")
    built = serve_gateway.build(tmp_path / "web")
    assert {"/team/accounts", "/team/inventory", "/team/note"} <= {r.path for r in built[3].routes}
