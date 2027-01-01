"""ACL-3601: an account is added or removed. Remove reaches the Hub; there is no hidden state."""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scripts import acl_hidden_conversion as conversion
from src.web import account_links, builder_hidden, hidden_accounts, user_accounts as ua, user_settings as us
from tests.test_acl2899_user_accounts import GOOGLE, KEY, acc, env, read_map, write_map  # noqa: F401
from tests.test_acl3040_user_settings import EMAIL, SettingsHub, country_links, use_machine

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _buyer(monkeypatch, env):
    monkeypatch.setattr("src.web.buyer.get_selected_cm", lambda: "")
    # MY_CM_NAME stays in os.environ once any test has read the machine .env; an untagged map row would then belong
    # to that buyer and not to the selected one here.
    monkeypatch.setattr("src.web.buyer.default_cm", lambda: "")


class Hub:
    """One person's side of the Hub: assignments and the removal route; `old` = a Hub without that route."""

    def __init__(self, *names, old=False):
        self.rows = {n.lower(): acc(n) for n in names}
        self.old, self.down, self.calls, self.version = old, False, [], 0

    def __call__(self, method, url, headers, body):
        path = url.split("/v1/")[-1] if "/v1/" in url else url
        self.calls.append((method, path, json.loads(body) if body else None))
        if url.endswith("/v1/session"):
            return 200, {}, {"key": KEY, "email": EMAIL, "role": "buyer"}
        if self.down:
            raise OSError("no network")
        if url.endswith("/v1/my-accounts/remove"):
            if self.old:
                return 404, {}, None
            names = [n.lower() for n in json.loads(body)["account_names"]]
            for n in names:
                if n in self.rows:
                    self.rows[n]["removed_at"] = "2026-12-30T00:00:00Z"
            self.version += 1
            return 200, {}, {"ok": True}
        if url.endswith("/v1/my-accounts/add"):
            results = []
            for r in json.loads(body)["rows"]:
                self.rows[r["account_name"].lower()] = acc(r["account_name"])
                results.append({"account_name": r["account_name"], "status": "added"})
            self.version += 1
            return 200, {}, {"ok": True, "results": results}
        if url.endswith("/v1/my-accounts"):
            etag = f'"{self.version}"'
            if headers.get("If-None-Match") == etag:
                return 304, {"etag": etag}, None
            return 200, {"etag": etag}, {"accounts": list(self.rows.values())}
        return 404, {}, None

    def active(self):
        return sorted(r["account_name"] for r in self.rows.values() if not r["removed_at"])


def sync(hub):
    return ua.sync(http=hub, token_provider=lambda: GOOGLE)


def test_remove_reaches_the_hub_and_does_not_come_back(env):
    hub = Hub("Acc One", "Acc Two")
    sync(hub)
    assert ua.remove_accounts(["acc one"], http=hub) == []
    assert hub.active() == ["Acc Two"]
    sync(hub)
    sync(hub)
    assert ua.removed_keys() == {"acc one"}
    assert hub.active() == ["Acc Two"]


def test_a_second_computer_sees_the_removal_and_add_brings_it_back(env, monkeypatch, tmp_path):
    hub = Hub("Acc One")
    sync(hub)
    hub.rows["acc one"]["removed_at"] = "2026-12-30T00:00:00Z"     # removed on the other computer
    hub.version += 1
    sync(hub)
    assert ua.is_removed("Acc One")
    ua.add_to_hub([{"account_name": "Acc One"}], hub)
    ua.restore(["Acc One"])
    sync(hub)
    assert not ua.is_removed("Acc One")
    assert hub.active() == ["Acc One"]


@pytest.mark.parametrize("broken", ["down", "old"])
def test_a_removal_the_hub_did_not_take_waits_and_is_sent_later(env, broken):
    hub = Hub("Acc One")
    sync(hub)
    setattr(hub, broken, True)
    assert ua.remove_accounts(["Acc One"], http=hub) == ["Acc One"]
    assert ua.is_removed("Acc One")
    sync(hub)
    assert ua.is_removed("Acc One"), "the Hub still lists it, the person removed it"
    assert ua.pending_removals(EMAIL) == ["Acc One"]
    setattr(hub, broken, False)
    sync(hub)
    assert ua.pending_removals(EMAIL) == []
    assert hub.active() == []


