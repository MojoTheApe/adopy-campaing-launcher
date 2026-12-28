"""ACL-3177: the Keitaro link never depends on LP duplication (n8n DEV).

One link core and one store for every source (a ready LP-duplication record or URLs typed by hand), a
persistent pending row before every Keitaro call, and Keitaro routes gated only by Keitaro's own config.
Fakes only: no n8n, no Keitaro, no network or DNS. Hosts are *.example.
"""
import json
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import GENERIC_CM_NAMES, write_cm_map

# ACL-3164: Keitaro and DEV Campaign Manager names come from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")
import requests
from fastapi.testclient import TestClient

from src.keitaro import client as keitaro
from src.web import app as web_app
from src.web import keitaro_links
from src.web import limited_qa

RID = str(uuid.uuid4())
URLS = ["https://lp.root.example/a", "https://lp.root.example/b"]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3177 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1", "testserver"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3177 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    write_cm_map(GENERIC_CM_NAMES)  # ACL-3164: the map lives in the per-test config folder
    for name in ("ACL_LIMITED_QA_ENV", "ACL_LIMITED_QA_INTAKE_URL", "ACM_LIMITED_QA_URL",
                 "ACL_LIMITED_QA_TOKEN", "ACM_DEV_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(keitaro.URL_ENV, "https://kt.example/admin_api/v1")
    monkeypatch.setenv(keitaro.KEY_ENV, "k" * 32)
    monkeypatch.setattr(keitaro_links, "_pause", lambda s: None)
    keitaro_links._BUSY.clear()
    keitaro_links._UNSAVED.clear()
    return tmp_path


def _lqa_env(monkeypatch):
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", "https://n8n.maragents.cloud/webhook/acm-dev-0123456789abcdef")
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", "t" * 48)


class FakeKeitaro:
    """Stands in for keitaro.create_tracking_link; counts calls, can block or fail."""

    def __init__(self):
        self.calls = []
        self.gate = None
        self.fail = None
        self.n = 0

    def __call__(self, requester_id, region, name, urls, account, domain_id):
        self.calls.append((requester_id, region, name, list(urls), account, domain_id))
        if self.gate is not None:
            self.gate.wait(5)
        if self.fail is not None:
            raise self.fail
        self.n += 1
        alias = f"Alias{self.n:03d}"
        return {"offer_id": 10 * self.n, "offer_ids": [10 * self.n], "campaign_id": self.n, "alias": alias,
                "tracking_url": f"https://tkr.example/{alias}?fb=1"}


@pytest.fixture
def kt(monkeypatch):
    fake = FakeKeitaro()
    monkeypatch.setattr(keitaro, "create_tracking_link", fake)
    return fake


def _body(**changes):
    body = {"account": "Demo", "country": "Chile", "landing_urls": list(URLS), "brand": "AssetOne",
            "domain_id": "230", "requester_id": "1005", "source": "manual"}
    body.update(changes)
    return body


def _client():
    return TestClient(web_app.app, base_url="http://127.0.0.1")


# --------------------------------------------------------------- validation --

@pytest.mark.parametrize("changes, message", [
    ({"landing_urls": []}, "between 1 and 10"),
    ({"landing_urls": [f"https://lp.root.example/{i}" for i in range(11)]}, "between 1 and 10"),
    ({"landing_urls": ["ftp://lp.root.example/a"]}, "absolute http"),
    ({"landing_urls": ["lp.root.example/a"]}, "absolute http"),
    ({"landing_urls": ["javascript:alert(1)"]}, "absolute http"),
    ({"landing_urls": ["https://user:pw@lp.root.example/a"]}, "absolute http"),
    ({"landing_urls": ["https://lp.root.example:8443/a"]}, "custom port"),
    ({"landing_urls": "not a url"}, "absolute http"),
    ({"landing_urls": {"a": 1}}, "between 1 and 10"),
    ({"brand": "  "}, "asset"),
    ({"domain_id": "x"}, "tracking domain"),
    ({"country": "Atlantis"}, "Unknown country"),
    ({"account": ""}, "Facebook account"),
    ({"requester_id": ""}, "Campaign Manager"),
    ({"requester_id": "Somebody Else"}, "no Keitaro setup"),
    ({"source": "other"}, "source"),
])
def test_manual_link_validates_urls_and_count(cfg, kt, changes, message):
    with pytest.raises(keitaro.ValidationError, match=message):
        keitaro_links.create_link(_body(**changes))
    assert kt.calls == []
    assert keitaro_links.list_links() == []  # nothing pending was left behind


def test_urls_are_cleaned_deduplicated_and_typed_lines_accepted(cfg, kt):
    text = "  https://lp.root.example/a#top \n\nhttps://lp.root.example/a\nHTTPS://LP.root.example/b  \n"
    out = keitaro_links.create_link(_body(landing_urls=text))
    assert kt.calls[0][3] == ["https://lp.root.example/a", "https://lp.root.example/b"]
    assert out["urls"] == kt.calls[0][3] and out["existing"] is False


# ------------------------------------------------------------------- dedup --

def test_repeat_press_returns_the_saved_link_without_keitaro(cfg, kt):
    first = keitaro_links.create_link(_body())
    assert first["tracking_url"] == "https://tkr.example/Alias001?fb=1" and first["existing"] is False
    assert first["name"] == "Facebook_DD_LATAM - Global - FacebookDemo - All Brands - ES - AssetOne - CL - All"
    again = keitaro_links.create_link(_body(landing_urls=list(reversed(URLS))))  # order does not matter
    assert again["existing"] is True and again["tracking_url"] == first["tracking_url"]
    assert len(kt.calls) == 1
    # another asset for the same landings: the existing link, and it says so (A4)
    other = keitaro_links.create_link(_body(brand="AssetTwo"))
    assert other["existing"] is True and other["campaign_id"] == first["campaign_id"]
    assert "already exists" in other["note"] and "Create a new link" in other["note"]
    assert len(kt.calls) == 1
    # a different manager, domain, country or URL set is another link
    keitaro_links.create_link(_body(domain_id="231"))
    keitaro_links.create_link(_body(landing_urls=URLS[:1]))
    keitaro_links.create_link(_body(country="Peru"))
    assert len(kt.calls) == 4


def test_two_quick_presses_create_one_campaign(cfg, kt):
    kt.gate = threading.Event()
    results, errors = [], []

    def press():
        try:
            results.append(keitaro_links.create_link(_body()))
        except keitaro.ValidationError as exc:
            errors.append(exc)

    first = threading.Thread(target=press)
    first.start()
    for _ in range(200):
        if kt.calls:
            break
        time.sleep(0.01)
    press()  # the second press while Keitaro still works on the first
    kt.gate.set()
    first.join(5)
    assert len(kt.calls) == 1 and len(results) == 1
    assert len(errors) == 1 and isinstance(errors[0], keitaro_links.LinkBusy)
    assert "already being created" in str(errors[0])


def test_unsaved_link_is_saved_on_next_press(cfg, kt, monkeypatch):
    real = keitaro_links._write_rows
    state = {"writes": 0}

    def flaky(rows):
        state["writes"] += 1
        if state["writes"] > 1:  # the pending row is written, the finished one is not
            raise OSError("disk full")
        return real(rows)

    monkeypatch.setattr(keitaro_links, "_write_rows", flaky)
    with pytest.raises(keitaro.KeitaroError, match=r"Campaign 1 was created \(https://tkr.example/Alias001.*"
                                                  r"could not be saved here. Press the button again"):
        keitaro_links.create_link(_body())
    monkeypatch.setattr(keitaro_links, "_write_rows", real)
    out = keitaro_links.create_link(_body())
    assert out["campaign_id"] == 1 and len(kt.calls) == 1
    assert [r["status"] for r in keitaro_links.list_links()] == ["done"]


def test_restart_keeps_dedup(cfg, kt):
    keitaro_links.create_link(_body())
    keitaro_links._BUSY.clear()
    keitaro_links._UNSAVED.clear()  # a restart forgets everything in memory
    assert keitaro_links.create_link(_body())["existing"] is True
    assert len(kt.calls) == 1
    stored = json.loads((cfg / "keitaro_links.json").read_text(encoding="utf-8"))
    assert [r["tracking_url"] for r in stored["links"]] == ["https://tkr.example/Alias001?fb=1"]


def _stale_pending(cfg, minutes):
    row = keitaro_links._new_row(keitaro_links.normalize_link_request(_body()), "Campaign X", "pending")
    row["created_at"] = row["updated_at"] = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    keitaro_links._write_rows([row])
    return row


def test_pending_row_after_restart_warns_instead_of_creating_again(cfg, kt):
    _stale_pending(cfg, 5)
    with pytest.raises(keitaro_links.LinkMaybeExists, match="may already exist in Keitaro.*Campaign X.*Create a new link"):
        keitaro_links.create_link(_body())
    assert kt.calls == []
    out = keitaro_links.create_link({**_body(), "force": True})
    assert out["existing"] is False and len(kt.calls) == 1


def test_second_process_sees_pending_row(cfg, kt):
    _stale_pending(cfg, 0)  # another ACL process is creating it right now
    with pytest.raises(keitaro_links.LinkBusy, match="already being created"):
        keitaro_links.create_link(_body())
    assert kt.calls == []


def test_failed_keitaro_call_leaves_no_pending_row(cfg, kt):
    kt.fail = keitaro.KeitaroError("Keitaro refused the request (HTTP 500): boom")
    with pytest.raises(keitaro.KeitaroError, match="HTTP 500"):
        keitaro_links.create_link(_body())
    assert keitaro_links.list_links() == []
    kt.fail = None
    assert keitaro_links.create_link(_body())["existing"] is False


def test_force_creates_a_new_link_and_keeps_the_old_row(cfg, kt):
    first = keitaro_links.create_link(_body())
    second = keitaro_links.create_link({**_body(), "force": True})
    assert second["campaign_id"] != first["campaign_id"] and len(kt.calls) == 2
    assert [r["campaign_id"] for r in keitaro_links.list_links()] == [1, 2]
    # the next ordinary press returns the newest link
    assert keitaro_links.create_link(_body())["campaign_id"] == 2


def test_second_link_same_name_gets_a_suffix(cfg, kt):
    base = "Facebook_DD_LATAM - Global - FacebookDemo - All Brands - ES - AssetOne - CL - All"
    keitaro_links.create_link(_body())
    keitaro_links.create_link(_body(domain_id="231"))  # same name parts, another link
    keitaro_links.create_link({**_body(), "force": True})
    assert [c[2] for c in kt.calls] == [base, base + " #2", base + " #3"]


def test_name_used_by_an_older_generate_record_is_not_reused(cfg, kt):
    base = "Facebook_DD_LATAM - Global - FacebookDemo - All Brands - ES - AssetOne - CL - All"
    limited_qa.save_request({"request_id": RID, "status": "succeeded", "result_urls": ["https://x.root.example/a"],
                             "target_domain": "root.example", "country": "Chile", "facebook_account": "Demo",
                             "requester_id": "Alex Alpha", "keitaro": {"name": base, "campaign_id": 9}})
    keitaro_links.create_link(_body())
    assert kt.calls[0][2] == base + " #2"


# ------------------------------------------- generated source (one store) --

def _ready_record(**changes):
    row = {"request_id": RID, "status": "succeeded", "result_urls": list(URLS), "target_domain": "root.example",
           "country": "Chile", "facebook_account": "Demo", "requester_id": "Alex Alpha",
           "created_at": "2026-12-10T10:00:00+00:00"}
    row.update(changes)
    return limited_qa.save_request(row)


def test_late_lqa_success_after_manual_link_creates_no_second_campaign(cfg, kt, monkeypatch):
    _lqa_env(monkeypatch)
    manual = keitaro_links.create_link(_body())
    _ready_record()  # n8n answered late: the same landings are ready
    record = limited_qa.create_tracking_link(RID, "AssetOne", "230", "1005")
    assert len(kt.calls) == 1
    assert record["keitaro"]["campaign_id"] == manual["campaign_id"]
    assert record["keitaro"]["tracking_url"] == manual["tracking_url"]


def test_generated_link_is_written_to_the_store_and_repaired_on_the_next_press(cfg, kt, monkeypatch):
    _ready_record()
    real = limited_qa.save_request
    monkeypatch.setattr(limited_qa.time, "sleep", lambda s: None)
    monkeypatch.setattr(limited_qa, "save_request", lambda rec: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(keitaro.KeitaroError, match="could not be saved here"):
        limited_qa.create_tracking_link(RID, "AssetOne", "230")
    monkeypatch.setattr(limited_qa, "save_request", real)
    limited_qa._KEITARO_UNSAVED.clear()  # a restart: only the link store remembers it
    record = limited_qa.create_tracking_link(RID, "AssetOne", "230")
    assert record["keitaro"]["campaign_id"] == 1 and len(kt.calls) == 1
    rows = keitaro_links.list_links()
    assert [(r["source"], r["request_id"]) for r in rows] == [("generated", RID)]


def test_manual_route_with_generated_source_copies_the_link_to_the_record(cfg, kt, monkeypatch):
    _lqa_env(monkeypatch)
    _ready_record()
    reply = _client().post("/api/keitaro/tracking-link", json=_body(source="generated", request_id=RID))
    assert reply.status_code == 200, reply.text
    assert limited_qa.get_request(RID)["keitaro"]["tracking_url"] == reply.json()["tracking_url"]
    # typed URLs that differ from the record stay a manual link, the record is not touched
    _ready_record(request_id=str(uuid.uuid4()))
    other = _client().post("/api/keitaro/tracking-link",
                           json=_body(source="generated", request_id=RID, landing_urls=URLS[:1]))
    assert other.status_code == 200
    assert limited_qa.get_request(RID)["keitaro"]["tracking_url"] == reply.json()["tracking_url"]


# ---------------------------------------------------------- API decoupling --

def test_keitaro_domains_work_without_lp_duplication_config(cfg, monkeypatch):
    monkeypatch.setattr(keitaro, "list_tracking_domains",
                        lambda rid, scope="team": [{"id": 230, "name": "tkr.example", "group": "", "own": True}])
    reply = _client().get("/api/keitaro/domains", params={"requester_id": "1005", "all": "1"})
    assert reply.status_code == 200 and reply.json()["domains"][0]["id"] == 230


def test_manual_tracking_link_works_while_n8n_is_down(cfg, kt, monkeypatch):
    _lqa_env(monkeypatch)

    def down(*a, **kw):
        raise requests.ReadTimeout("n8n hangs")

    monkeypatch.setattr(limited_qa.LimitedQaClient, "submit", down)
    monkeypatch.setattr(limited_qa.LimitedQaClient, "status", down)
    _ready_record(status="unknown", result_urls=[])
    reply = _client().post("/api/keitaro/tracking-link", json=_body())
    assert reply.status_code == 200, reply.text
    assert reply.json()["tracking_url"] == "https://tkr.example/Alias001?fb=1"
    assert [c[3] for c in kt.calls] == [URLS]


def test_manual_tracking_link_without_keitaro_config_is_503_and_names_keitaro(cfg, monkeypatch):
    monkeypatch.delenv(keitaro.URL_ENV)
    monkeypatch.delenv(keitaro.KEY_ENV)
    reply = _client().post("/api/keitaro/tracking-link", json=_body())
    assert reply.status_code == 503 and "Keitaro is not configured" in reply.json()["error"]
    assert keitaro_links.list_links() == []
    assert _client().get("/api/keitaro/domains", params={"requester_id": "1005"}).status_code == 503


def test_generated_link_route_needs_only_keitaro_config(cfg, kt):
    _ready_record()  # LP duplication is not configured on this machine
    reply = _client().post(f"/api/limited-qa/requests/{RID}/tracking-link",
                           json={"brand": "AssetOne", "domain_id": 230, "requester_id": "1005"})
    assert reply.status_code == 200, reply.text
    assert reply.json()["keitaro"]["tracking_url"] == "https://tkr.example/Alias001?fb=1"


@pytest.mark.parametrize("answer, status", [
    (keitaro_links.LinkBusy("The tracking link is already being created."), 409),
    (keitaro.ValidationError("Choose a tracking domain."), 400),
    (keitaro.KeitaroError("Keitaro is unreachable (ConnectTimeout)."), 502),
])
def test_manual_route_errors(cfg, monkeypatch, answer, status):
    def fail(data):
        raise answer

    monkeypatch.setattr(keitaro_links, "create_link", fail)
    reply = _client().post("/api/keitaro/tracking-link", json=_body())
    assert reply.status_code == status and reply.json()["error"] == str(answer)
    assert _client().post("/api/keitaro/tracking-link", json=[1]).status_code == 400


def test_maybe_exists_answer_offers_a_new_link(cfg, kt):
    _stale_pending(cfg, 5)
    reply = _client().post("/api/keitaro/tracking-link", json=_body())
    assert reply.status_code == 409 and reply.json()["can_force"] is True


def test_keitaro_routes_do_not_use_the_default_pool(cfg, kt, monkeypatch):
    """R7: the shared asyncio.to_thread pool is blocked; the Keitaro routes still answer."""
    import asyncio

    async def blocked(*a, **kw):
        raise AssertionError("the Keitaro routes must not use asyncio.to_thread")

    monkeypatch.setattr(asyncio, "to_thread", blocked)
    monkeypatch.setattr(keitaro, "list_tracking_domains", lambda rid, scope="team": [])
    client = _client()
    assert client.get("/api/keitaro/domains", params={"requester_id": "1005", "all": "1"}).status_code == 200
    assert client.post("/api/keitaro/tracking-link", json=_body()).status_code == 200
    _ready_record(request_id=RID, result_urls=URLS[:1])
    assert client.post(f"/api/limited-qa/requests/{RID}/tracking-link",
                       json={"brand": "AssetOne", "domain_id": 230, "requester_id": "1005"}).status_code == 200


def test_keitaro_domains_answer_while_n8n_post_hangs(cfg, monkeypatch):
    """A1: several hung LP-duplication submits never hold the Keitaro routes."""
    _lqa_env(monkeypatch)
    release = threading.Event()
    started = []

    def hang(self, payload):
        started.append(threading.current_thread().name)
        release.wait(10)
        raise requests.ReadTimeout("late")

    monkeypatch.setattr(limited_qa.LimitedQaClient, "submit", hang)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: ["Alex Alpha"])
    kt_threads = []
    monkeypatch.setattr(keitaro, "list_tracking_domains",
                        lambda rid, scope="team": kt_threads.append(threading.current_thread().name) or [])
    client = _client()
    posts = []
    try:
        for i in range(6):
            body = {"source_urls": [f"https://src.example/{i}"], "target_domain": f"root{i}.example",
                    "country": "Chile", "facebook_account": f"Demo{i}", "requester_id": "Alex Alpha"}
            t = threading.Thread(target=lambda b=body: posts.append(client.post("/api/limited-qa/requests", json=b)))
            t.start()
        for _ in range(1000):
            if len(started) >= 2:
                break
            time.sleep(0.01)
        assert len(started) == 2  # both send threads hang; the other sends wait for them
        began = time.monotonic()
        reply = client.get("/api/keitaro/domains", params={"requester_id": "1005", "all": "1"})
        assert reply.status_code == 200 and time.monotonic() - began < 2
        # the sends hang in their own two threads, the Keitaro route answers from its own pool
        assert all(name.startswith("acl-lqa-send") for name in started)
        assert kt_threads and all(name.startswith("acl-keitaro") for name in kt_threads)
    finally:
        release.set()
    for _ in range(500):
        if len(posts) == 6:
            break
        time.sleep(0.01)
    assert len(posts) == 6


def test_keitaro_enabled_global_follows_keitaro_config(cfg, monkeypatch):
    assert web_app.templates.env.globals["keitaro_enabled"]() is True
    monkeypatch.delenv(keitaro.URL_ENV)
    assert web_app.templates.env.globals["keitaro_enabled"]() is False


def test_late_n8n_answer_goes_unknown_running_succeeded_then_links(cfg, kt, monkeypatch):
    """A11: the intake answers only after the read timeout; later status polls say running, then succeeded."""
    _lqa_env(monkeypatch)
    answers = [{"status": "running"},
               {"status": "succeeded", "result_urls": list(URLS), "completed_at": "2026-12-10T10:03:00+00:00"}]

    def late(self, payload):
        raise limited_qa.LimitedQaUpstreamError(limited_qa.submit_failure_text(requests.ReadTimeout("late")),
                                                ambiguous=True)

    monkeypatch.setattr(limited_qa.LimitedQaClient, "submit", late)
    monkeypatch.setattr(limited_qa.LimitedQaClient, "status", lambda self, rid: dict(answers.pop(0)))
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: ["Alex Alpha"])
    client = _client()
    sent = client.post("/api/limited-qa/requests", json={
        "source_urls": ["https://src.example/a"], "target_domain": "root.example", "country": "Chile",
        "facebook_account": "Demo", "requester_id": "Alex Alpha"})
    assert sent.status_code == 202 and sent.json()["status"] == "unknown"
    assert "did not answer within 35 s" in sent.json()["error"]
    rid = sent.json()["request_id"]
    for expected in ("running", "succeeded"):
        web_app._lqa_forget_status(rid)
        polled = client.get(f"/api/limited-qa/requests/{rid}")
        assert polled.status_code == 200 and polled.json()["status"] == expected
    assert limited_qa.get_request(rid)["result_urls"] == URLS
    reply = client.post("/api/keitaro/tracking-link", json=_body(source="generated", request_id=rid))
    assert reply.status_code == 200 and limited_qa.get_request(rid)["keitaro"]["campaign_id"] == 1


