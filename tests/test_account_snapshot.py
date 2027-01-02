"""ACL-3248: ACL каждого вошедшего юзера отправляет на хаб снимки своих назначенных аккаунтов.

Хаб поддельный (функция http), карта и книга — вымышленные. Файлы машины — во временной папке.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import date, timedelta

import pandas as pd
import pytest

from src.web import account_snapshot as snap
from src.web import user_accounts as ua

TODAY = date(2026, 12, 12)
D0 = TODAY.isoformat()
D1 = (TODAY - timedelta(days=1)).isoformat()
EMAIL = "buyer.one@example.com"
KEY = EMAIL + ".1999999999." + "a" * 64
LEAD_KEY = "lead.one@example.com.1999999999." + "b" * 64


@pytest.fixture(autouse=True)
def _no_real_hub(monkeypatch):
    """Ни один тест этого файла не ходит на настоящий хаб, даже фоновый поток."""
    def refuse(*a, **k):
        raise OSError("real network is not allowed in tests")

    monkeypatch.setattr(ua, "_urllib_http", refuse)
    yield
    assert snap.wait_idle(5), "a background send is still running"


@pytest.fixture
def local(tmp_path, monkeypatch):
    d = tmp_path / "local"
    d.mkdir()
    from config import paths, token_vault

    monkeypatch.setattr(paths, "get_local_config_dir", lambda: str(d))
    monkeypatch.setattr(paths, "get_google_oauth_token_path", lambda: str(d / "token.json"))
    (d / "token.json").write_text('{"refresh_token":"test-google-grant"}', encoding="utf-8")
    monkeypatch.setattr(token_vault, "write_secret_text", lambda p, t: open(p, "w", encoding="utf-8").write(t))
    monkeypatch.setattr(token_vault, "read_secret_text", lambda p: open(p, encoding="utf-8").read())
    from config import signed_in

    signed_in.write_label(d, signed_in.person_id(EMAIL), [])
    return d


def synced(local, names, sync_hidden=()):
    (local / "server_accounts.json").write_text(json.dumps(
        {"names": list(names), "etag": '"e"', "sync_hidden": list(sync_hidden)}), encoding="utf-8")


def acc(name, removed=False):
    return {"account_name": name, "ad_account_id": "", "country": "", "removed_at": "2026-01-01T00:00:00Z" if removed else None}


class Hub:
    """Поддельный хаб: /v1/my-accounts и /v1/my-snapshots."""

    def __init__(self, accounts, reply=None, status=200, down=False):
        self.accounts, self.reply, self.status, self.down = accounts, reply, status, down
        self.posts: list[dict] = []
        self.calls: list[tuple] = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, dict(headers)))
        if self.down:
            raise OSError("hub is down")
        if url.endswith("/v1/my-accounts"):
            return 200, {}, {"accounts": self.accounts}
        if url.endswith("/v1/my-snapshots"):
            payload = json.loads(body.decode("utf-8"))
            self.posts.append({"headers": dict(headers), "body": payload})
            if self.status != 200:
                return self.status, {}, None
            reply = self.reply(payload) if callable(self.reply) else self.reply
            return 200, {}, reply or {"written": len(payload["rows"]), "skipped": []}
        return 404, {}, None


def item(account, country="Peru", state="active", reason="", alias=""):
    return {"account": account, "alias": alias, "country": country, "state": state, "reason": reason}


def book(*rows):
    """Строки книги: (день, страна, alias, spend, leads, ftd)."""
    return pd.DataFrame([{"Date": d, "Country Final": c, "Account Alias": a, "$ Spend": s, "# Leads": l, "# FTDs": f}
                         for d, c, a, s, l, f in rows])


DF = book((D0, "Peru", "UA-1", 10.0, 4, 1), (D1, "Peru", "UA-1", 20.5, 6, 2),
          (D0, "Peru", "UA-2", 5.0, 1, 0), (D0, "Peru", "LOCAL-1", 3.0, 1, 0),
          ("2026-12-01", "Peru", "UA-1", 999.0, 99, 9))


def send(local, hub, items, df=DF, key=KEY):
    ua._save_key(key) if key else None
    return snap.send(items, df, http=hub, today=TODAY)


def rows_of(hub):
    return [r for p in hub.posts for r in p["body"]["rows"]]


# -- что уходит -----------------------------------------------------------------

def test_signed_in_buyer_sends_one_request_with_key_and_only_assigned_accounts(local):
    synced(local, ["UA-1", "UA-2"])
    hub = Hub([acc("UA-1"), acc("UA-2")])
    out = send(local, hub, [item("UA-1", state="issue", reason="restricted"), item("UA-2"), item("LOCAL-1")])
    assert out["status"] == "sent"
    assert len(hub.posts) == 1
    assert hub.posts[0]["headers"]["Authorization"] == f"Bearer {KEY}"
    got = {(r["account_name"], r["day"]): r for r in rows_of(hub)}
    assert set(got) == {("UA-1", D0), ("UA-1", D1), ("UA-2", D0), ("UA-2", D1)}
    assert got[("UA-1", D0)] == {"account_name": "UA-1", "day": D0, "state": "issue", "state_reason": "restricted",
                                 "spend": 10.0, "leads": 4, "ftd": 1, "currency": "USD"}
    assert got[("UA-1", D1)]["spend"] == 20.5 and got[("UA-1", D1)]["leads"] == 6 and got[("UA-1", D1)]["ftd"] == 2
    # День без строк книги: состояние есть, чисел нет
    assert got[("UA-2", D1)] == {"account_name": "UA-2", "day": D1, "state": "active", "state_reason": None,
                                 "spend": None, "leads": None, "ftd": None, "currency": None}


def test_local_only_and_someone_elses_accounts_are_not_sent(local):
    # LOCAL-1 только в карте машины; UA-9 был назначен и снят на хабе; UA-2 назначен другому
    synced(local, ["UA-1", "UA-9"])
    hub = Hub([acc("UA-1"), acc("UA-9", removed=True)])
    send(local, hub, [item("UA-1"), item("UA-9"), item("UA-2"), item("LOCAL-1")])
    assert {r["account_name"] for r in rows_of(hub)} == {"UA-1"}


def test_an_account_shown_by_sync_but_removed_on_the_hub_is_not_sent(local):
    synced(local, ["UA-1", "UA-2"])
    hub = Hub([acc("UA-1"), acc("UA-2", removed=True)])
    send(local, hub, [item("UA-1"), item("UA-2")])
    assert {r["account_name"] for r in rows_of(hub)} == {"UA-1"}


def test_case_of_the_name_does_not_matter_and_the_map_spelling_is_sent(local):
    synced(local, ["ua-1"])
    hub = Hub([acc("ua-1")])
    send(local, hub, [item("UA-1")])
    assert {r["account_name"] for r in rows_of(hub)} == {"UA-1"}


def test_an_account_in_two_countries_is_one_row_per_day_with_summed_numbers(local):
    synced(local, ["UA-1"])
    df = book((D0, "Peru", "UA-1", 10.0, 4, 1), (D0, "Chile", "UA-1", 2.5, 1, 1))
    hub = Hub([acc("UA-1")])
    send(local, hub, [item("UA-1", "Peru"), item("UA-1", "Chile")], df=df)
    today = [r for r in rows_of(hub) if r["day"] == D0]
    assert len(today) == 1
    assert (today[0]["spend"], today[0]["leads"], today[0]["ftd"]) == (12.5, 5, 2)


def test_workbook_alias_is_used_for_numbers(local):
    synced(local, ["KLD_BFL_X1"])
    df = book((D0, "Peru", "FacebookX1", 7.0, 2, 0))
    hub = Hub([acc("KLD_BFL_X1")])
    send(local, hub, [item("KLD_BFL_X1", alias="FacebookX1")], df=df)
    today = [r for r in rows_of(hub) if r["day"] == D0][0]
    assert today["account_name"] == "KLD_BFL_X1" and today["spend"] == 7.0


def test_team_lead_install_sends_its_own_assigned_accounts_the_same_way(local):
    from config import signed_in

    signed_in.write_label(local, signed_in.person_id(ua._email_of(LEAD_KEY)), [])
    synced(local, ["UA-L"])
    hub = Hub([acc("UA-L")])
    send(local, hub, [item("UA-L")], key=LEAD_KEY)
    assert len(hub.posts) == 1
    assert hub.posts[0]["headers"]["Authorization"] == f"Bearer {LEAD_KEY}"
    assert {r["account_name"] for r in rows_of(hub)} == {"UA-L"}


def test_request_body_has_only_allowed_keys_and_no_local_secrets(local):
    synced(local, ["UA-1"])
    hub = Hub([acc("UA-1")])
    leaky = dict(item("UA-1"), proxy_host="10.0.0.1", tracking_link="https://t.example.com/x", profile_id="p-1")
    send(local, hub, [leaky])
    body = hub.posts[0]["body"]
    assert set(body) == {"rows"}
    for r in body["rows"]:
        assert set(r) <= set(snap.ALLOWED_FIELDS)
    raw = json.dumps(body)
    for secret in ("10.0.0.1", "t.example.com", "p-1", KEY, "proxy", "tracking"):
        assert secret not in raw


def test_state_reason_is_cut_to_the_hub_limit(local):
    synced(local, ["UA-1"])
    hub = Hub([acc("UA-1")])
    send(local, hub, [item("UA-1", state="issue", reason="x" * 500)])
    assert all(len(r["state_reason"]) == 200 for r in rows_of(hub))


# -- только изменения -----------------------------------------------------------

def test_second_build_without_changes_sends_nothing_and_a_changed_spend_sends_only_that_row(local):
    synced(local, ["UA-1", "UA-2"])
    hub = Hub([acc("UA-1"), acc("UA-2")])
    items = [item("UA-1"), item("UA-2")]
    send(local, hub, items)
    assert len(hub.posts) == 1
    assert snap.send(items, DF, http=hub, today=TODAY)["status"] == "unchanged"
    assert len(hub.posts) == 1
    changed = book((D0, "Peru", "UA-1", 11.0, 4, 1), (D1, "Peru", "UA-1", 20.5, 6, 2), (D0, "Peru", "UA-2", 5.0, 1, 0))
    snap.send(items, changed, http=hub, today=TODAY)
    assert len(hub.posts) == 2
    assert [(r["account_name"], r["day"], r["spend"]) for r in hub.posts[1]["body"]["rows"]] == [("UA-1", D0, 11.0)]


def test_a_changed_state_is_sent(local):
    synced(local, ["UA-1"])
    hub = Hub([acc("UA-1")])
    send(local, hub, [item("UA-1")])
    snap.send([item("UA-1", state="dead", reason="disabled")], DF, http=hub, today=TODAY)
    assert len(hub.posts) == 2
    assert {r["state"] for r in hub.posts[1]["body"]["rows"]} == {"dead"}


def test_no_changes_means_no_hub_call_at_all(local):
    synced(local, ["UA-1"])
    hub = Hub([acc("UA-1")])
    send(local, hub, [item("UA-1")])
    n = len(hub.calls)
    snap.send([item("UA-1")], DF, http=hub, today=TODAY)
    assert len(hub.calls) == n


def test_more_than_500_rows_go_in_calls_of_at_most_500(local):
    names = [f"UA-{i}" for i in range(300)]
    synced(local, names)
    hub = Hub([acc(n) for n in names])
    send(local, hub, [item(n) for n in names])
    sizes = [len(p["body"]["rows"]) for p in hub.posts]
    assert sum(sizes) == 600 and max(sizes) <= snap.MAX_ROWS == 500 and len(sizes) == 2


def test_another_user_signing_in_on_the_machine_starts_from_scratch(local):
    synced(local, ["UA-1"])
    hub = Hub([acc("UA-1")])
    send(local, hub, [item("UA-1")])
    # ACL-3603: the lead has an own list and an own upload cache; the first person's list says nothing about it.
    assert send(local, hub, [item("UA-1")], key=LEAD_KEY)["status"] == "unchanged" and len(hub.posts) == 1
    from config import paths

    ua._save_state(["UA-1"], "")
    assert paths.person_dir() != str(local)
    assert send(local, hub, [item("UA-1")], key=LEAD_KEY)["status"] == "sent" and len(hub.posts) == 2
    send(local, hub, [item("UA-1")])
    assert len(hub.posts) == 2


def test_old_days_are_dropped_from_the_last_sent_file(local):
    synced(local, ["UA-1"])
    hub = Hub([acc("UA-1")])
    send(local, hub, [item("UA-1")])
    snap.send([item("UA-1")], DF, http=hub, today=TODAY + timedelta(days=2))
    saved = json.loads((local / snap.SENT_FILE).read_text(encoding="utf-8"))
    days = {k.rsplit("|", 1)[1] for k in saved["sent"]}
    assert days == {(TODAY + timedelta(days=2)).isoformat(), (TODAY + timedelta(days=1)).isoformat()}


# -- ответы хаба ----------------------------------------------------------------

def test_not_yours_is_not_retried_and_logged_once(local, caplog):
    synced(local, ["UA-1", "UA-2"])
    hub = Hub([acc("UA-1"), acc("UA-2")], reply=lambda p: {
        "written": sum(r["account_name"] != "UA-2" for r in p["rows"]),
        "skipped": [{"account_name": "UA-2", "reason": "not_yours"} for r in p["rows"] if r["account_name"] == "UA-2"]})
    caplog.set_level(logging.INFO, logger=snap.__name__)
    send(local, hub, [item("UA-1"), item("UA-2")])
    assert len([m for m in caplog.messages if "not_yours" in m or "not assigned" in m]) == 1
    changed = book((D0, "Peru", "UA-1", 11.0, 4, 1), (D0, "Peru", "UA-2", 50.0, 1, 0))
    snap.send([item("UA-1"), item("UA-2")], changed, http=hub, today=TODAY)
    assert len(hub.posts) == 2
    assert {r["account_name"] for r in hub.posts[1]["body"]["rows"]} == {"UA-1"}
    assert len([m for m in caplog.messages if "not_yours" in m or "not assigned" in m]) == 1


def test_invalid_rows_are_not_resent_until_they_change(local):
    synced(local, ["UA-1"])
    hub = Hub([acc("UA-1")], reply=lambda p: {"written": 0, "skipped": [
        {"account_name": r["account_name"], "reason": "invalid"} for r in p["rows"]]})
    send(local, hub, [item("UA-1")])
    snap.send([item("UA-1")], DF, http=hub, today=TODAY)
    assert len(hub.posts) == 1


def test_hub_down_sends_nothing_and_the_rows_go_out_on_the_next_build(local):
    synced(local, ["UA-1"])
    down = Hub([acc("UA-1")], down=True)
    out = send(local, down, [item("UA-1")])
    assert out["status"] == "failed" and not down.posts
    hub = Hub([acc("UA-1")])
    snap.send([item("UA-1")], DF, http=hub, today=TODAY)
    assert {(r["account_name"], r["day"]) for r in rows_of(hub)} == {("UA-1", D0), ("UA-1", D1)}


def test_hub_error_status_keeps_rows_for_the_next_build(local):
    synced(local, ["UA-1"])
    bad = Hub([acc("UA-1")], status=503)
    assert send(local, bad, [item("UA-1")])["status"] == "failed"
    hub = Hub([acc("UA-1")])
    snap.send([item("UA-1")], DF, http=hub, today=TODAY)
    assert len(hub.posts) == 1


def test_no_key_sends_nothing(local):
    synced(local, ["UA-1"])
    hub = Hub([acc("UA-1")])
    out = snap.send([item("UA-1")], DF, http=hub, today=TODAY)
    assert out["status"] == "no_key" and hub.calls == []
    assert not (local / snap.SENT_FILE).exists()


def test_no_workbook_still_sends_states(local):
    synced(local, ["UA-1"])
    hub = Hub([acc("UA-1")])
    send(local, hub, [item("UA-1", state="new")], df=None)
    assert {(r["state"], r["spend"]) for r in rows_of(hub)} == {("new", None)}


# -- запуск из сборки Home -------------------------------------------------------

def test_schedule_without_key_starts_nothing(local, monkeypatch):
    started = []
    monkeypatch.setattr(threading, "Thread", lambda *a, **k: started.append(1))
    assert snap.schedule({"countries": [{"country": "Peru", "rows": [{"account": "UA-1", "state": {"key": "active"}}]}]},
                         DF) is False
    assert started == []


def test_schedule_runs_in_the_background_and_never_raises(local, monkeypatch):
    ua._save_key(KEY)
    synced(local, ["UA-1"])
    calls = []

    def boom(items, df, **kw):
        calls.append(items)
        raise RuntimeError("hub exploded")

    monkeypatch.setattr(snap, "send", boom)
    view = {"countries": [
        {"country": "Peru", "rows": [{"account": "UA-1", "workbook_alias": "", "state": {"key": "issue", "short_reason": "blocked"}}]},
        {"country": "Chile", "virtual": True, "rows": []},
    ]}
    assert snap.schedule(view, DF) is True
    snap.wait_idle(5)
    assert len(calls) == 1 and len(calls[0]) == 1
    got = calls[0][0]
    assert {k: got[k] for k in ("account", "alias", "country", "state", "reason")} == \
        {"account": "UA-1", "alias": "", "country": "Peru", "state": "issue", "reason": "blocked"}
    assert set(got["row"]) == set(snap._STATE_INPUTS)


def test_a_second_schedule_while_one_is_running_is_skipped(local, monkeypatch):
    ua._save_key(KEY)
    gate = threading.Event()
    calls = []

    def slow(items, df, **kw):
        calls.append(1)
        gate.wait(5)

    monkeypatch.setattr(snap, "send", slow)
    view = {"countries": [{"country": "Peru", "rows": [{"account": "UA-1", "state": {"key": "active"}}]}]}
    try:
        assert snap.schedule(view, DF) is True
        assert snap.schedule(view, DF) is False
    finally:
        gate.set()
    assert snap.wait_idle(5)
    assert calls == [1]


def test_home_render_schedules_snapshots_from_the_account_map(local, monkeypatch):
    """Сборка Home передаёт отправке ту же карту и ту же книгу."""
    from fastapi.testclient import TestClient

    from src.web import app as web

    real_build = web._build_account_map_view
    views = []
    seen = []
    monkeypatch.setattr(web, "_page_ready", lambda *a, **k: True)
    monkeypatch.setattr(web, "get_cached_report", lambda *a, **k: ({"countries": []}, DF, []))
    monkeypatch.setattr(web, "report_for_period", lambda report, *a, **k: report)
    monkeypatch.setattr(web, "_build_account_map_view", lambda *a, **k: views.append(real_build(*a, **k)) or views[-1])

    def record(v, df):
        seen.append((v, df))
        return True

    monkeypatch.setattr(snap, "schedule", record)
    res = TestClient(web.app, base_url="http://localhost", raise_server_exceptions=False).get("/")
    assert res.status_code == 200, res.text[:3000]
    assert len(seen) == 1 and seen[0][0] is views[-1] and seen[0][1] is DF


def test_items_come_from_the_real_home_account_map(local, monkeypatch, tmp_path):
    from src.web import account_links as links
    from src.web.app import _build_account_map_view

    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: str(tmp_path / "nope.csv"))
    monkeypatch.setattr("src.web.app.get_ad_account_map_path", lambda: str(tmp_path / "nope.csv"))
    links.link("UA-1", "country", "Peru")
    report = {"countries": [{"country": "Peru", "account_rows": [{"account_label": "UA-1", "account_excel": {
        "has_data": True, "spend": 1.0, "leads": 1, "deposits": 0, "cpl": 1.0, "cpa": None, "cr": 0.0}}]}]}
    view = _build_account_map_view(report)
    items = snap.items_from_view(view)
    assert [(i["account"], i["country"]) for i in items] == [("UA-1", "Peru")]
    assert items[0]["state"] in snap.STATES
    synced(local, ["UA-1"])
    ua._save_key(KEY)
    hub = Hub([acc("UA-1")])
    snap.send(items, DF, http=hub, today=TODAY)
    got = {r["day"]: r for r in rows_of(hub)}
    assert got[D0]["spend"] == 10.0 and got[D1]["spend"] == 20.5


def test_accounts_only_on_this_machine_never_call_the_hub(local):
    synced(local, ["UA-1"], sync_hidden=["UA-9"])
    hub = Hub([acc("UA-1")])
    out = send(local, hub, [item("LOCAL-1"), item("UA-9")])
    assert out["status"] == "unchanged" and hub.calls == []


# -- ревью: пути ошибок и правила данных --------------------------------------------

def test_state_follows_the_days_numbers_not_the_period_on_screen(local):
    """Карта Home считает «active по спенду» за выбранный период; снимок — по числам самого дня."""
    synced(local, ["UA-1"])
    ua._save_key(KEY)
    base = {"account": "UA-1", "workbook_alias": "", "status": {}, "in_workbook": True}
    month = {"countries": [{"country": "Peru", "rows": [dict(base, spend=500.0, has_data=True,
                                                              state={"key": "active"})]}]}
    today = {"countries": [{"country": "Peru", "rows": [dict(base, spend=0, has_data=False,
                                                              state={"key": "unknown"})]}]}
    df = book((D0, "Peru", "UA-1", 10.0, 4, 1))
    hub = Hub([acc("UA-1")])
    snap.send(snap.items_from_view(month), df, http=hub, today=TODAY)
    first = {r["day"]: r["state"] for r in rows_of(hub)}
    snap.send(snap.items_from_view(today), df, http=hub, today=TODAY)
    assert len(hub.posts) == 1, "switching the period on Home must not change the snapshot"
    from src.web import account_state as astate

    expect = astate.account_state({**base, "spend": 10.0, "has_data": True}, TODAY)["key"]
    assert first[D0] == expect


def test_a_day_without_numbers_does_not_wipe_numbers_already_sent(local):
    synced(local, ["UA-1"])
    hub = Hub([acc("UA-1")])
    send(local, hub, [item("UA-1")])
    snap.send([item("UA-1")], None, http=hub, today=TODAY)
    assert len(hub.posts) == 1
    snap.send([item("UA-1", state="dead")], None, http=hub, today=TODAY)
    again = {r["day"]: r for r in hub.posts[1]["body"]["rows"]}
    assert again[D0]["state"] == "dead" and again[D0]["spend"] == 10.0 and again[D0]["leads"] == 4


def test_an_account_assigned_later_in_the_day_is_sent_after_the_next_sync(local):
    synced(local, ["UA-1", "UA-9"])
    hub = Hub([acc("UA-1")])          # UA-9 в файле синхронизации, но на хабе не назначен
    send(local, hub, [item("UA-1"), item("UA-9")])
    n = len(hub.calls)
    changed = book((D0, "Peru", "UA-9", 1.0, 1, 0))
    assert snap.send([item("UA-9")], changed, http=hub, today=TODAY)["status"] == "unchanged"
    assert len(hub.calls) == n, "same sync: no new hub call for an account known to be unassigned"
    (local / "server_accounts.json").write_text(json.dumps(
        {"names": ["UA-1", "UA-9"], "etag": '"e2"', "sync_hidden": []}), encoding="utf-8")
    hub.accounts = [acc("UA-1"), acc("UA-9")]
    snap.send([item("UA-9")], changed, http=hub, today=TODAY)
    assert {r["account_name"] for r in hub.posts[-1]["body"]["rows"]} == {"UA-9"}


def test_my_accounts_refused_is_a_failure_with_no_post_and_a_sign_in_hint(local, caplog):
    synced(local, ["UA-1"])
    ua._save_key(KEY)

    def refusing(method, url, headers, body):
        return (401, {}, None) if url.endswith("/v1/my-accounts") else (500, {}, None)

    caplog.set_level(logging.INFO, logger=snap.__name__)
    assert snap.send([item("UA-1")], DF, http=refusing, today=TODAY)["status"] == "failed"
    assert any("sign in" in m for m in caplog.messages)
    hub = Hub([acc("UA-1")])
    snap.send([item("UA-1")], DF, http=hub, today=TODAY)
    assert len(hub.posts) == 1


def test_a_second_chunk_failing_keeps_the_first_and_resends_only_the_rest(local):
    names = [f"UA-{i}" for i in range(300)]
    synced(local, names)
    ua._save_key(KEY)
    for broken in ("status", "network"):
        (local / snap.SENT_FILE).unlink(missing_ok=True)
        posts = []

        def flaky(method, url, headers, body):
            if url.endswith("/v1/my-accounts"):
                return 200, {}, {"accounts": [acc(n) for n in names]}
            posts.append(json.loads(body.decode("utf-8")))
            if len(posts) == 2:
                if broken == "network":
                    raise TimeoutError("timed out")
                return 503, {}, None
            return 200, {}, {"written": len(posts[-1]["rows"]), "skipped": []}

        assert snap.send([item(n) for n in names], DF, http=flaky, today=TODAY)["status"] == "failed"
        hub = Hub([acc(n) for n in names])
        snap.send([item(n) for n in names], DF, http=hub, today=TODAY)
        assert len(rows_of(hub)) == 100, broken
        assert {(r["account_name"], r["day"]) for r in rows_of(hub)} == \
            {(r["account_name"], r["day"]) for r in posts[1]["rows"]}, broken


def test_a_garbage_hub_reply_is_not_called_unreachable_and_rows_are_kept(local, caplog):
    synced(local, ["UA-1"])
    caplog.set_level(logging.INFO, logger=snap.__name__)
    hub = Hub([acc("UA-1")], reply={"written": "2", "skipped": "nope"})
    out = send(local, hub, [item("UA-1")])
    assert out["status"] == "sent"
    assert not any("unreachable" in m for m in caplog.messages)
    assert any("wrote" in m for m in caplog.messages)


def test_reply_200_without_a_json_body_fails_and_retries(local):
    synced(local, ["UA-1"])
    ua._save_key(KEY)

    def empty(method, url, headers, body):
        return (200, {}, {"accounts": [acc("UA-1")]}) if url.endswith("/v1/my-accounts") else (200, {}, None)

    assert snap.send([item("UA-1")], DF, http=empty, today=TODAY)["status"] == "failed"
    hub = Hub([acc("UA-1")])
    snap.send([item("UA-1")], DF, http=hub, today=TODAY)
    assert len(hub.posts) == 1


def test_schedule_releases_the_lock_when_the_view_is_broken(local, monkeypatch):
    ua._save_key(KEY)
    monkeypatch.setattr(snap, "send", lambda items, df, **kw: None)
    assert snap.schedule({"countries": [{"country": "Peru", "rows": ["not-a-dict"]}]}, DF) is False
    good = {"countries": [{"country": "Peru", "rows": [{"account": "UA-1", "state": {"key": "active"}}]}]}
    assert snap.schedule(good, DF) is True


def test_unknown_state_becomes_unknown_and_long_names_are_cut(local):
    long = "U" * 250
    synced(local, ["UA-1", long])
    hub = Hub([acc("UA-1"), acc(long)])
    send(local, hub, [item("UA-1", state="weird"), item(long)])
    rows = rows_of(hub)
    assert {r["state"] for r in rows if r["account_name"] == "UA-1"} == {"unknown"}
    assert all(len(r["account_name"]) <= 200 for r in rows)


def test_the_module_uses_no_timers_or_loops():
    import inspect

    text = inspect.getsource(snap)
    for banned in ("Timer(", "sched.", "while ", "sleep("):
        assert banned not in text, banned


def test_home_renders_with_a_key_while_the_hub_is_down(local, monkeypatch):
    from fastapi.testclient import TestClient

    from src.web import app as web

    ua._save_key(KEY)
    synced(local, ["UA-1"])
    tried = []

    def down(*a, **k):
        tried.append(a[1])
        raise OSError("hub is down")

    monkeypatch.setattr(ua, "_urllib_http", down)
    monkeypatch.setattr(web, "_page_ready", lambda *a, **k: True)
    monkeypatch.setattr(web, "get_cached_report", lambda *a, **k: ({"countries": []}, DF, []))
    monkeypatch.setattr(web, "report_for_period", lambda report, *a, **k: report)
    monkeypatch.setattr(snap, "items_from_view", lambda view: [item("UA-1")])
    res = TestClient(web.app, base_url="http://localhost").get("/")
    assert res.status_code == 200
    assert snap.wait_idle(5)
    # Главная в фоне спрашивает ещё и команды: этот вызов может прийти первым.
    sends = [url for url in tried if not url.endswith("/v1/company-teams")]
    assert sends and sends[0].endswith("/v1/my-accounts")


def test_home_renders_even_if_starting_the_send_raises(local, monkeypatch):
    from fastapi.testclient import TestClient

    from src.web import app as web

    def boom(view, df):
        raise RuntimeError("schedule broke")

    monkeypatch.setattr(snap, "schedule", boom)
    monkeypatch.setattr(web, "_page_ready", lambda *a, **k: True)
    monkeypatch.setattr(web, "get_cached_report", lambda *a, **k: ({"countries": []}, DF, []))
    monkeypatch.setattr(web, "report_for_period", lambda report, *a, **k: report)
    assert TestClient(web.app, base_url="http://localhost").get("/").status_code == 200