def test_a_removal_the_hub_has_no_row_for_still_holds_after_a_sync(env):
    hub = Hub("Acc Two")
    sync(hub)
    ua.remove_accounts(["Stats Only"], http=hub)
    hub.version += 1
    sync(hub)
    assert ua.is_removed("Stats Only")
    hub.rows["stats only"], hub.version = acc("Stats Only"), 9      # added on another computer
    sync(hub)
    assert not ua.is_removed("Stats Only")


def test_the_hub_is_told_its_own_spelling(env):
    hub = Hub("ACC One")
    sync(hub)
    # ACL-3720: letter case only. Another number of spaces than the only map row has is not sent any more.
    ua.remove_accounts(["acc one"], http=hub)
    sent = [body for method, path, body in hub.calls if path == "my-accounts/remove"]
    assert sent == [{"account_names": ["ACC One"]}]


def test_a_removed_account_keeps_the_local_only_fields_of_its_row(env):
    write_map(env, [{"account_name": "Acc One", "tracking_link": "https://t/x"}])
    hub = Hub("Acc One")
    sync(hub)
    hub.rows["acc one"]["removed_at"], hub.version = "2026-12-30T00:00:00Z", 9
    sync(hub)
    assert read_map(env)["Acc One"]["tracking_link"] == "https://t/x"
    assert ua.is_removed("Acc One")


