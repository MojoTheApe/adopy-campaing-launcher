"""ACL-3225: an LP request, its reuse, the busy lock and the Keitaro link are keyed by account + country.

No network: the n8n client and Keitaro are fakes. Made-up accounts and example domains only.
"""
from __future__ import annotations

import threading

import pytest

# ACL-3164: the DEV Campaign Manager list comes from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")
from fastapi.testclient import TestClient

from src.web import app as web_app
from src.web import limited_qa
from tests.test_limited_qa import KNOWN_CMS, StubClient, enable, submission

ACCOUNT = "Acct One"
SOURCES = ["https://source.example/a"]


def _row(country="Mexico", status=None, **overrides):
    value = submission(**{"facebook_account": ACCOUNT, "country": country, "target_domain": "one.example",
                          "source_urls": list(SOURCES), **overrides})
    row = limited_qa.normalize_submission(value, known_requesters=KNOWN_CMS)
    row = {**row, "payload": dict(row)}
    return row


def _reserve(country="Mexico", **overrides):
    return limited_qa.reserve_submission(_row(country, **overrides))


def _mark(rid, status, **changes):
    row = limited_qa.get_request(rid)
    return limited_qa.save_request({**row, "status": status, **changes})


@pytest.fixture(autouse=True)
def _dev(monkeypatch):
    enable(monkeypatch)
    limited_qa._KEITARO_BUSY.clear()
    limited_qa._KEITARO_UNSAVED.clear()
    yield


# ── T1: country_key and reserve_submission ────────────────────────────────────────────────────


def test_country_key_normalizes_names_and_codes():
    assert limited_qa.country_key("Mexico") == limited_qa.country_key(" mexico ") == limited_qa.country_key("MX") == "MX"
    assert limited_qa.country_key("Atlantis") == "atlantis"
    assert limited_qa.country_key(None) == "" and limited_qa.country_key("") == ""
    assert limited_qa.country_key("United  States") == limited_qa.country_key("US")


def test_country_key_matches_keitaro_aliases():
    assert limited_qa.country_key("UAE") == limited_qa.country_key("United Arab Emirates") == "AE"
    assert limited_qa.country_key("KSA") == limited_qa.country_key("Saudi Arabia") == "SA"


def test_finished_country_a_does_not_reuse_for_country_b():
    a, dup = _reserve("Mexico")
    assert dup is False
    _mark(a["request_id"], "succeeded", result_urls=["https://one.example/a"])
    b, dup = _reserve("Germany")
    assert dup is False and b["request_id"] != a["request_id"]
    assert {limited_qa.country_key(r["country"]) for r in limited_qa.list_requests()} == {"MX", "DE"}


def test_running_country_a_does_not_block_country_b():
    a, _ = _reserve("Mexico")
    _mark(a["request_id"], "running")
    b, dup = _reserve("Germany", source_urls=["https://source.example/other"])
    assert dup is False and b["request_id"] != a["request_id"]


def test_same_account_and_country_still_busy_or_reused():
    a, _ = _reserve("Mexico")
    _mark(a["request_id"], "running")
    with pytest.raises(limited_qa.LimitedQaBusyError, match="account and country"):
        _reserve("Mexico", source_urls=["https://source.example/other"])
    again, dup = _reserve("Mexico")
    assert dup is True and again["request_id"] == a["request_id"]


def test_country_name_and_code_are_one_key():
    a, _ = _reserve("Mexico")
    again, dup = _reserve("MX")
    assert dup is True and again["request_id"] == a["request_id"]


def test_legacy_rows_without_environment_keep_the_country_key():
    row = _row("Mexico")
    row.pop("environment", None)
    legacy = limited_qa.save_request({**row, "status": "running", "created_at": "2026-12-01T10:00:00+00:00"})
    assert "environment" not in limited_qa.get_request(legacy["request_id"])
    with pytest.raises(limited_qa.LimitedQaBusyError):
        _reserve("Mexico", source_urls=["https://source.example/other"])
    other, dup = _reserve("Germany", source_urls=["https://source.example/other"])
    assert dup is False


def test_other_environment_row_is_never_busy_per_country():
    row = _row("Mexico")
    limited_qa.save_request({**row, "environment": "prod", "status": "running",
                             "created_at": "2026-12-01T10:00:00+00:00"})
    fresh, dup = _reserve("Mexico", source_urls=["https://source.example/other"])
    assert dup is False


def test_standalone_request_without_account_is_never_reused():
    first, dup1 = limited_qa.reserve_submission(_row(facebook_account=None))
    second, dup2 = limited_qa.reserve_submission(_row(facebook_account=None))
    assert (dup1, dup2) == (False, False) and first["request_id"] != second["request_id"]


