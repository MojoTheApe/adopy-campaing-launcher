"""ACL-2901, ACL-3603: the first sync after the update saves the accounts of this computer in the Hub for the person who
was signed in on it, once and without a question."""
import csv
import json

import pytest

from src.web import hidden_accounts, user_accounts as ua

KEY = "buyer@adopy.test.1999999999." + "a" * 64
GOOGLE = "ya29.secret-google-token"
COLS = ("account_name", "ad_account_id", "page_id", "profile_id", "proxy_host", "proxy_password",
        "tracking_link", "country", "buyer")


@pytest.fixture
def env(tmp_path, monkeypatch):
    local = tmp_path / "local"
    local.mkdir()
    from config import paths, token_vault

    monkeypatch.setattr(paths, "get_local_config_dir", lambda: str(local))
    from src.web import account_links

    monkeypatch.setattr(account_links, "get_local_config_dir", lambda: str(local))  # ACL-2950: не трогать настоящий файл связей
    monkeypatch.setattr(account_links, "get_ad_account_map_path", lambda: str(local / "map.csv"))
    monkeypatch.setattr(paths, "get_ad_account_map_path", lambda: str(local / "map.csv"))
    monkeypatch.setattr(paths, "get_hidden_accounts_path", lambda: str(local / "hidden.json"))
    monkeypatch.setattr(hidden_accounts, "get_hidden_accounts_path", lambda: str(local / "hidden.json"))
    monkeypatch.setattr(paths, "get_google_oauth_token_path", lambda: str(local / "token.json"))
    (local / "token.json").write_text('{"refresh_token":"test-google-grant"}', encoding="utf-8")
    monkeypatch.setattr(ua, "token_status", lambda: "ok")
    (local / "user_session.json").write_text(json.dumps({"key": KEY}), encoding="utf-8")   # of the version before
    monkeypatch.setattr(token_vault, "write_secret_text", lambda p, t: open(p, "w", encoding="utf-8").write(t))
    monkeypatch.setattr(token_vault, "read_secret_text", lambda p: open(p, encoding="utf-8").read())
    return local


def write_map(env, rows):
    with open(env / "map.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(COLS))
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in COLS})


class Hub:
    """The Hub in memory: my-accounts gives the assignments, add saves what nobody has."""

    def __init__(self, assigned=None, add_status=None, taken=()):
        self.assigned = list(assigned or [])
        self.add_status, self.taken = add_status, set(taken)
        self.adds = []
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url))
        if url.endswith("/v1/session"):
            return 200, {}, {"key": KEY}
        if url.endswith("/v1/my-accounts/add"):
            payload = json.loads(body.decode("utf-8"))
            self.adds.append(payload)
            if self.add_status == "down":
                raise OSError("no network")
            if self.add_status:
                return self.add_status, {}, None
            results = []
            for r in payload["rows"]:
                if r["account_name"] in self.taken:
                    results.append({"account_name": r["account_name"], "status": "taken", "by_name": "Buyer Two"})
                else:
                    self.assigned.append(dict(r, removed_at=None))
                    results.append({"account_name": r["account_name"], "status": "added"})
            return 200, {}, {"results": results}
        etag = '"e%d"' % len(self.assigned)
        if headers.get("If-None-Match") == etag:
            return 304, {"etag": etag}, None
        return 200, {"etag": etag}, {"accounts": self.assigned}


def run(hub):
    return ua.sync(http=hub, token_provider=lambda: GOOGLE)


def sent(hub):
    return [r["account_name"] for p in hub.adds for r in p["rows"]]


def test_first_sign_in_saves_the_map_without_proxy_or_tracking(env):
    write_map(env, [
        {"account_name": "UL921", "ad_account_id": "act_1", "page_id": "p1", "profile_id": "pr1",
         "proxy_host": "1.2.3.4", "proxy_password": "pw", "tracking_link": "https://t/x", "country": "US",
         "buyer": "Selected"},
        {"account_name": "DQ204", "ad_account_id": "act_2"},
    ])
    hub = Hub()
    assert run(hub)["status"] == "updated"
    rows = hub.adds[0]["rows"]
    assert {row["account_name"] for row in rows} == {"UL921", "DQ204"}
    for row in rows:
        assert set(row) <= set(ua.ADD_FIELDS)
    raw = json.dumps(hub.adds)
    assert not any(x in raw for x in ("proxy", "tracking", "1.2.3.4", "pw", "Selected"))
    assert sorted(ua.load_state()["names"]) == ["DQ204", "UL921"]   # an admin's removal hides them later


def test_a_computer_nobody_was_signed_in_on_assigns_nothing(env):
    """ACL-3603: whose accounts these are is not known: the person sees the names and adds their own."""
    (env / "user_session.json").unlink()
    write_map(env, [{"account_name": "UL921", "profile_id": "pr1"}])
    hub = Hub()
    assert run(hub)["status"] == "updated" and hub.adds == []
    assert [(n["account_name"], n["reason"]) for n in ua.take_attention("buyer@adopy.test")] == [("UL921", "unlisted")]
    assert json.loads((env / "accounts_not_moved.json").read_text("utf-8"))["entries"][0]["row"]["profile_id"] == "pr1"


def test_the_map_is_saved_once(env):
    write_map(env, [{"account_name": "A1"}])
    hub = Hub()
    run(hub)
    hub.assigned = []      # an admin removed them all: still no second time
    run(hub)
    run(hub)
    assert sent(hub) == ["A1"]


def test_accounts_the_person_already_has_do_not_stop_the_others(env):
    write_map(env, [{"account_name": "Mine"}, {"account_name": "Server1"}])
    hub = Hub(assigned=[{"account_name": "Server1", "ad_account_id": "act_9", "removed_at": None}])
    run(hub)
    assert sent(hub) == ["Mine"]


@pytest.mark.parametrize("failure", ["down", 500, 401])
def test_a_failed_save_is_repeated_on_the_next_sync_and_changes_nothing(env, failure):
    write_map(env, [{"account_name": "A1"}, {"account_name": "B2"}])
    before = (env / "map.csv").read_bytes()
    hub = Hub(add_status=failure, taken=["B2"])
    assert run(hub)["ok"]
    assert (env / "map.csv").read_bytes() == before
    hub.add_status = None
    run(hub)
    assert sorted(r["account_name"] for r in hub.assigned) == ["A1"] and len(hub.adds) == 2


def test_hidden_and_duplicate_rows_are_not_sent(env):
    write_map(env, [{"account_name": "Keep"}, {"account_name": "Gone"}, {"account_name": "keep "}])
    hidden_accounts.set_hidden("Gone", True)
    hub = Hub()
    run(hub)
    assert sent(hub) == ["Keep"]


def test_empty_map_sends_nothing(env):
    hub = Hub()
    assert run(hub)["status"] == "updated" and hub.adds == []


def test_saving_does_not_touch_the_local_map(env):
    write_map(env, [{"account_name": "UL921", "ad_account_id": "act_1", "proxy_host": "h",
                     "tracking_link": "https://t"}])
    before = (env / "map.csv").read_bytes()
    run(Hub())
    assert (env / "map.csv").read_bytes() == before


def test_email_of_key():
    assert ua._email_of(KEY) == "buyer@adopy.test"
    assert ua._email_of("first.last@corp.test.1999999999." + "b" * 64) == "first.last@corp.test"
    assert ua._email_of("stale") == ""