def test_a_mark_of_an_older_app_removes_nothing(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    hub.hidden["acc one"] = ("Acc One", True)      # written by an older version
    account_links.link("Acc One", "country", "CR")
    us.sync(hub, "k", EMAIL)
    assert country_links() == [("Acc One", "CR")]
    assert hidden_accounts.load() == set() and not ua.removed_keys()
    assert builder_hidden.labels_in("", "CR") == []
    assert all(not post.get("hidden") for post in hub.posts)


def test_taken_out_of_a_country_is_the_same_on_a_second_computer(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    us.sync(hub, "k", EMAIL)
    builder_hidden.hide("", "CR", ["Stats Only"])           # no link anywhere: it was there by statistics
    us.sync(hub, "k", EMAIL)
    assert hub.links[("stats only", "country", "cr")][3] is True
    use_machine(monkeypatch, tmp_path, "B")
    us.sync(hub, "k", EMAIL)
    assert builder_hidden.labels_in("", "CR") == ["Stats Only"]


def test_old_builder_entry_of_an_account_that_stands_in_the_country_is_dropped(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    account_links.link("Acc One", "country", "CR")
    builder_hidden.hide("", "CR", ["Acc One"])
    us.sync(hub, "k", EMAIL)
    assert builder_hidden.labels_in("", "CR") == []
    assert hub.active_links() == [("Acc One", "CR")]


class Changing(SettingsHub):
    during = None

    def __call__(self, method, url, headers, body):
        answer = super().__call__(method, url, headers, body)
        if method == "POST" and self.during:
            change, self.during = self.during, None
            change()
        return answer


def test_add_and_remove_during_one_sync_does_not_lose_the_removal(env, monkeypatch, tmp_path):
    hub = Changing()
    use_machine(monkeypatch, tmp_path, "A")
    us.sync(hub, "k", EMAIL)
    account_links.link("Acc One", "country", "CR")

    def remove_it():
        with us.removing(lambda name: True):
            account_links.unlink("Acc One", "country", "CR")

    hub.during = remove_it
    us.sync(hub, "k", EMAIL)
    us.sync(hub, "k", EMAIL)
    assert hub.active_links() == []
    assert country_links() == []


def test_the_queue_ignores_letter_case_as_the_hub_does():
    data = {"links": [{"account_name": "ACC ONE", "kind": "country", "value": "CR", "updated_at": "t"}]}
    after, send, _rows = us._without_pending(data, [["Acc One", "country", "cr", "t"]])
    assert send == [("ACC ONE", "country", "CR")]
    assert after["links"][0]["removed_at"]


def test_a_broken_seq_does_not_stop_a_removal(env, monkeypatch, tmp_path):
    use_machine(monkeypatch, tmp_path, "A")
    us._write_state({"email": EMAIL, "seq": "x", "links": [], "hub": []})
    with us.removing(lambda name: True):
        pass
    assert us.load_snapshot(EMAIL)["seq"] == 1


def test_sheet_only_and_removed_accounts_are_not_listed_as_own(env, monkeypatch):
    from src.web import app as web

    write_map(env, [{"account_name": "Mine"}, {"account_name": "Gone"}])
    monkeypatch.setattr(web, "get_ad_account_map_path", lambda: str(env / "map.csv"))
    monkeypatch.setattr("src.analysis_agent.gsheet_accounts.fetch_account_rows", lambda: [{"account_label": "Sheet Only"}, {"account_label": "Mine"}])
    monkeypatch.setattr(ua, "me", lambda: EMAIL)
    client = TestClient(web.app, base_url="http://localhost")
    assert client.post("/account-map-remove", json={"account_name": "Gone"}).json()["ok"]
    body = client.get("/api/accounts-overview").json()
    assert [a["label"] for a in body["accounts"]] == ["Mine"]
    assert "hidden_count" not in body and "hidden" not in body["accounts"][0]


def test_no_hidden_state_or_action_is_left_in_the_interface():
    pages = "".join((ROOT / "src/web/templates" / name).read_text(encoding="utf-8")
                    for name in ("report.html", "_account_map_available.html", "_account_map_country.html"))
    for gone in ("Hidden accounts", "account hidden", "accounts hidden", "Hidden in builder", "Unhide", "ac-hide",
                 "amapAvailRestore", "amap-avail-hidden", "acc-hidden-bar", "/api/accounts-hidden",
                 "/api/available-accounts/hidden"):
        assert gone not in pages, gone
    from src.web import app as web

    paths = {getattr(r, "path", "") for r in web.app.routes}
    assert not paths & {"/api/accounts-hidden", "/api/available-accounts/hidden"}


PLAN = {"ok": True, "state": None, "people": [{"user_email": "buyer@adopy.test", "marks": 2, "accounts": 1,
                                               "countries": 1, "kept": 1}],
        "assignments": [{"user_email": "buyer@adopy.test", "account_name": "A"}], "links": [],
        "kept": [{"user_email": "buyer@adopy.test", "account_name": "B", "marked_at": "2026-06-01", "used_at": "2026-06-01",
                  "use": "assigned", "reason": "same time, cannot decide"}]}


def test_conversion_script_is_a_dry_run_unless_told_otherwise(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("ACL_HUB_URL", "https://hub.test")
    monkeypatch.setenv("ACL_HUB_OWNER_KEY", "k")
    modes = []

    def post(url, body, headers):
        modes.append(json.loads(body)["mode"])
        return 200, {**PLAN, "applied_at": "t", "accounts": 1, "countries": 1, "marks": 1, "rolled_back_at": "t"}

    assert conversion.main([], post=post) == 0
    assert modes == ["dry_run"] and "1 account(s) to remove" in capsys.readouterr().out
    assert conversion.main(["--apply"], post=post) == 1 and modes == ["dry_run"], "no copy, no apply"
    copy = tmp_path / "rows.json"
    assert conversion.main(["--apply", "--copy", str(copy)], post=post) == 0
    assert modes == ["dry_run", "dry_run", "apply"]
    saved = json.loads(copy.read_text(encoding="utf-8"))
    assert [r["account_name"] for r in saved["assignments"]] == ["A"] and saved["kept"] == PLAN["kept"]
    assert conversion.main(["--rollback"], post=post) == 0 and modes[-1] == "rollback"
    assert "1 mark(s) of kept accounts" in capsys.readouterr().out


def test_the_dry_run_names_both_groups_only_in_a_file_outside_the_repository(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("ACL_HUB_URL", "https://hub.test")
    monkeypatch.setenv("ACL_HUB_OWNER_KEY", "k")
    modes = []

    def post(url, body, headers):
        modes.append(json.loads(body)["mode"])
        return 200, PLAN

    names = tmp_path / "names.txt"
    assert conversion.main(["--names", str(names)], post=post) == 0 and modes == ["dry_run"]
    screen = capsys.readouterr().out
    assert "kept, in use again: 1" in screen and "Kept, same time, cannot decide: 1" in screen
    assert ": B" not in screen and "2026-06-01" not in screen
    text = names.read_text(encoding="utf-8")
    removed, kept = text.split("Kept, in use again")
    assert "Will be removed" in removed and "buyer@adopy.test: A" in removed
    assert "buyer@adopy.test: B | marked 2026-06-01 | assigned 2026-06-01 | same time, cannot decide" in kept
    assert conversion.main(["--names", str(ROOT / "names.txt")], post=post) == 1 and not (ROOT / "names.txt").exists()


def _no_post(url, body, headers):
    raise AssertionError("refused before the Hub is asked")


def _refused(option, path, capsys):
    args = ["--names", str(path)] if option == "--names" else ["--apply", "--copy", str(path)]
    assert conversion.main(args, post=_no_post) == 1 and not path.exists()
    assert "outside the repository" in capsys.readouterr().out


@pytest.mark.parametrize("option", ["--names", "--copy"])
def test_a_file_in_another_checkout_of_this_repository_is_refused(option, tmp_path, capsys):
    checkout = tmp_path / "other"
    (checkout / "deploy" / "acl-hub").mkdir(parents=True)
    (checkout / ".git").write_text("gitdir: elsewhere", encoding="utf-8")     # a worktree has a file here
    (checkout / "output").mkdir()
    _refused(option, checkout / "output" / "names.txt", capsys)


@pytest.mark.skipif(sys.platform != "win32", reason="a \\\\?\\ path is a Windows spelling")  # linux-ok: the test skips itself outside Windows
@pytest.mark.parametrize("option", ["--names", "--copy"])
def test_the_long_path_spelling_of_the_repository_is_refused(option, capsys):
    _refused(option, Path("\\\\?\\" + str(ROOT / "names-refused.txt")), capsys)


# -- review of b70ad5826 ------------------------------------------------------


@pytest.fixture
def nobody(monkeypatch):
    monkeypatch.setattr("config.signed_in.current", lambda: "")
    monkeypatch.setattr(ua, "load_key", lambda: "")


def test_a_removal_with_nobody_signed_in_is_refused_and_stores_nothing(env, monkeypatch, nobody):
    from src.web import app as web

    write_map(env, [{"account_name": "Mine"}])
    monkeypatch.setattr(web, "get_ad_account_map_path", lambda: str(env / "map.csv"))
    account_links.link("Mine", "country", "CR")
    answer = TestClient(web.app, base_url="http://localhost").post("/account-map-remove", json={"account_name": "Mine"})
    assert answer.status_code == 409 and "Sign in" in answer.json()["error"]
    assert "Mine" in read_map(env) and country_links() == [("Mine", "CR")]
    with pytest.raises(ua.SignInNeeded):
        ua.remove_accounts(["Mine"])
    assert ua.pending_removals(EMAIL) == [] and ua.load_state()["removed"] == []


def test_a_removal_waits_only_for_the_person_who_made_it(env):
    ua._write_pending_file({}, {}, {"": ["Nobody One"], "other@adopy.test": ["Other One"], EMAIL: ["Mine"]})
    assert ua.pending_removals(EMAIL) == ["Mine"] and ua.pending_removals("") == []


def test_the_builder_and_the_accounts_lists_agree(env, monkeypatch):
    from src.web import app as web

    write_map(env, [{"account_name": "Mine"}])
    monkeypatch.setattr(web, "get_ad_account_map_path", lambda: str(env / "map.csv"))
    monkeypatch.setattr("src.analysis_agent.gsheet_accounts.fetch_account_rows",
                        lambda: [{"account_label": n} for n in ("Sheet Only", "Mine")])
    account_links.link("Placed Only", "country", "CR")
    report = {"countries": [{"country": "CR", "open_recs": {"Mine": [], "Sheet Only": [], "Placed Only": []},
                             "account_rows": [{"account_label": "Sheet Only"}, {"account_label": "Mine"}]}]}
    web._drop_other_buyers_builder_rows(report)
    client = TestClient(web.app, base_url="http://localhost")
    listed = {a["label"] for a in client.get("/api/accounts-overview").json()["accounts"]}
    view = web._build_account_map_view({}, date_from="2026-12-01", date_to="2026-12-30")
    available = {r["account"] for r in view["available"]}
    assert set(report["countries"][0]["open_recs"]) == listed == {"Mine", "Placed Only"}
    assert [r["account_label"] for r in report["countries"][0]["account_rows"]] == ["Mine"]
    assert available == {"Mine"}, "placed accounts stand in their country, sheet-only ones nowhere"


class During(Hub):
    """Runs `act` once, right before (or after) the Hub answers the given request: the person clicks meanwhile."""

    at, act, after = None, None, False

    def __call__(self, method, url, headers, body):
        hit = self.at and (method, url.split("/v1/")[-1]) == self.at
        act = self.act
        if hit:
            self.at = None
            if not self.after:
                act()
        answer = json.loads(json.dumps(super().__call__(method, url, headers, body)))
        if hit and self.after:
            act()
        return tuple(answer)


def test_add_while_a_waiting_removal_is_being_sent_wins(env):
    hub = During("Acc One")
    sync(hub)
    hub.down = True
    ua.remove_accounts(["Acc One"], http=hub)
    hub.down = False
    hub.at, hub.act = ("POST", "my-accounts/remove"), lambda: ua.add_to_hub([{"account_name": "Acc One"}], hub)
    sync(hub)
    sync(hub)
    assert hub.active() == ["Acc One"] and not ua.is_removed("Acc One")


def test_remove_while_a_waiting_add_is_being_sent_wins(env):
    hub = During()
    sync(hub)
    ua.queue_pending(EMAIL, [{"account_name": "Acc One"}])
    hub.at, hub.act = ("POST", "my-accounts/add"), lambda: ua.remove_accounts(["Acc One"], http=hub)
    sync(hub)
    sync(hub)
    assert hub.active() == [] and ua.is_removed("Acc One")


def test_a_removal_made_while_the_list_is_read_does_not_come_back(env):
    hub = During("Acc One", "Acc Two")
    sync(hub)
    hub.version += 1
    hub.at, hub.act, hub.after = ("GET", "my-accounts"), lambda: ua.remove_accounts(["Acc One"], http=hub), True
    sync(hub)
    assert ua.is_removed("Acc One"), "it must not wait for the next sync to be gone again"
    assert hub.active() == ["Acc Two"]


def test_more_removals_than_one_request_takes_are_sent_in_portions(env):
    names = [f"Acc {i}" for i in range(ua.REMOVE_PART + 1)]
    hub, sizes = Hub(*names), []

    def limited(method, url, headers, body):
        if url.endswith("/remove"):
            sizes.append(len(json.loads(body)["account_names"]))
            if sizes[-1] > 500:
                return 400, {}, {"error": "too many rows"}
        return hub(method, url, headers, body)

    sync(limited)
    assert ua.remove_accounts(names, http=limited) == []
    assert sizes == [500, 1] and hub.active() == []


def test_no_text_describes_a_state_that_no_longer_exists():
    page = (ROOT / "src/web/templates/_account_map_country.html").read_text(encoding="utf-8")
    code = (ROOT / "src/web/app.py").read_text(encoding="utf-8")
    assert "stays assigned and moves" not in page and "on this computer: its row" not in page
    assert "still hidden" not in code and "«show»" not in code
    report = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
    for leftover in ("«show»", "under the builder brings", "the account map and Meta", "Statistics, the account map",
                     "Show hidden", "show hidden", "Hidden in builder", "hidden in Builder", "hidden accounts",
                     "Unhide", "Hide account"):
        assert leftover not in report, leftover
    assert report.count("on Home and in the Builder, on every computer") == 2