def _race(rows):
    results, errors = [], []
    barrier = threading.Barrier(len(rows))

    def press(row):
        barrier.wait()
        try:
            results.append(limited_qa.reserve_submission(row))
        except Exception as exc:  # noqa: BLE001 — collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=press, args=(row,)) for row in rows]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not errors, errors
    return results


def test_two_quick_presses_same_country_one_request():
    row = _row("Mexico")
    results = _race([dict(row), {**row, "request_id": _row("Mexico")["request_id"]}])
    assert sorted(dup for _, dup in results) == [False, True]
    assert len(limited_qa.list_requests()) == 1


def test_two_quick_presses_two_countries_two_requests():
    results = _race([_row("Mexico"), _row("Germany")])
    assert [dup for _, dup in results] == [False, False]
    assert len(limited_qa.list_requests()) == 2


def test_restart_keeps_one_request_per_country():
    a, _ = _reserve("Mexico")
    b, _ = _reserve("Germany")
    # a restart: module state is gone, the history is on disk
    limited_qa._KEITARO_BUSY.clear()
    limited_qa._KEITARO_UNSAVED.clear()
    limited_qa._HISTORY_WARNED = None
    again_a, dup_a = _reserve("Mexico")
    again_b, dup_b = _reserve("Germany")
    assert (dup_a, dup_b) == (True, True)
    assert (again_a["request_id"], again_b["request_id"]) == (a["request_id"], b["request_id"])
    assert len(limited_qa.list_requests()) == 2


# ── T2: the submit route and the public rows ──────────────────────────────────────────────────


class Stub(StubClient):
    def __init__(self):
        super().__init__()
        self.answers = {}

    def status(self, request_id):
        return self.answers.get(request_id, {"request_id": request_id, "status": "running"})


@pytest.fixture
def api(monkeypatch):
    stub = Stub()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: KNOWN_CMS)
    return stub, TestClient(web_app.app, base_url="http://127.0.0.1:9090")


def _body(country, sources=SOURCES):
    return submission(facebook_account=ACCOUNT, country=country, target_domain="one.example", source_urls=list(sources))


def test_submit_country_b_after_finished_a_sends_a_new_request(api):
    stub, client = api
    a = client.post("/api/limited-qa/requests", json=_body("Mexico"))
    assert a.status_code == 202
    stub.answers[a.json()["request_id"]] = {"request_id": a.json()["request_id"], "status": "succeeded",
                                           "result_urls": ["https://one.example/a"]}
    assert client.get(f"/api/limited-qa/requests/{a.json()['request_id']}").json()["status"] == "succeeded"
    b = client.post("/api/limited-qa/requests", json=_body("Germany"))
    assert b.status_code == 202 and "duplicate_of_existing" not in b.json()
    assert b.json()["request_id"] != a.json()["request_id"] and len(stub.submissions) == 2


def test_submit_country_b_while_a_runs_is_not_409(api):
    stub, client = api
    a = client.post("/api/limited-qa/requests", json=_body("Mexico"))
    assert a.status_code == 202
    assert client.post("/api/limited-qa/requests", json=_body("Germany", ["https://source.example/b"])).status_code == 202
    busy = client.post("/api/limited-qa/requests", json=_body("Mexico", ["https://source.example/c"]))
    assert busy.status_code == 409 and busy.json() == {
        "error": "A request for this account and country is in progress. Wait until it finishes.", "busy": True}
    again = client.post("/api/limited-qa/requests", json=_body("Mexico"))
    assert again.status_code == 200 and again.json()["duplicate_of_existing"] is True
    assert len(stub.submissions) == 2


def test_public_rows_carry_country_key(api):
    _, client = api
    a = client.post("/api/limited-qa/requests", json=_body("Mexico")).json()
    assert a["country_key"] == "MX"
    assert client.get("/api/limited-qa/requests").json()["requests"][0]["country_key"] == "MX"
    assert client.get(f"/api/limited-qa/requests/{a['request_id']}").json()["country_key"] == "MX"


def test_stale_status_answer_of_a_does_not_busy_country_b(api):
    """A slow poll of A saves A as running after it finished: only A's country is busy again."""
    stub, client = api
    a = client.post("/api/limited-qa/requests", json=_body("Mexico")).json()
    stale = limited_qa.get_request(a["request_id"])
    stub.answers[a["request_id"]] = {"request_id": a["request_id"], "status": "succeeded",
                                     "result_urls": ["https://one.example/a"]}
    assert client.get(f"/api/limited-qa/requests/{a['request_id']}").json()["status"] == "succeeded"
    limited_qa.save_request({**stale, "status": "running"})  # the late answer lands
    b = client.post("/api/limited-qa/requests", json=_body("Germany", ["https://source.example/b"]))
    assert b.status_code == 202 and b.json()["country_key"] == "DE"
    again_a = client.post("/api/limited-qa/requests", json=_body("Mexico", ["https://source.example/c"]))
    assert again_a.status_code == 409 and again_a.json()["busy"] is True
    assert len(stub.submissions) == 2


