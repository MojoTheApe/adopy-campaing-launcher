"""Keitaro: имена, ссылка оффера и порядок создания оффер -> кампания -> поток (без сети)."""
import pytest

# ACL-3164: Keitaro and DEV Campaign Manager names come from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")

from src.keitaro import client as k
from src.keitaro.fb_query import FB_QUERY


def test_offer_name_follows_the_tigers_standard():
    assert k.offer_name("4006", "LATAM", "Doc533", "es", "Ecopetrol", "co") == (
        "Facebook_YA_LATAM - Global - FacebookDoc533 - All Brands - ES - Ecopetrol - CO - All")
    assert k.offer_name("1005", "gcc", "FacebookMKTOBFLJ95", "AR", "Talabat", "AE").startswith(
        "Facebook_DD_GCC - Global - FacebookMKTOBFLJ95 - All Brands - AR - Talabat - AE")


def test_offer_url_keeps_path_drops_old_query_and_carries_manager_code():
    url = k.offer_url("https://lp.example/p/page?old=1#f", "Doc533", "1005")
    assert url.startswith("https://lp.example/p/page?alias=FacebookDoc533&subc={subid}&adid={sub_id_4}")
    assert "old=1" not in url and url.endswith("&placement={sub_id_1}&M=1005")


def test_manager_groups_and_networks_match_keitaro():
    assert k.offer_body("1003", "LATAM", "n", "https://a.example/x", "Doc1")["affiliate_network_id"] == 3
    assert k.offer_body("1003", "GCC", "n", "https://a.example/x", "Doc1")["affiliate_network_id"] == 2
    b = k.offer_body("1101", "LATAM", "n", "https://a.example/x", "Doc1")
    assert b["group_id"] == 18 and b["affiliate_network_id"] == 93
    assert k.campaign_body("1109", "n", 5, 7)["group_id"] == 1
    assert k.geo_for("United Arab Emirates")[1] == "GCC" and k.geo_for("Chile")[1] == "LATAM"


@pytest.mark.parametrize("call", [
    lambda: k.manager("9999"),
    lambda: k.alias_for(""),
    lambda: k.offer_url("ftp://x", "Doc1", "1005"),
    lambda: k.offer_name("1005", "LATAM", "Doc1", "", "B", "CO"),
])
def test_bad_input_is_rejected(call):
    with pytest.raises(k.ValidationError):
        call()


def test_pumas_managers_use_gcc_network_weight_campaigns_and_their_own_codes():
    assert k.offer_name("2101", "GCC", "Doc609", "AR", "Talabat", "UAE") == (
        "Facebook_JO_GCC - Global - FacebookDoc609 - All Brands - AR - Talabat - UAE - All")
    b = k.offer_body("2102", "GCC", "n", "https://a.example/x", "Doc1")
    assert b["group_id"] == 5 and b["affiliate_network_id"] == 111 and b["action_payload"].endswith("&M=2102")
    assert k.offer_body("1104", "GCC", "n", "https://a.example/x", "Doc1")["affiliate_network_id"] == 112
    c = k.campaign_body("2101", "n", 5, 7)
    assert c["type"] == "weight" and c["group_id"] == 2
    assert k.campaign_body("4006", "n", 5, 7)["type"] == "position"
    with pytest.raises(k.ValidationError):  # у Pumas на Facebook нет Latam
        k.offer_name("2101", "LATAM", "Doc609", "ES", "X", "CO")


