"""ACL-3083: Keitaro alias for accounts named "<code> - <name>" and a named error for bad names (no network)."""
import json
import re
import sys
import uuid
from pathlib import Path

import pytest

from tests.conftest import GENERIC_CM_NAMES, write_cm_map
from fastapi.testclient import TestClient

# ACL-3164: Keitaro and DEV Campaign Manager names come from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.keitaro import client as k  # noqa: E402
from src.web import app as web_app  # noqa: E402
from src.web import limited_qa  # noqa: E402

RID, RID_OK, RID_FAIL = (str(uuid.uuid4()) for _ in range(3))
LINK = {"offer_id": 1, "offer_ids": [1], "campaign_id": 2, "alias": "AbCd1234",
        "tracking_url": "https://t.example/AbCd1234"}
REQUIRED = "^Facebook account is required to build the tracking link\\.$"


def _alias_before_3083(account):
    """Copy of alias_for on main 38bd7035b: the reference for every alias that works today. Do not import it."""
    text = "".join(str(account or "").split())
    if text[:8].lower() == "facebook":
        text = text[8:]
    if not re.fullmatch(r"[A-Za-z0-9_]{2,60}", text):
        raise k.ValidationError("x")
    return "Facebook" + text


TODAY = {  # labels whose alias did not change: label -> its alias today
    "Doc533": "FacebookDoc533", "Doc19": "FacebookDoc19", "facebookdoc1": "Facebookdoc1",
    "MKTOBFLJ95": "FacebookMKTOBFLJ95", "FacebookMKTOBFLJ95": "FacebookMKTOBFLJ95",
    "FacebookMKTOBFM034": "FacebookMKTOBFM034", "MKTOBFM034": "FacebookMKTOBFM034",
    "Facebook_1234_00000000000000": "Facebook_1234_00000000000000",
    "1234_00000000000000": "Facebook1234_00000000000000", "Facebook Doc659": "FacebookDoc659",
    "x" * 60: "Facebook" + "x" * 60, "Facebook" + "y" * 60: "Facebook" + "y" * 60,
}


@pytest.mark.parametrize("label, expected", TODAY.items())
def test_labels_that_work_today_keep_their_alias(label, expected):
    assert k.alias_for(label) == expected == _alias_before_3083(label)
    stored = limited_qa._normalize_account(label)
    assert k.alias_for(stored) == _alias_before_3083(stored)


CHANGED_BY_3101 = {  # ACL-3101: label -> (old alias, new alias = the BI account name)
    "KLD_BFM_060": ("FacebookKLD_BFM_060", "FacebookMKTOBFM060"),
    "KLD_BFL_B96": ("FacebookKLD_BFL_B96", "FacebookMKTOBFLB96"),
    "FacebookMKTOBFLB98 SV Ait": ("FacebookMKTOBFLB98SVAit", "FacebookMKTOBFLB98"),
}


@pytest.mark.parametrize("label, aliases", CHANGED_BY_3101.items())
def test_labels_changed_by_3101_get_the_bi_name(label, aliases):
    old, new = aliases
    assert _alias_before_3083(label) == old
    assert k.alias_for(label) == new
    assert k.alias_for(limited_qa._normalize_account(label)) == new


_TAIL = re.compile(r"^[A-Za-z0-9]+( [A-Za-z0-9]+)*$")


def _expected_3101(label):
    """ACL-3101 reference for non-rule labels: a letters/digits tail after the code is dropped."""
    text = " ".join(str(label or "").split())
    rest = re.sub(r"^facebook\s+", "", text, flags=re.I)
    if " " in rest:
        head, tail = rest.split(" ", 1)
        code = k._alias_text(head)
        # N1 (owner: «да, добавляй защиту»): only a code with a digit drops its tail
        if _TAIL.fullmatch(tail) and re.fullmatch(r"[A-Za-z0-9_]{2,60}", code) and re.search(r"[0-9]", code):
            return "Facebook" + code
    return _alias_before_3083(label)  # may raise ValidationError, as today


def test_random_labels_never_change_an_alias_that_works_today():
    """Any input the old rule accepts keeps its alias byte for byte (ACL-3101: or drops a letters/digits tail);
    a refused input never gets the old text back."""
    import random
    rng = random.Random(3083)
    alphabet = "aZ09_ -–—\t#/." + "Facebook"
    for _ in range(5000):
        label = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 70)))
        if rng.random() < 0.3:
            label = rng.choice(["Facebook", "facebook ", "FACEBOOK_", "é", "Д"]) + label
        try:
            before = _expected_3101(label)  # ACL-3101: the alphabet has no rule names (no l/d/m/t)
        except k.ValidationError:
            before = None
        if before is not None:
            assert k.alias_for(label) == before, label
        elif label.strip():
            try:
                k.alias_for(label)
            except k.ValidationError as exc:
                assert "is required" not in str(exc), label