# ── T3: a Keitaro link per country, and the duplicate-name refusal ────────────────────────────

from src.keitaro import client as keitaro  # noqa: E402
from src.web import keitaro_links  # noqa: E402
from tests.test_acl3177_keitaro_manual_link import FakeKeitaro  # noqa: E402

SAME_URLS = ["https://one.example/lp/a"]
NAME_TAKEN = "Keitaro refused the request (HTTP 422): Name has already been taken"


@pytest.fixture
def kt(monkeypatch):
    monkeypatch.setenv(keitaro.URL_ENV, "https://kt.example/admin_api/v1")
    monkeypatch.setenv(keitaro.KEY_ENV, "k" * 32)
    monkeypatch.setattr(keitaro_links, "_pause", lambda s: None)
    keitaro_links._BUSY.clear()
    keitaro_links._UNSAVED.clear()
    fake = FakeKeitaro()
    monkeypatch.setattr(keitaro, "create_tracking_link", fake)
    return fake


def _ready(country):
    rec, _ = _reserve(country)
    return _mark(rec["request_id"], "succeeded", result_urls=list(SAME_URLS))


def _link_body(**changes):
    body = {"account": ACCOUNT, "country": "Mexico", "landing_urls": list(SAME_URLS), "brand": "AssetOne",
            "domain_id": "230", "requester_id": "1005", "source": "manual"}
    body.update(changes)
    return body


def _done_rows():
    return [r for r in keitaro_links._read_rows() if r.get("status") == "done"]


def test_create_tracking_link_for_country_b_makes_its_own_campaign(kt):
    a, b = _ready("Mexico"), _ready("Germany")
    link_a = limited_qa.create_tracking_link(a["request_id"], "AssetOne", "230", "1005")["keitaro"]
    link_b = limited_qa.create_tracking_link(b["request_id"], "AssetOne", "230", "1005")["keitaro"]
    assert len(kt.calls) == 2
    assert link_b["tracking_url"] != link_a["tracking_url"]
    assert limited_qa.get_request(a["request_id"])["keitaro"]["tracking_url"] == link_a["tracking_url"]
    assert link_b["name"].endswith("- DE - All") and link_a["name"].endswith("- MX - All")


def test_generate_route_for_country_b_never_returns_country_a_link(kt):
    a, b = _ready("Mexico"), _ready("Germany")
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    first = client.post(f"/api/limited-qa/requests/{a['request_id']}/tracking-link",
                        json={"brand": "AssetOne", "domain_id": "230", "requester_id": "1005"})
    second = client.post(f"/api/limited-qa/requests/{b['request_id']}/tracking-link",
                         json={"brand": "AssetOne", "domain_id": "230", "requester_id": "1005"})
    assert first.status_code == second.status_code == 200
    assert second.json()["keitaro"]["campaign_id"] != first.json()["keitaro"]["campaign_id"]


def test_new_link_same_account_and_country_creates_another(kt):
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    first = client.post("/api/keitaro/tracking-link", json=_link_body()).json()
    again = client.post("/api/keitaro/tracking-link", json=_link_body(force=True))
    assert again.status_code == 200
    body = again.json()
    assert body["existing"] is False and body["tracking_url"] != first["tracking_url"]
    done = _done_rows()
    assert len(done) == 2 and done[0]["key"] == done[1]["key"] and done[1]["name"].endswith(" #2")


def test_duplicate_name_refusal_is_clear_and_keeps_link(kt):
    a = _ready("Mexico")
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    made = client.post(f"/api/limited-qa/requests/{a['request_id']}/tracking-link",
                       json={"brand": "AssetOne", "domain_id": "230", "requester_id": "1005"}).json()
    before_rows = _done_rows()
    kt.fail = keitaro.KeitaroError(NAME_TAKEN)
    refused = client.post("/api/keitaro/tracking-link", json=_link_body(
        force=True, source="generated", request_id=a["request_id"]))
    assert refused.status_code == 409
    body = refused.json()
    assert body["name_taken"] is True and "Your existing link is kept" in body["error"]
    assert "already has a campaign or offer named" in body["error"]
    assert _done_rows() == before_rows
    assert not [r for r in keitaro_links._read_rows() if r.get("status") == "pending"]
    assert limited_qa.get_request(a["request_id"])["keitaro"] == made["keitaro"]


