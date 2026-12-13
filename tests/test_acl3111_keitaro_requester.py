"""ACL-3111: the Keitaro step has its own Campaign Manager; 1106 has no Keitaro setup (no network).

Real names stay out of this file: managers are codes, the 1106 name is read from the Limited QA table at run time (ACL-3162).
"""
import json
import socket
import uuid

from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient

from src.keitaro import client as keitaro
from src.web import app as web_app
from src.web import limited_qa
from tests.conftest import GENERIC_CM_NAMES

RID = str(uuid.uuid4())
LINK = {"offer_id": 1, "offer_ids": [1], "campaign_id": 2, "alias": "AbCd1234",
        "tracking_url": "https://t.example/AbCd1234"}
# A requester n8n knows but Keitaro does not (like 1106). ACL-3164: names come from the generic BI map
# of tests/conftest.py, and the DEV values are derived from it ("First Last" -> "first.last").
pytestmark = pytest.mark.usefixtures("generic_cm_map")
assert "1106" not in keitaro.MANAGERS
NAME_1106 = GENERIC_CM_NAMES["1106"]
BACKEND_1106 = ".".join(NAME_1106.split()).lower()
BACKEND_1005 = ".".join(GENERIC_CM_NAMES["1005"].split()).lower()


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3111 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3111 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


@pytest.fixture(autouse=True)
def _local_bi_map(monkeypatch, tmp_path):
    """ACL-3162: the stats name resolves through the machine's BI map, as on a buyer PC."""
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    (tmp_path / "bi_cm_map.json").write_text(json.dumps({"codes": {"1106": NAME_1106}}), encoding="utf-8")


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", "https://n8n.maragents.cloud/webhook/acm-dev-0123456789abcdef")
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", "t" * 48)
    limited_qa._KEITARO_UNSAVED.clear()
    yield
    limited_qa._KEITARO_UNSAVED.clear()


@pytest.fixture
def calls(monkeypatch):
    """Keitaro stubbed: create_tracking_link records its arguments, _call must stay unused."""
    made, raw = [], []
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: made.append(a) or dict(LINK))
    monkeypatch.setattr(keitaro, "_call", lambda *a, **kw: raw.append(a) or [])
    return made, raw


def _record(**changes):
    row = {"request_id": RID, "status": "succeeded", "result_urls": ["https://domain.example/a"],
           "target_domain": "domain.example", "country": "Chile", "facebook_account": "Doc533",
           "requester_id": BACKEND_1005, "created_at": "2026-12-08T10:00:00+00:00"}
    row.update(changes)
    return limited_qa.save_request(row)


def _client():
    return TestClient(web_app.app, base_url="http://127.0.0.1")


# ── client.py: the manager table ──

def test_1106_has_no_keitaro_setup_before_any_keitaro_call(monkeypatch):
    raw = []
    monkeypatch.setattr(keitaro, "_call", lambda *a, **kw: raw.append(a) or [])
    for who in ("1106", NAME_1106, BACKEND_1106):
        with pytest.raises(keitaro.ValidationError, match="no Keitaro setup"):
            keitaro.manager(who)
        with pytest.raises(keitaro.ValidationError, match="no Keitaro setup"):
            keitaro.list_tracking_domains(who)
    assert raw == []


def test_managers_lists_table_without_1106_sorted():
    rows = keitaro.managers()
    assert "1106" not in {m["id"] for m in rows}
    assert {m["id"] for m in rows} == set(keitaro.MANAGERS)
    assert [m["name"].casefold() for m in rows] == sorted(m["name"].casefold() for m in rows)
    assert all(set(m) == {"id", "name", "team"} for m in rows)
    assert next(m for m in rows if m["id"] == "1101")["team"] == "Lions"


def test_code_for_accepts_code_name_backend_id_and_returns_empty_for_unknown():
    name = GENERIC_CM_NAMES["1005"]
    assert keitaro.code_for("1005") == "1005"
    assert keitaro.code_for(name) == "1005"
    assert keitaro.code_for(BACKEND_1005) == "1005"
    for unknown in ("", None, "9999", "Somebody Else", "1106", BACKEND_1106, NAME_1106):
        assert keitaro.code_for(unknown) == ""


# ── limited_qa.create_tracking_link: the chosen manager ──

def test_tracking_link_uses_chosen_requester_not_record(config, calls):
    made, raw = calls
    _record()
    done = limited_qa.create_tracking_link(RID, "Ecopetrol", "230", "1101")
    initials = keitaro.MANAGERS["1101"]["initials"]
    assert made[0][0] == "1101"
    assert made[0][2] == done["keitaro"]["name"]
    assert done["keitaro"]["name"].startswith(f"Facebook_{initials}_LATAM - Global - FacebookDoc533")
    assert done["keitaro"]["requester_id"] == "1101"
    assert done["keitaro"]["manager"] == GENERIC_CM_NAMES["1101"]
    assert done["requester_id"] == BACKEND_1005  # the n8n/Jira requester is never rewritten
    assert limited_qa.get_request(RID)["requester_id"] == BACKEND_1005
    assert raw == []