@pytest.mark.parametrize("failure", ["timeout", "gateway", "bad_json"])
def test_campaign_post_uncertain_does_not_repeat(cfg, monkeypatch, failure):
    import requests

    sent = []
    monkeypatch.setattr(keitaro, "list_tracking_domains", lambda *a, **k: [{"id": 230, "name": "t.example"}])
    monkeypatch.setattr(keitaro, "traffic_source_id", lambda *a: 1)

    def respond(method, url, **kwargs):
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"id": 123}'
        if url.endswith("/campaigns"):
            sent.append(kwargs["json"]["name"])
            if failure == "timeout":
                raise requests.Timeout("private details")
            response.status_code = 502 if failure == "gateway" else 200
            response._content = b"private details"
        return response

    monkeypatch.setattr(requests, "request", respond)
    for _ in range(2):
        reply = _client().post("/api/keitaro/tracking-link", json=_body())
        assert reply.status_code == 409
        assert reply.json()["can_force"] is True
        assert sent[0] in reply.json()["error"]
        assert "private details" not in reply.text
        assert keitaro_links.list_links()[0]["status"] == "uncertain"
    assert len(sent) == 1


@pytest.mark.parametrize("where", ["machine_file_lock", "_write_rows", "_read_rows"])
def test_link_reservation_failure_is_local(cfg, kt, monkeypatch, where):
    def fail(*args):
        raise OSError("private details")

    monkeypatch.setattr(keitaro_links, where, fail)
    reply = _client().post("/api/keitaro/tracking-link", json=_body())
    assert "local link history" in reply.json()["error"]
    assert "private details" not in reply.text
    assert kt.calls == []