@pytest.mark.parametrize("label", [
    "Doc659 - Jane Roe", "FacebookDoc659 - John Doe", "facebook Doc659 - Jane Roe", "  Doc659   -   Jane  Roe ",
    "Doc659 – Jane Roe", "Doc659 — Jane Roe", "Doc659\t-\tJane Roe",
    limited_qa._normalize_account("FacebookDoc659 - John Doe"),
])
def test_code_dash_name_gives_the_code_alias(label):
    with pytest.raises(k.ValidationError):  # the reproduction: fails before ACL-3083
        _alias_before_3083(label)
    assert k.alias_for(label) == "FacebookDoc659"


def test_first_separator_wins():
    assert k.alias_for("Doc351 - Jane Roe - Team") == "FacebookDoc351"


def test_short_and_long_labels_of_one_code_share_the_alias():
    """Owner option (a): the code is the account in Keitaro, so "Doc659" and "Doc659 - <name>" are one alias."""
    assert k.alias_for("Doc659") == k.alias_for("Doc659 - Jane Roe") == k.alias_for("Doc659 - John Doe")


@pytest.mark.parametrize("account", [None, "", "   ", "\t\n"])
def test_empty_account_is_still_required(account):
    with pytest.raises(k.ValidationError, match=REQUIRED):
        k.alias_for(account)


CODE = 'the code before " - " must be 2 to 60 letters, digits or _'
CHARS = "only letters, digits and _ are allowed"
LENGTH = "must be 2 to 60 characters"


@pytest.mark.parametrize("label, fragment", [
    ("Doc#659 - Jane Roe", CODE), ("Facebook - Jane Roe", CODE), ("D - Jane Roe", CODE),
    ("Doc659-Jane Roe", CHARS), ("Doc659 / Jane", CHARS), ("Doc659 -", CHARS), ("Doc659 ‐ Jane", CHARS),
    ("D", LENGTH), ("Facebook", LENGTH), ("x" * 61, LENGTH),
])
def test_bad_label_names_the_account_and_the_problem(label, fragment):
    with pytest.raises(k.ValidationError) as exc:
        k.alias_for(label)
    msg = str(exc.value)
    shown = " ".join(label.split())
    assert msg.startswith(f'Facebook account "{shown}" can\'t be used for the Keitaro alias: ')
    assert fragment in msg and "is required" not in msg


@pytest.mark.parametrize("size, cut", [(100, False), (101, True)])
def test_label_is_cut_only_past_100_characters(size, cut):
    label = "#" * size
    with pytest.raises(k.ValidationError) as exc:
        k.alias_for(label)
    assert (f'"{label[:100]}…"' in str(exc.value)) is cut
    assert (f'"{label}"' in str(exc.value)) is not cut


def test_very_long_label_is_shortened_in_the_message():
    with pytest.raises(k.ValidationError) as exc:
        k.alias_for("A" * 150 + " - Jane")
    msg = str(exc.value)
    assert '"' + "A" * 100 + '…"' in msg and "A" * 101 not in msg and len(msg) < 300


# --- offer, URL and campaign; Generate; ACL-3073 fallback; Keitaro refusal ----------------------------------

def _domains_and_networks(method, path):
    if path == "/domains":
        return [{"id": 230, "name": "tkr.t.example", "group_id": 9, "group": "Tigers", "state": "active",
                 "network_status": "active"}]
    if path in ("/affiliate_networks", "/traffic_sources"):
        return [{"id": 5, "name": "Facebook_YA_Latam"}]
    return None


def test_client_refuses_a_bad_name_before_anything_is_created(monkeypatch):
    calls = []
    monkeypatch.setattr(k, "_call", lambda method, path, *, params=None, body=None:
                        calls.append((method, path)) or _domains_and_networks(method, path) or {"id": 1})
    with pytest.raises(k.ValidationError, match='"Doc#659 - Jane Roe"'):
        k.create_tracking_link("4006", "LATAM", "Name", ["https://a.example/1"], "Doc#659 - Jane Roe", 230)
    assert not [c for c in calls if c[0] != "GET"]


def test_offers_url_and_campaign_carry_the_same_alias(monkeypatch):
    calls = []

    def fake(method, path, *, params=None, body=None):
        calls.append((method, path, body))
        known = _domains_and_networks(method, path)
        if known is not None:
            return known
        if path == "/offers":
            return {"id": 100 + len(calls)}
        if path == "/campaigns":
            return {"id": 222, "alias": "AbCd1234"}
        return {}

    monkeypatch.setattr(k, "_call", fake)
    name = k.offer_name("4006", "LATAM", "Doc659 - Jane Roe", "ES", "Mercado Libre", "CL")
    assert name == "Facebook_YA_LATAM - Global - FacebookDoc659 - All Brands - ES - Mercado Libre - CL - All"
    k.create_tracking_link("4006", "LATAM", name, ["https://a.example/1", "https://a.example/2"],
                           "Doc659 - Jane Roe", 230)
    offers = [c[2] for c in calls if c[:2] == ("POST", "/offers")]
    campaigns = [c[2] for c in calls if c[:2] == ("POST", "/campaigns")]
    assert len(offers) == 2 and len(campaigns) == 1
    for body in offers:
        assert " - FacebookDoc659 - " in body["name"]
        assert "?alias=FacebookDoc659&" in body["action_payload"]
    assert campaigns[0]["name"] == name
    assert not [c for c in calls if "Jane" in json.dumps(c[2])]


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    write_cm_map(GENERIC_CM_NAMES)  # ACL-3164: the map lives in the per-test config folder
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", "https://n8n.maragents.cloud/webhook/acm-dev-0123456789abcdef")
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", "t" * 48)