def test_create_links_offer_campaign_and_stream_in_order(monkeypatch):
    calls = []

    def fake(method, path, *, params=None, body=None):
        calls.append((method, path, body))
        if path == "/domains":
            return [{"id": 230, "name": "tkr.t.example", "group_id": 9, "group": "Tigers", "state": "active", "network_status": "active"},
                    {"id": 1, "name": "tkr.other.example", "group_id": 7, "group": "Wolves", "state": "active", "network_status": "active"}]
        if path == "/affiliate_networks":
            return [{"id": 5, "name": "Facebook_YA_Latam"}]
        if path == "/traffic_sources":
            return [{"id": 5, "name": "Facebook_YA_Latam"}]
        if path == "/offers":
            return {"id": 111}
        if path == "/campaigns":
            return {"id": 222, "alias": "AbCd1234"}
        return {}

    monkeypatch.setattr(k, "_call", fake)
    out = k.create_tracking_link("4006", "LATAM", "Name", "https://lp.example/a", "Doc533", 230)
    assert out == {"offer_id": 111, "offer_ids": [111], "campaign_id": 222, "alias": "AbCd1234",
                   "tracking_url": "https://tkr.t.example/AbCd1234?" + FB_QUERY}  # ACL-3124
    posts = [c for c in calls if c[0] == "POST"]
    assert [p[1] for p in posts] == ["/offers", "/campaigns", "/streams"]
    assert posts[1][2]["traffic_source_id"] == 5 and posts[2][2]["offers"][0]["offer_id"] == 111
    assert len(posts[1][2]["alias"]) == 8 and posts[1][2]["alias"].isalnum()  # Keitaro требует alias при создании
    with pytest.raises(k.ValidationError, match="not an active Keitaro domain"):  # неизвестный id: ничего не создаётся
        calls.clear()
        k.create_tracking_link("4006", "LATAM", "Name", "https://lp.example/a", "Doc533", 77)
    assert not [c for c in calls if c[0] == "POST"]


def test_lions_traffic_source_is_explicit_because_its_name_differs(monkeypatch):
    """ACL-3073: Keitaro calls Gray's network Facebook_DR_AR and its traffic source Facebook-Gray (id 87)."""
    def fake(method, path, *, params=None, body=None):
        if path == "/affiliate_networks":
            return [{"id": 93, "name": "Facebook_DR_AR"}, {"id": 5, "name": "Facebook_YA_Latam"}]
        if path == "/traffic_sources":
            return [{"id": 87, "name": "Facebook-Gray"}, {"id": 5, "name": "Facebook_YA_Latam"}]
        raise AssertionError(path)

    monkeypatch.setattr(k, "_call", fake)
    assert k.traffic_source_id("1101", "LATAM") == 87
    assert k.traffic_source_id("gray.golf", "GCC") == 87
    assert k.traffic_source_id("4006", "LATAM") == 5  # остальные по-прежнему по имени сети


def test_failed_campaign_rolls_back_the_offer(monkeypatch):
    calls = []

    def fake(method, path, *, params=None, body=None):
        calls.append((method, path))
        if path == "/domains":
            return [{"id": 230, "name": "t.example", "group_id": 9, "group": "Tigers", "state": "active", "network_status": "active"}]
        if path in ("/affiliate_networks", "/traffic_sources"):
            return [{"id": 5, "name": "Facebook_YA_Latam"}]
        if path == "/offers" and method == "POST":
            return {"id": 111}
        if path == "/campaigns":
            raise k.KeitaroError("Keitaro refused the request (HTTP 422): bad")
        return {}

    monkeypatch.setattr(k, "_call", fake)
    with pytest.raises(k.KeitaroError):
        k.create_tracking_link("4006", "LATAM", "Name", "https://lp.example/a", "Doc533", 230)
    assert ("PUT", "/offers/111") in calls and not [c for c in calls if c[0] == "DELETE"]


def test_several_landings_become_offers_with_equal_shares_in_one_stream(monkeypatch):
    posts = []

    def fake(method, path, *, params=None, body=None):
        if path == "/domains":
            return [{"id": 230, "name": "t.example", "group_id": 9, "group": "Tigers", "state": "active", "network_status": "active"}]
        if path in ("/affiliate_networks", "/traffic_sources"):
            return [{"id": 5, "name": "Facebook_YA_Latam"}]
        posts.append((path, body))
        return {"id": 100 + len(posts)}

    monkeypatch.setattr(k, "_call", fake)
    urls = [f"https://lp.example/{i}" for i in range(3)]
    out = k.create_tracking_link("4006", "LATAM", "Name", urls, "Doc533", 230)
    assert [p[0] for p in posts] == ["/offers", "/offers", "/offers", "/campaigns", "/streams"]
    assert [p[1]["name"] for p in posts[:4]] == ["Name", "Name v2", "Name v3", "Name"]
    assert [(o["offer_id"], o["share"]) for o in posts[4][1]["offers"]] == [(101, 34), (102, 33), (103, 33)]
    assert out["offer_ids"] == [101, 102, 103]