def test_tracking_link_without_requester_uses_record(config, calls):
    made, _raw = calls
    for who in (None, ""):
        rid = str(uuid.uuid4())
        # ACL-3177 (A4): each record has its own landings; the same landings would return the first link
        _record(request_id=rid, result_urls=[f"https://domain.example/{rid}"])
        done = limited_qa.create_tracking_link(rid, "Ecopetrol", "230", who)
        assert done["keitaro"]["requester_id"] == "1005"
        assert done["keitaro"]["manager"] == GENERIC_CM_NAMES["1005"]
    assert [m[0] for m in made] == ["1005", "1005"]


def test_tracking_link_unknown_manager_is_400_and_calls_nothing(config, calls):
    made, raw = calls
    _record()
    url = f"/api/limited-qa/requests/{RID}/tracking-link"
    reply = _client().post(url, json={"brand": "Ecopetrol", "domain_id": 230, "requester_id": BACKEND_1106})
    assert reply.status_code == 400 and "no Keitaro setup" in reply.json()["error"]
    assert made == [] and raw == []
    assert not limited_qa.get_request(RID).get("keitaro")
    ok = _client().post(url, json={"brand": "Ecopetrol", "domain_id": 230, "requester_id": "1101"})
    assert ok.status_code == 200 and ok.json()["keitaro"]["tracking_url"] == LINK["tracking_url"]
    assert [m[0] for m in made] == ["1101"]


def test_old_record_of_1106_without_choice_says_no_setup(config, calls):
    made, _raw = calls
    _record(requester_id=BACKEND_1106)
    with pytest.raises(keitaro.ValidationError, match="no Keitaro setup"):
        limited_qa.create_tracking_link(RID, "Ecopetrol", "230")
    assert made == []
    # the chosen manager makes it work
    assert limited_qa.create_tracking_link(RID, "Ecopetrol", "230", "1101")["keitaro"]["requester_id"] == "1101"


def test_done_link_of_1106_record_is_still_returned(config, calls):
    """B7: a link saved before the 1106 removal is returned as is; no manager is resolved."""
    made, _raw = calls
    old = {**LINK, "name": "Old name"}
    _record(requester_id=BACKEND_1106, keitaro=old)
    assert limited_qa.create_tracking_link(RID, "Other", "230")["keitaro"]["name"] == "Old name"
    assert limited_qa.create_tracking_link(RID, "Other", "230", "1101")["keitaro"]["name"] == "Old name"
    assert made == []


def test_unsaved_link_of_other_manager_is_refused(config, calls):
    made, _raw = calls
    _record()
    limited_qa._KEITARO_UNSAVED[RID] = {**LINK, "name": "Unsaved", "requester_id": "1005",
                                        "manager": GENERIC_CM_NAMES["1005"]}
    url = f"/api/limited-qa/requests/{RID}/tracking-link"
    reply = _client().post(url, json={"brand": "Ecopetrol", "domain_id": 230, "requester_id": "1101"})
    assert reply.status_code == 400
    assert GENERIC_CM_NAMES["1005"] in reply.json()["error"]
    assert "already created" in reply.json()["error"]
    assert made == [] and not limited_qa.get_request(RID).get("keitaro")
    saved = _client().post(url, json={"brand": "Ecopetrol", "domain_id": 230, "requester_id": "1005"})
    assert saved.status_code == 200 and saved.json()["keitaro"]["name"] == "Unsaved"
    assert made == [] and RID not in limited_qa._KEITARO_UNSAVED


@pytest.mark.parametrize("with_map", [True, False])
def test_unsaved_link_of_another_manager_without_a_stored_name_is_named_from_the_map(config, calls, with_map):
    """Review T1 (§7a.3): with no stored ``manager`` the message names the map name, else the code."""
    from config import paths

    made, _raw = calls
    _record()
    if not with_map:
        Path(paths.get_bi_cm_map_path()).unlink()
    limited_qa._KEITARO_UNSAVED[RID] = {**LINK, "name": "Unsaved", "requester_id": "1005"}
    with pytest.raises(keitaro.ValidationError, match="already created") as raised:
        limited_qa.create_tracking_link(RID, "Ecopetrol", "230", "1101")
    expected = GENERIC_CM_NAMES["1005"] if with_map else "1005"
    assert f"for {expected}. Choose {expected} to save it." in str(raised.value)
    assert made == []


def test_unsaved_link_without_requester_belongs_to_the_record(config, calls):
    """B8: an entry from before this change belongs to the record's requester."""
    made, _raw = calls
    _record()
    limited_qa._KEITARO_UNSAVED[RID] = {**LINK, "name": "Unsaved"}
    with pytest.raises(keitaro.ValidationError, match="already created"):
        limited_qa.create_tracking_link(RID, "Ecopetrol", "230", "1101")
    assert limited_qa.create_tracking_link(RID, "Ecopetrol", "230")["keitaro"]["name"] == "Unsaved"
    assert made == []