def _record(rid=RID, created_at="2026-12-02T10:00:00+00:00", **changes):
    row = {"request_id": rid, "status": "succeeded", "result_urls": ["https://domain.com/a", "https://domain.com/b"],
           "target_domain": "domain.com", "country": "Chile", "facebook_account": "Doc659 - Jane Roe",
           "requester_id": "Alex Alpha", "created_at": created_at}
    row.update(changes)
    return limited_qa.save_request(row)


DD_NAME = "Facebook_DD_LATAM - Global - FacebookDoc659 - All Brands - ES - Mercado Libre - CL - All"


def _post(rid):
    client = TestClient(web_app.app, base_url="http://127.0.0.1")
    return client.post(f"/api/limited-qa/requests/{rid}/tracking-link", json={"brand": "Mercado Libre", "domain_id": 230})


def test_generate_builds_the_link_for_a_code_dash_name_account(config, monkeypatch):
    calls = []
    monkeypatch.setattr(k, "create_tracking_link", lambda *a: calls.append(a) or dict(LINK))
    _record()
    reply = _post(RID)
    assert reply.status_code == 200, reply.text
    assert reply.json()["keitaro"]["name"] == DD_NAME
    assert len(calls) == 1 and calls[0][2] == DD_NAME and calls[0][4] == "Doc659 - Jane Roe"
    assert limited_qa.get_request(RID)["facebook_account"] == "Doc659 - Jane Roe"


def test_server_builds_from_the_older_ready_record_while_the_newest_failed(config, monkeypatch):
    """ACL-3073 server side: the link is built from the request the panel names; the panel's choice of the
    newest ready record is JS (unchanged here) covered by the ACL-3073 Playwright tests in test_keitaro_link_3045."""
    monkeypatch.setattr(k, "create_tracking_link", lambda *a: dict(LINK))
    _record(RID_OK, "2026-12-02T10:00:00+00:00")
    _record(RID_FAIL, "2026-12-02T10:02:00+00:00", status="failed", result_urls=[])
    ok = _post(RID_OK)
    assert ok.status_code == 200 and ok.json()["keitaro"]["name"] == DD_NAME
    failed = _post(RID_FAIL)
    assert failed.status_code == 400 and "not ready" in failed.json()["error"]
    assert not limited_qa.get_request(RID_FAIL).get("keitaro")


def test_bad_account_name_is_reported_and_nothing_is_created(config, monkeypatch):
    monkeypatch.setattr(k, "create_tracking_link", lambda *a: pytest.fail("must not create"))
    _record(facebook_account="Doc#659 - Jane Roe")
    reply = _post(RID)
    assert reply.status_code == 400
    error = reply.json()["error"]
    assert '"Doc#659 - Jane Roe"' in error and "code before" in error and "is required" not in error
    assert RID not in limited_qa._KEITARO_BUSY
    assert not limited_qa.get_request(RID).get("keitaro")


def test_keitaro_refusal_with_the_new_alias_rolls_back(monkeypatch):
    calls = []

    def fake(method, path, *, params=None, body=None):
        calls.append((method, path, body))
        known = _domains_and_networks(method, path)
        if known is not None:
            return known
        if (method, path) == ("POST", "/offers"):
            if len([c for c in calls if c[:2] == ("POST", "/offers")]) == 1:
                return {"id": 11}
            raise k.KeitaroError("Keitaro refused the request (HTTP 400): name already exists")
        return {}

    monkeypatch.setattr(k, "_call", fake)
    name = k.offer_name("4006", "LATAM", "Doc659 - Jane Roe", "ES", "Mercado Libre", "CL")
    with pytest.raises(k.KeitaroError, match="name already exists"):
        k.create_tracking_link("4006", "LATAM", name, ["https://a.example/1", "https://a.example/2"],
                               "Doc659 - Jane Roe", 230)
    assert ("PUT", "/offers/11", {"name": "zz-removed-11", "state": "deleted"}) in calls
    assert not [c for c in calls if c[:2] == ("POST", "/campaigns")]


def test_generate_reports_a_keitaro_refusal_and_can_be_retried(config, monkeypatch):
    answers = [k.KeitaroError("Keitaro refused the request (HTTP 400): name already exists"), dict(LINK)]

    def create(*a):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(k, "create_tracking_link", create)
    _record()
    first = _post(RID)
    # ACL-3225 (D6): a used name is said plainly (400) and the request can still be retried
    assert first.status_code == 400 and "already has a campaign or offer named" in first.json()["error"]
    assert not limited_qa.get_request(RID).get("keitaro") and RID not in limited_qa._KEITARO_BUSY
    second = _post(RID)
    assert second.status_code == 200 and second.json()["keitaro"]["campaign_id"] == 2