def test_builder_country_gives_geo_region_and_default_language():
    assert k.geo_for("Ecuador") == ("EC", "LATAM", "ES")
    assert k.geo_for("UAE") == ("AE", "GCC", "AR") and k.geo_for("sa") == ("SA", "GCC", "AR")
    with pytest.raises(k.ValidationError):
        k.geo_for("Atlantis")


def test_error_text_carries_keitaro_details(monkeypatch):
    class Resp:
        status_code = 422
        text = ""

        def json(self):
            return {"error": ["domain_id: invalid"]}

    monkeypatch.setenv(k.URL_ENV, "https://k.example/admin_api/v1")
    monkeypatch.setenv(k.KEY_ENV, "secret-key")
    monkeypatch.setattr(k.requests, "request", lambda *a, **kw: Resp())
    with pytest.raises(k.KeitaroError) as exc:
        k._call("POST", "/campaigns", body={})
    assert "domain_id: invalid" in str(exc.value) and "secret-key" not in str(exc.value)


def test_not_configured_without_key(monkeypatch):
    monkeypatch.delenv(k.KEY_ENV, raising=False)
    assert not k.is_configured()
    with pytest.raises(k.NotConfigured):
        k.list_tracking_domains("1005")


@pytest.mark.parametrize("who, team", [
    ("Emery Echo", "Tigers"), ("gray.golf", "Lions"),
    ("harper.hotel", "Pumas"), ("drew.delta", "Wolves"), ("Blake Bravo", "Wolves"),
])
def test_domains_are_the_managers_team_without_admin_domains(monkeypatch, who, team):
    def row(i, name, group):
        return {"id": i, "name": name, "group": group, "state": "active", "network_status": "active"}

    teams = ["Wolves", "Tigers", "Lions", "Pumas"]
    rows = [row(i, f"tkr.{t.lower()}.example", t) for i, t in enumerate(teams)]
    rows += [row(10 + i, name, group) for i, name in enumerate(sorted(k.ADMIN_DOMAINS)) for group in ("Root", team)]
    monkeypatch.setattr(k, "_call", lambda *a, **kw: rows)
    assert [d["name"] for d in k.list_tracking_domains(who)] == [f"tkr.{team.lower()}.example"]


def _domain_rows():
    """Four team groups, Root, admin domains in a team group, an inactive and a network-inactive row."""
    def row(i, name, group, state="active", network="active"):
        return {"id": i, "name": name, "group": group, "state": state, "network_status": network}

    rows = [row(1, "tkr.wolves.example", "Wolves"), row(2, "b.tigers.example", "Tigers"),
            row(3, "a.tigers.example", "Tigers"), row(4, "tkr.lions.example", "Lions"),
            row(5, "tkr.pumas.example", "Pumas"), row(6, "tkr.root.example", "Root"),
            row(7, "off.lions.example", "Lions", state="disabled"),
            row(8, "nonet.lions.example", "Lions", network="pending"),
            row(9, "z.lions.example", "Lions")]
    rows += [row(20 + i, name, "Lions") for i, name in enumerate(sorted(k.ADMIN_DOMAINS))]
    return rows


def test_domains_all_scope_lists_every_active_group_own_first_without_admin(monkeypatch):
    """ACL-3111 [Q8-A]: every active, network-active, non-admin domain; the manager's team first."""
    rows = _domain_rows()
    monkeypatch.setattr(k, "_call", lambda *a, **kw: rows)
    got = k.list_tracking_domains("1101", scope="all")
    assert [(d["name"], d["group"], d["own"]) for d in got] == [
        ("tkr.lions.example", "Lions", True), ("z.lions.example", "Lions", True),
        ("tkr.pumas.example", "Pumas", False), ("tkr.root.example", "Root", False),
        ("a.tigers.example", "Tigers", False), ("b.tigers.example", "Tigers", False),
        ("tkr.wolves.example", "Wolves", False)]
    assert all(set(d) == {"id", "name", "group", "own"} for d in got)
    # the team scope is unchanged: own group only, id and name
    assert k.list_tracking_domains("1101") == [{"id": 4, "name": "tkr.lions.example"},
                                               {"id": 9, "name": "z.lions.example"}]
    with pytest.raises(k.ValidationError, match="scope"):
        k.list_tracking_domains("1101", scope="everything")