def test_failed_save_keeps_the_manager_on_the_unsaved_link(config, calls, monkeypatch):
    made, _raw = calls
    _record()
    monkeypatch.setattr(limited_qa, "_SAVE_ATTEMPTS", 1)
    real = limited_qa.save_request

    def broken(row):
        if row.get("keitaro"):
            raise OSError("disk")
        return real(row)

    monkeypatch.setattr(limited_qa, "save_request", broken)
    with pytest.raises(keitaro.KeitaroError, match="could not be saved"):
        limited_qa.create_tracking_link(RID, "Ecopetrol", "230", "1101")
    entry = limited_qa._KEITARO_UNSAVED[RID]
    assert entry["requester_id"] == "1101" and entry["manager"] == GENERIC_CM_NAMES["1101"]
    monkeypatch.setattr(limited_qa, "save_request", real)
    with pytest.raises(keitaro.ValidationError, match="already created"):
        limited_qa.create_tracking_link(RID, "Ecopetrol", "230", "1005")
    assert limited_qa.create_tracking_link(RID, "Ecopetrol", "230", "1101")["keitaro"]["requester_id"] == "1101"
    assert len(made) == 1


# ── routes ──

def test_managers_route_is_local_and_returns_logged_as_and_requester(monkeypatch, calls):
    _made, raw = calls
    monkeypatch.delenv(keitaro.URL_ENV, raising=False)
    monkeypatch.delenv(keitaro.KEY_ENV, raising=False)
    monkeypatch.setattr(limited_qa, "load_config", lambda: (_ for _ in ()).throw(AssertionError("no LQA config")))
    import src.web.buyer as buyer
    monkeypatch.setattr(buyer, "get_selected_cm", lambda: GENERIC_CM_NAMES["1101"])
    client = _client()
    body = client.get("/api/keitaro/managers", params={"requester_id": BACKEND_1005}).json()
    assert body["logged_as"] == "1101" and body["requester"] == "1005"
    assert body["managers"] == keitaro.managers()
    reply = client.get("/api/keitaro/managers", params={"requester_id": BACKEND_1106})
    assert reply.status_code == 200 and reply.json()["requester"] == ""
    monkeypatch.setattr(buyer, "get_selected_cm", lambda: NAME_1106)
    assert client.get("/api/keitaro/managers").json()["logged_as"] == ""
    assert raw == []


def test_managers_route_survives_a_broken_logged_as(monkeypatch):
    import src.web.buyer as buyer
    monkeypatch.setattr(buyer, "get_selected_cm", lambda: (_ for _ in ()).throw(OSError("disk")))
    reply = _client().get("/api/keitaro/managers", params={"requester_id": "1005"})
    assert reply.status_code == 200
    assert reply.json()["logged_as"] == "" and reply.json()["requester"] == "1005"


def test_domains_route_all_flag(config, monkeypatch):
    seen = []

    def fake(requester_id, scope="team"):
        seen.append((requester_id, scope))
        return [{"id": 1, "name": "t.example"}]

    monkeypatch.setattr(keitaro, "list_tracking_domains", fake)
    client = _client()
    assert client.get("/api/keitaro/domains", params={"requester_id": "1005", "all": "1"}).status_code == 200
    assert client.get("/api/keitaro/domains", params={"requester_id": "1005"}).status_code == 200
    assert seen == [("1005", "all"), ("1005", "team")]


def test_tracking_link_route_passes_the_chosen_requester(config, calls):
    made, _raw = calls
    _record()
    url = f"/api/limited-qa/requests/{RID}/tracking-link"
    reply = _client().post(url, json={"brand": "Ecopetrol", "domain_id": 230, "requester_id": "1101"})
    assert reply.status_code == 200
    assert reply.json()["keitaro"]["manager"] == GENERIC_CM_NAMES["1101"]
    assert reply.json()["keitaro"]["requester_id"] == "1101"
    assert [m[0] for m in made] == ["1101"]


def test_generate_with_1106_still_sends(monkeypatch, tmp_path):
    """R4: removing 1106 from Keitaro leaves the n8n requester alone; Generate never asks Keitaro."""
    from tests.test_limited_qa import StubClient, enable, submission

    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    enable(monkeypatch)
    stub = StubClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: [NAME_1106, "Other Manager"])
    monkeypatch.setattr(keitaro, "manager", lambda *a: (_ for _ in ()).throw(AssertionError("Generate asked Keitaro")))
    created = TestClient(web_app.app, base_url="http://127.0.0.1:9090").post(
        "/api/limited-qa/requests", json=submission(requester_id=NAME_1106))
    assert created.status_code == 202
    assert stub.submissions[0]["requester_id"] == BACKEND_1106
    assert BACKEND_1106 in limited_qa.dev_requesters().values()


def test_unsaved_link_without_any_known_manager_is_named_by_campaign(config, calls):
    """An in-memory link from before this change whose record requester has no Keitaro code."""
    made, _raw = calls
    _record(requester_id=BACKEND_1106)
    limited_qa._KEITARO_UNSAVED[RID] = {**LINK, "name": "Unsaved"}
    with pytest.raises(keitaro.ValidationError, match="Campaign 2 was already created.*manager is unknown"):
        limited_qa.create_tracking_link(RID, "Ecopetrol", "230", "1101")
    assert made == [] and RID in limited_qa._KEITARO_UNSAVED