def test_other_keitaro_error_on_force_says_link_is_kept(kt):
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    client.post("/api/keitaro/tracking-link", json=_link_body())
    before_rows = _done_rows()
    kt.fail = keitaro.KeitaroError("Keitaro refused the request (HTTP 502): bad gateway")
    refused = client.post("/api/keitaro/tracking-link", json=_link_body(force=True))
    assert refused.status_code == 502 and refused.json()["error"].endswith("Your existing link is kept.")
    assert _done_rows() == before_rows


def test_name_refusal_without_force_has_no_kept_text(kt):
    kt.fail = keitaro.KeitaroError(NAME_TAKEN)
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    refused = client.post("/api/keitaro/tracking-link", json=_link_body())
    assert refused.status_code == 409 and refused.json()["name_taken"] is True
    assert "existing link is kept" not in refused.json()["error"]


def test_name_refusal_on_the_generate_route_is_400(kt):
    a = _ready("Mexico")
    kt.fail = keitaro.KeitaroError(NAME_TAKEN)
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    refused = client.post(f"/api/limited-qa/requests/{a['request_id']}/tracking-link",
                          json={"brand": "AssetOne", "domain_id": "230", "requester_id": "1005"})
    assert refused.status_code == 400 and "already has a campaign or offer named" in refused.json()["error"]
    assert "keitaro" not in limited_qa.get_request(a["request_id"])
    assert not [r for r in keitaro_links._read_rows() if r.get("status") == "pending"]


@pytest.mark.parametrize("text", [
    "Keitaro refused the request (HTTP 422): Name has already been taken",
    "Keitaro refused the request (HTTP 422): name: This value is already used.",
    "Keitaro refused the request (HTTP 400): Campaign with this name already exists",
    "Keitaro refused the request (HTTP 422): name must be unique",
    "Keitaro refused the request (HTTP 409): Duplicate name",
])
def test_used_name_texts_are_name_taken(text):
    shown = keitaro_links._refusal(keitaro.KeitaroError(text), "Camp", force=True)
    assert isinstance(shown, keitaro_links.LinkNameTaken)


@pytest.mark.parametrize("text", [
    "Keitaro refused the request (HTTP 422): Domain name does not exist",
    "Keitaro refused the request (HTTP 422): Offer name is invalid",
    "Keitaro refused the request (HTTP 404): Group name not found",
    "Keitaro refused the request (HTTP 500): internal error",
    "Keitaro refused the request (HTTP 422): campaign already exists for this alias",
])
def test_other_refusals_are_not_name_taken(text):
    shown = keitaro_links._refusal(keitaro.KeitaroError(text), "Camp", force=False)
    assert not isinstance(shown, keitaro_links.LinkNameTaken) and str(shown) == text


@pytest.mark.parametrize("error, status", [
    (keitaro.ValidationError("The landing URL is not valid."), 400),
    (keitaro.NotConfigured("Keitaro is not configured on this machine."), 503),
])
def test_validation_error_on_force_stays_400(kt, error, status):
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    client.post("/api/keitaro/tracking-link", json=_link_body())
    kt.fail = error
    refused = client.post("/api/keitaro/tracking-link", json=_link_body(force=True))
    assert refused.status_code == status and refused.json()["error"] == str(error)


def test_repeat_press_country_b_returns_saved_b_link(kt):
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    client.post("/api/keitaro/tracking-link", json=_link_body(country="Mexico"))
    b = client.post("/api/keitaro/tracking-link", json=_link_body(country="Germany")).json()
    again = client.post("/api/keitaro/tracking-link", json=_link_body(country="Germany")).json()
    assert again["existing"] is True and again["tracking_url"] == b["tracking_url"] and len(kt.calls) == 2


def test_name_refusal_keeps_the_rollback_leftovers_in_the_text(caplog):
    text = ("Keitaro refused the request (HTTP 422): Name has already been taken. Could not remove: offer 123. "
            "Remove them in Keitaro.")
    with caplog.at_level("WARNING"):
        shown = keitaro_links._refusal(keitaro.KeitaroError(text), "Camp", force=False)
    assert isinstance(shown, keitaro_links.LinkNameTaken)
    assert "offer 123" in str(shown) and "'Create tracking link'" in str(shown)
    assert "already been taken" in caplog.text


def test_map_keys_are_read_as_country_keys():
    from src.meta_campaign_agent.ad_account_map import parse_tracking_links

    assert parse_tracking_links('{"mx": "https://a.example/1", "Germany": "https://b.example/2"}') == {
        "MX": "https://a.example/1", "DE": "https://b.example/2"}
    # review S2: one country named twice with different links is unreadable (a rewrite would lose one)
    assert parse_tracking_links('{"MX": "https://a.example/1", "Mexico": "https://c.example/3"}') is None
    assert parse_tracking_links('{"MX": "https://a.example/1", "Mexico": " https://a.example/1"}') == {
        "MX": "https://a.example/1"}