def test_domains_all_scope_skips_idless_blank_and_disguised_admin_rows(monkeypatch):
    """Review N9: no id or a blank name is unusable; an admin name in other case/spaces is still admin."""
    admin = sorted(k.ADMIN_DOMAINS)[0]
    rows = [{"id": None, "name": "noid.lions.example", "group": "Lions", "state": "active", "network_status": "active"},
            {"name": "missing.lions.example", "group": "Lions", "state": "active", "network_status": "active"},
            {"id": 2, "name": "   ", "group": "Lions", "state": "active", "network_status": "active"},
            {"id": 3, "name": f"  {admin.upper()} ", "group": "Lions", "state": "active", "network_status": "active"},
            {"id": 4, "name": "  Tkr.Lions.Example ", "group": "Lions", "state": "active", "network_status": "active"},
            "not a row"]
    monkeypatch.setattr(k, "_call", lambda *a, **kw: rows)
    assert k.list_tracking_domains("1101", scope="all") == [
        {"id": 4, "name": "Tkr.Lions.Example", "group": "Lions", "own": True}]


def test_create_link_accepts_other_group_domain_and_refuses_admin_or_inactive(monkeypatch):
    """ACL-3111 [Q8-A, R9]: the server is the authority; a typed admin or inactive id creates nothing."""
    calls = []
    rows = _domain_rows()
    admin_id = next(r["id"] for r in rows if r["name"] in k.ADMIN_DOMAINS)

    def fake(method, path, *, params=None, body=None):
        calls.append((method, path))
        if path == "/domains":
            return rows
        if path == "/offers":
            return {"id": 111}
        if path == "/campaigns":
            return {"id": 222, "alias": "AbCd1234"}
        return {}

    monkeypatch.setattr(k, "_call", fake)
    out = k.create_tracking_link("1101", "LATAM", "Name", "https://lp.example/a", "Doc533", 2)  # a Tigers domain
    # The link is the chosen domain and the campaign alias; ACL-3124 may append the Facebook query.
    assert out["tracking_url"].split("?", 1)[0] == "https://b.tigers.example/AbCd1234"
    assert [c[1] for c in calls].count("/domains") == 1
    assert [c for c in calls if c[1] == "/domains"] == [("GET", "/domains")]  # ACL never creates domains
    for bad in (admin_id, 7, 8, 99):
        calls.clear()
        with pytest.raises(k.ValidationError, match="not an active Keitaro domain"):
            k.create_tracking_link("1101", "LATAM", "Name", "https://lp.example/a", "Doc533", bad)
        assert not [c for c in calls if c[0] == "POST"]
        assert [c for c in calls if c[1] != "/domains"] == []


def test_failed_rollback_names_the_objects_left_behind(monkeypatch):
    def fake(method, path, *, params=None, body=None):
        if path == "/domains":
            return [{"id": 230, "name": "t.example", "group": "Tigers", "state": "active", "network_status": "active"}]
        if path in ("/affiliate_networks", "/traffic_sources"):
            return [{"id": 5, "name": "Facebook_YA_Latam"}]
        if path == "/offers":
            return {"id": 111}
        if path == "/campaigns":
            return {"id": 222, "alias": "AbCd1234"}
        raise k.KeitaroError("Keitaro refused the request (HTTP 500): boom")  # поток и весь откат

    monkeypatch.setattr(k, "_call", fake)
    with pytest.raises(k.KeitaroError, match="boom.*Could not remove: campaign 222, offer 111"):
        k.create_tracking_link("4006", "LATAM", "Name", "https://lp.example/a", "Doc533", 230)
