"""ACL-3603: what a person sees depends on who is signed in, not on the computer. The Hub is a double; every computer is a
temporary folder."""
from __future__ import annotations

import asyncio
import csv
import json
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from config import paths, signed_in, token_vault
from src.web import account_links, account_move, hidden_accounts
from src.web import user_accounts as ua

A, B, C = "first@example.test", "second@example.test", "third@example.test"
FIELDS = ("ad_account_id", "page_id", "page_name", "country", "multilogin_instance", "folder_id", "profile_id")


class Client:
    """The app over httpx directly: every middleware runs, no socket."""

    def __init__(self, app):
        self.app = app

    def __getattr__(self, method):
        def call(path, **kw):
            async def go():
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, client=("127.0.0.1", 1)),
                                             base_url="http://localhost") as c:
                    return await c.request(method.upper(), path, **kw)
            return asyncio.run(go())
        return call


def key(email):
    return f"{email}.1999999999." + "a" * 64


class Hub:
    """Assignments, countries and hidden accounts per person, with the answers of the real routes."""

    def __init__(self):
        self.rows, self.links, self.hidden, self.calls, self.down = {}, {}, {}, [], False
        self.no_binding, self.unreadable, self.visible = False, None, {}

    def give(self, email, name, removed=False, **fields):
        self.rows.setdefault(email, {})[name] = {
            "account_name": name, **{f: "" for f in FIELDS}, **fields, "removed_at": "2026-01-01" if removed else None}

    def names(self, email):
        return sorted(n for n, r in self.rows.get(email, {}).items() if not r["removed_at"])

    def sent(self, path):
        return [(who, body) for _m, p, who, body in self.calls if p == path]

    def __call__(self, method, url, headers, raw):
        if self.down:
            raise OSError("no network")
        path, body = urlsplit(url).path, json.loads(raw) if raw else None
        if path == "/v1/session":
            who = body["google_access_token"].removeprefix("access-for-")
            self.calls.append((method, path, who, None))
            return 200, {}, {"key": key(who)}
        who = ua._email_of(headers["Authorization"].removeprefix("Bearer "))
        self.calls.append((method, path, who, body))
        mine = self.rows.setdefault(who, {})
        if path == "/v1/my-accounts":
            answer = sorted(mine.values(), key=lambda r: r["account_name"])
            etag = str(hash(json.dumps(answer)))
            return (304, {"etag": etag}, None) if headers.get("If-None-Match") == etag \
                else (200, {"etag": etag}, {"accounts": json.loads(json.dumps(answer))})
        if path == "/v1/my-accounts/add":
            if any(row["account_name"] == self.unreadable for row in body["rows"]):
                return 400, {}, {"error": "bad row"}
            results = []
            for row in body["rows"]:
                assert set(row) <= {"account_name", *FIELDS}
                name = row["account_name"]
                holder = next((e for e, rows in self.rows.items() if e != who and name in rows
                               and not rows[name]["removed_at"]), None)
                if holder:
                    results.append({"account_name": name, "status": "taken", "by_name": "Someone Else"})
                elif name in self.names(who):
                    results.append({"account_name": name, "status": "already_mine"})
                else:
                    self.give(who, name, **{k: v for k, v in row.items() if k != "account_name"})
                    results.append({"account_name": name, "status": "added"})
            return 200, {}, {"results": results}
        if path == "/v1/my-accounts/binding":
            if self.no_binding:
                return 404, {}, {"error": "not found"}
            assert set(body["fields"]) <= set(FIELDS) and all(body["fields"].values())
            if "refuse-me" in body["fields"].values():
                return 400, {}, {"error": "bad value"}
            if body["account_name"] not in self.names(who):
                return 403, {}, {"code": "scope"}
            mine[body["account_name"]].update(body["fields"])
            return 200, {}, {"ok": True}
        if path == "/v1/operational-scope":
            seen = [who, *self.visible.get(who, [])]
            return 200, {}, {"accounts": [{**r, "user_email": e} for e in seen for r in self.rows.get(e, {}).values()
                                          if not r["removed_at"]]}
        if path == "/v1/my-settings":
            links, hidden = self.links.setdefault(who, {}), self.hidden.setdefault(who, {})
            if method == "POST":
                for x in body["links"]:
                    links[(x["account_name"], x["kind"], x["value"])] = "2026-01-01" if x.get("removed") else None
                for x in body["hidden"]:
                    hidden[x["account_name"]] = x["hidden"]
                return 200, {}, {"ok": True}
            return 200, {}, {"links": [{"account_name": n, "kind": k, "value": v, "removed_at": gone}
                                       for (n, k, v), gone in links.items()],
                             "hidden": [{"account_name": n, "hidden": h} for n, h in hidden.items()]}
        return 404, {}, {}


@pytest.fixture
def hub(monkeypatch):
    double = Hub()
    monkeypatch.setattr(token_vault, "read_secret_text", lambda p: Path(p).read_text(encoding="utf-8"))
    monkeypatch.setattr(token_vault, "write_secret_text", lambda p, v: Path(p).write_text(v, encoding="utf-8"))
    monkeypatch.setattr(ua, "_google_access_token", lambda: f"access-for-{ua._google_token_info()['email']}")
    monkeypatch.setattr(ua, "token_status", lambda: "ok" if Path(paths.get_google_oauth_token_path()).is_file() else "none")
    monkeypatch.setattr(ua, "_urllib_http", double)
    monkeypatch.setattr(paths, "AD_ACCOUNT_MAP_DEFAULT", "missing.csv")
    for name in ("ACL_WEB_USER", "META_AD_ACCOUNT_MAP_PATH", "GSHEET_OAUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ACL_LIBRARY_TOKEN", "")
    return double


@pytest.fixture
def computer(tmp_path, monkeypatch):
    def use(name="one"):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        monkeypatch.setenv("ACL_CONFIG_DIR", str(folder))
        return folder
    return use


def grant(email):
    Path(paths.get_google_oauth_token_path()).write_text(
        json.dumps({"refresh_token": f"grant-for-{email}", "email": email}), encoding="utf-8")


def sign_in(email):
    """The person's grant and key change exactly as `change_desktop_google_session` does it, without the browser."""
    ua._forget_key(blocked=True)
    grant(email)
    assert ua.open_session(ua._urllib_http, ua._google_access_token, expected_email=email)
    return ua.sync()


def shown():
    path = Path(paths.get_ad_account_map_path())
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig"))) if path.is_file() else []
    hidden = hidden_accounts.load()
    return {r["account_name"]: r for r in rows if hidden_accounts._key(r["account_name"]) not in hidden}


def countries():
    return sorted((x["account_name"], x["value"]) for x in account_links.load() if x["account_name"])


def older_computer(folder, *, synced_by, key_of, rows, links=()):
    """Files of the version before this change: one map, and a session that also named the first person."""
    write_map(folder / "ad_account_map.csv", rows)
    (folder / "settings_sync.json").write_text(json.dumps({"email": synced_by, "hidden": [], "links": []}), "utf-8")
    (folder / "account_links.csv").write_text(
        "account_name,kind,value\n" + "".join(f"{n},country,{v}\n" for n, v in links), "utf-8")
    grant(key_of)
    (folder / "user_session.json").write_text(json.dumps(
        {"key": key(key_of), "google_binding": ua._google_binding(), "workspace_" + "email": synced_by}), "utf-8")


def write_map(path, rows):
    columns = ["account_name", *FIELDS, "proxy_host", "proxy_pass", "tracking_link"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, columns)
        writer.writeheader()
        writer.writerows(rows)


# -- another sign-in -------------------------------------------------------------

def test_a_b_a_shows_each_person_their_own_accounts_and_countries(hub, computer):
    computer()
    hub.give(A, "Alpha 1", country="Peru", profile_id="p-a")
    hub.give(B, "Beta 2", country="Chile", profile_id="p-b")
    for email, name, country in ((A, "Alpha 1", "Peru"), (B, "Beta 2", "Chile"), (A, "Alpha 1", "Peru")):
        # Before this change the second sign-in answered `other_workspace` and changed nothing.
        assert sign_in(email)["status"] in ("updated", "not_modified")
        assert set(shown()) == {name} and countries() == [(name, country)]


def test_the_same_person_has_the_same_list_on_two_computers_and_on_the_web(hub, computer, monkeypatch):
    computer("one")
    hub.give(A, "Alpha 1", country="Peru", multilogin_instance="B", folder_id="f-1", profile_id="p-1", ad_account_id="act_11")
    sign_in(A)
    account_links.link("Alpha 1", "country", "Chile", buyer="")
    ua.sync()
    first = {n: {f: r[f] for f in FIELDS} for n, r in shown().items()}, countries()
    computer("two")
    sign_in(B)
    sign_in(A)
    assert ({n: {f: r[f] for f in FIELDS} for n, r in shown().items()}, countries()) == first
    web = computer("web")
    ua.save_key_for(web, key(A))
    monkeypatch.setenv("ACL_WEB_USER", A)
    ua.sync()
    assert ({n: {f: r[f] for f in FIELDS} for n, r in shown().items()}, countries()) == first
    assert not (web / "people").exists() and Path(paths.person_dir()) == web


def test_nothing_of_a_is_shown_to_or_sent_as_b(hub, computer):
    from src.web import build_records, builder_drafts, publish_history

    computer()
    sign_in(A)
    ua.queue_pending(A, [{"account_name": "Waiting A"}])
    builder_drafts.save("keep", 1, {"forms": {"pe|Alpha 1": {"campaigns": []}}}, None)
    publish_history.record_job({"job_id": "job-a", "account_label": "Alpha 1", "status": "done"})
    from src.web import draft_status

    draft_status.save(paths.get_draft_status_path(), "Alpha 1", {"state": "done"}, begin=False)
    with signed_in.person_scope(signed_in.signed_in()):
        owner = build_records._owner()
    sign_in(B)
    assert builder_drafts.load() == {} and publish_history.recent() == [] and not Path(paths.get_draft_status_path()).exists()
    assert not [body for who, body in hub.sent("/v1/my-accounts/add") if who == B]
    assert not build_records._may_send({**owner, "record": {}}, ua.load_key(), B)
    sign_in(A)
    assert "keep" in builder_drafts.load() and [r["job_id"] for r in publish_history.recent()] == ["job-a"]
    assert [who for who, body in hub.sent("/v1/my-accounts/add") if body["rows"][0]["account_name"] == "Waiting A"] == [A]


def test_a_running_job_keeps_the_person_who_started_it(hub, computer, monkeypatch):
    from src.web import publish_jobs as jobs

    computer()
    hub.give(A, "Alpha 1", profile_id="p-a")
    sign_in(A)
    monkeypatch.setattr(jobs, "_jobs", {})
    monkeypatch.setattr(jobs, "_job_people", {})
    monkeypatch.setattr(jobs, "use_rpa_publish", lambda: True)
    started, release, seen = threading.Event(), threading.Event(), {}

    def inner(job_id, _slots, **_kw):
        started.set()
        assert release.wait(10)
        seen.update(accounts=set(shown()), key=ua.load_key(), person=signed_in.current())
        jobs._jobs[job_id]["status"] = "done"

    monkeypatch.setattr(jobs, "_run_job_inner", inner)
    job_id = jobs.create_job("Alpha 1", "PE", [], dry_run=True)
    before = Path(paths.get_draft_status_path())
    thread = threading.Thread(target=jobs._run_job, args=(job_id, []), kwargs={"account_label": "Alpha 1"})
    thread.start()
    assert started.wait(10)
    sign_in(B)
    assert not jobs.is_mine(job_id) and A not in json.dumps(jobs.get_job(job_id))
    release.set()
    thread.join(10)
    # A's account and files; no key, because the only key now is B's.
    assert seen == {"accounts": {"Alpha 1"}, "key": "", "person": A}
    jobs._finish(job_id)
    assert before.is_file() and not Path(paths.get_draft_status_path()).exists()
    sign_in(A)
    assert jobs.is_mine(job_id)


def test_signed_out_shows_no_list(hub, computer):
    computer()
    hub.give(A, "Alpha 1", country="Peru")
    sign_in(A)
    ua._forget_key(blocked=True)
    Path(paths.get_google_oauth_token_path()).unlink()
    assert shown() == {} and countries() == [] and not ua.load_key()
    sign_in(A)
    assert set(shown()) == {"Alpha 1"}


def test_a_page_of_the_other_person_cannot_read_or_save_drafts(hub, computer):
    from src.web import app as app_mod, builder_drafts

    computer()
    sign_in(A)
    client = Client(app_mod.app)
    page_a = app_mod._builder_buyer_scope()
    doc = {"name": "keep", "saved_at": 5, "base": None, "data": {"forms": {"pe|Alpha 1": {"campaigns": []}}}}
    assert client.post("/api/builder-state", json=doc).status_code == 200
    result = sign_in(B)
    page_b = app_mod._builder_buyer_scope()
    assert page_b["suffix"] != page_a["suffix"] and result["person"] == page_b["person"]
    assert client.post("/api/builder-state", json=doc).status_code == 409
    assert client.get("/api/builder-state").status_code == 409 and builder_drafts.load() == {}
    assert client.get("/api/builder-state", params={"person": page_b["person"]}).json() == {"ok": True, "docs": {}}


# -- changes go to the Hub --------------------------------------------------------

def _save(**fields):
    from src.web import app as app_mod

    class Body:
        async def json(self):
            return fields

    answer = json.loads(asyncio.run(app_mod.account_map_patch(Body())).body)
    assert answer["ok"], answer
    return answer


def test_an_account_added_by_b_is_in_the_hub_with_its_connection(hub, computer):
    computer()
    sign_in(A)
    sign_in(B)
    binding = {"multilogin_instance": "B", "folder_id": "f-9", "profile_id": "p-9", "ad_account_id": "act_990000000001", "country": "Peru"}
    assert _save(account_name="Gamma 3", **binding)["hub"] == "sent"
    assert hub.names(A) == [] and {f: hub.rows[B]["Gamma 3"][f] for f in binding} == binding
    ua.sync()
    assert _save(account_name="Gamma 3", profile_id="p-10")["hub"] == "sent"
    assert hub.rows[B]["Gamma 3"]["profile_id"] == "p-10"
    assert hub.sent("/v1/my-accounts/binding")[-1] == (B, {"account_name": "Gamma 3", "fields": {"profile_id": "p-10"}})


def test_offline_shows_the_own_last_list_and_sends_the_change_later(hub, computer):
    folder = computer()
    hub.give(A, "Alpha 1", country="Peru", profile_id="p-1")
    hub.give(B, "Beta 2", country="Chile")
    sign_in(B)
    sign_in(A)
    path = Path(paths.get_ad_account_map_path())
    path.write_text(path.read_text("utf-8").replace("account_name", "tracking_link,account_name", 1).replace(
        "Alpha 1", "https://t.example/x,Alpha 1"), "utf-8")
    hub.down = True
    assert ua.sync()["status"] == "offline" and set(shown()) == {"Alpha 1"} and countries() == [("Alpha 1", "Peru")]
    assert ua.unsaved_names() == set()
    assert _save(account_name="Alpha 1", profile_id="p-2")["hub"] == "pending"
    account_links.link("Alpha 1", "country", "Chile", buyer="")
    assert ua.unsaved_names() == {"alpha 1"}
    assert "t.example" not in (folder / "hub_pending_adds.json").read_text("utf-8")
    # The Hub is back but does not know the route yet: the list it sends does not undo the waiting change.
    hub.down, hub.no_binding = False, True
    hub.rows[A]["Alpha 1"]["page_id"] = "77"
    assert ua.sync()["pending_left"] == 1
    assert shown()["Alpha 1"]["profile_id"] == "p-2" and shown()["Alpha 1"]["page_id"] == "77"
    hub.no_binding = False
    ua.sync()
    assert hub.rows[A]["Alpha 1"]["profile_id"] == "p-2" and ua.unsaved_names() == set()
    assert shown()["Alpha 1"]["tracking_link"] == "https://t.example/x"
    assert ("Alpha 1", "country", "Chile") in hub.links[A]
    assert not any("t.example" in json.dumps(c) for c in hub.calls)


def test_a_refused_key_keeps_the_persons_own_list_on_screen(hub, computer):
    computer()
    hub.give(A, "Alpha 1")
    hub.give(B, "Beta 2")
    sign_in(A)
    sign_in(B)
    ua._forget_key()
    assert not ua.load_key() and set(shown()) == {"Beta 2"}


# -- the one-time change -----------------------------------------------------------

ROWS = [
    {"account_name": "Free 1", "profile_id": "p-1", "folder_id": "f-1", "multilogin_instance": "A", "ad_account_id": "act_1",
     "country": "Peru", "proxy_host": "proxy.local", "proxy_pass": "secret", "tracking_link": "https://t.example/1"},
    {"account_name": "Taken 2", "profile_id": "p-2", "country": "Peru", "proxy_host": "proxy.local", "tracking_link": "https://t.example/2"},
    {"account_name": "Mine 3", "profile_id": "p-3", "country": "Chile", "tracking_link": "https://t.example/3"},
]
LINKS = [("Free 1", "Peru"), ("Taken 2", "Peru"), ("Mine 3", "Chile")]


def test_one_time_change_on_the_reported_computer(hub, computer):
    """The files hold the list of the first person, the signed-in person works with it and has nothing in the Hub."""
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS, links=LINKS)
    forms = {"pe|Free 1": {"campaigns": [{"id": "x"}]}, "pe|Taken 2": {"campaigns": []}}
    from src.web import builder_drafts

    drafts = builder_drafts.path().name                    # the selected buyer may be part of the name
    (folder / drafts).write_text(json.dumps(
        {"docs": {"keep": {"saved_at": 1, "data": {"v": 4, "forms": forms}}}}), "utf-8")
    original = {n: (folder / n).read_bytes() for n in ("ad_account_map.csv", "account_links.csv", drafts)}
    hub.give(A, "Taken 2")
    hub.give(B, "Mine 3", profile_id="p-3")
    assert shown() == {}                                   # never the first person's list, not even before the Hub answers
    ua.sync()
    assert hub.names(B) == ["Free 1", "Mine 3"] and hub.names(A) == ["Taken 2"]
    assert hub.rows[B]["Free 1"]["profile_id"] == "p-1" and hub.rows[B]["Free 1"]["folder_id"] == "f-1"
    assert set(shown()) == {"Free 1", "Mine 3"} and countries() == [("Free 1", "Peru"), ("Mine 3", "Chile")]
    assert shown()["Free 1"]["proxy_pass"] == "secret" and shown()["Mine 3"]["tracking_link"] == "https://t.example/3"
    assert list(builder_drafts.load()["keep"]["data"]["forms"]) == ["pe|Free 1"]
    assert [(n["account_name"], n["by_name"], n["reason"]) for n in ua.take_attention(B)] == [
        ("Taken 2", "Someone Else", "not_moved")]
    assert {n: (folder / n).read_bytes() for n in original} == original
    assert not re.search("proxy|secret|t.example", json.dumps(hub.calls))
    adds = len(hub.sent("/v1/my-accounts/add"))
    ua.sync()
    sign_in(C)
    assert shown() == {} and len(hub.sent("/v1/my-accounts/add")) == adds      # once, and not for the next person


def test_one_time_change_on_the_persons_own_computer_keeps_every_row(hub, computer):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=A, rows=ROWS, links=LINKS)
    hub.give(B, "Taken 2")
    hub.give(A, "Mine 3", profile_id="p-3")
    assert set(shown()) == {"Free 1", "Taken 2", "Mine 3"}  # nothing changes until the Hub has answered
    hub.down = True
    ua.sync()
    assert set(shown()) == {"Free 1", "Taken 2", "Mine 3"} and not (folder / account_move.LEFT_FILE).exists()
    hub.down = False
    ua.sync()
    assert hub.names(A) == ["Free 1", "Mine 3"] and hub.names(B) == ["Taken 2"]
    assert set(shown()) == {"Free 1", "Mine 3"} and countries() == [("Free 1", "Peru"), ("Mine 3", "Chile")]
    left = json.loads((folder / account_move.LEFT_FILE).read_text("utf-8"))["entries"]
    assert [(e["row"]["account_name"], e["row"]["proxy_host"], e["row"]["tracking_link"], e["with"]) for e in left] == [
        ("Taken 2", "proxy.local", "https://t.example/2", "Someone Else")]
    assert left[0]["links"] == [{"account_name": "Taken 2", "kind": "country", "value": "Peru"}]
    assert shown()["Free 1"]["proxy_pass"] == "secret"
    sign_in(B)
    assert set(shown()) == {"Taken 2"} and shown()["Taken 2"].get("proxy_host", "") == ""


def test_an_account_shared_with_somebody_else_stays_and_a_removed_one_is_not_claimed(hub, computer):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=A, rows=ROWS)
    hub.give(A, "Taken 2", profile_id="p-2")
    hub.give(B, "Taken 2", profile_id="p-2")
    hub.give(A, "Free 1", removed=True)
    ua.sync()
    assert "Taken 2" in shown() and hub.names(A) == ["Mine 3", "Taken 2"]
    assert hub.rows[A]["Free 1"]["removed_at"]


def test_a_failed_half_of_the_one_time_change_is_repeated(hub, computer, monkeypatch):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS)
    monkeypatch.setattr(account_move, "CHUNK", 1)
    real, calls = ua.add_to_hub, []

    def second_fails(rows, http=None):
        calls.append(rows)
        return {"status": "offline", "email": B, "error": "x"} if len(calls) == 2 else real(rows, http)

    monkeypatch.setattr(ua, "add_to_hub", second_fails)
    ua.sync()
    assert signed_in.label(folder).get("checked") == []
    ua.sync()
    assert set(shown()) == {"Free 1", "Taken 2", "Mine 3"} and hub.names(B) == ["Free 1", "Mine 3", "Taken 2"]
    assert shown()["Free 1"]["proxy_pass"] == "secret"


def test_one_row_the_hub_cannot_read_does_not_hold_the_others(hub, computer):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS)
    hub.unreadable = "Mine 3"
    ua.sync()
    assert hub.names(B) == ["Free 1", "Taken 2"] and set(shown()) == {"Free 1", "Taken 2", "Mine 3"}
    assert [(n["account_name"], n["reason"]) for n in ua.take_attention(B)] == [("Mine 3", "refused")]


# -- fields the Hub row does not have -------------------------------------------------

FULL = {"account_name": "Known 1", "profile_id": "p-1", "folder_id": "f-1", "multilogin_instance": "B", "country": "Peru",
        "ad_account_id": "act_1", "proxy_host": "proxy.local", "proxy_pass": "secret", "tracking_link": "https://t.example/1"}


@pytest.mark.parametrize("first", [A, B])
def test_missing_connection_fields_go_to_the_hub_when_its_list_is_not_empty(hub, computer, first):
    """The accounts were written into the Hub by an admin with the names only; the connection is on this computer."""
    folder = computer()
    older_computer(folder, synced_by=first, key_of=B, rows=[FULL, {**FULL, "account_name": "Half 2", "profile_id": "p-2",
                                                                   "ad_account_id": ""}])
    hub.give(B, "Known 1")
    hub.give(B, "Half 2", country="Peru")
    hub.give(B, "Only in Hub 3", profile_id="p-3")
    ua.sync()
    for name, profile, act in (("Known 1", "p-1", "act_1"), ("Half 2", "p-2", "")):
        assert {f: hub.rows[B][name][f] for f in ("profile_id", "folder_id", "multilogin_instance", "ad_account_id", "country")} \
            == {"profile_id": profile, "folder_id": "f-1", "multilogin_instance": "B", "ad_account_id": act, "country": "Peru"}
        # The empty Hub values erased nothing here.
        assert (shown()[name]["profile_id"], shown()[name]["proxy_pass"], shown()[name]["tracking_link"]) == (
            profile, "secret", "https://t.example/1")
    assert not re.search("proxy|secret|t.example", json.dumps(hub.calls)) and ua.take_attention(B) == []
    sent = len(hub.sent("/v1/my-accounts/binding"))
    ua.sync()
    ua.sync()
    assert len(hub.sent("/v1/my-accounts/binding")) == sent == 2


def test_an_account_written_into_the_hub_after_the_one_time_change_is_filled_too(hub, computer):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=A, rows=[])
    ua.sync()
    write_map(folder / "ad_account_map.csv", [FULL])
    hub.give(A, "Known 1")
    ua.sync()
    assert hub.rows[A]["Known 1"]["profile_id"] == "p-1"
    # A value this computer learns later is sent as well, although the Hub list has not changed.
    write_map(folder / "ad_account_map.csv", [{**FULL, "page_id": "77"}])
    ua.sync()
    assert hub.rows[A]["Known 1"]["page_id"] == "77"


def test_a_different_value_in_the_hub_is_reported_and_never_replaced(hub, computer):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=[FULL])
    hub.give(B, "Known 1", profile_id="p-other", ad_account_id="act_1")
    ua.sync()
    ua.sync()
    # The folder and the slot belong to the profile of this computer, so they are not sent for the other profile.
    assert hub.sent("/v1/my-accounts/binding") == [] and hub.rows[B]["Known 1"]["folder_id"] == ""
    assert shown()["Known 1"]["profile_id"] == "p-other"
    note, = ua.take_attention(B)
    assert note["reason"] == "differs" and "p-1 here, p-other in the hub" in note["error"]
    assert (folder / "ad_account_map.csv").read_text("utf-8").count("p-1") == 1
    entry, = json.loads((folder / account_move.LEFT_FILE).read_text("utf-8"))["entries"]
    assert entry["row"]["profile_id"] == "p-1" and entry["row"]["proxy_pass"] == "secret"


def test_a_team_lead_does_not_replace_the_value_of_a_colleague_through_a_shared_account(hub, computer):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=A, rows=[FULL])
    hub.give(A, "Known 1")
    hub.give(B, "Known 1", profile_id="p-other")
    hub.visible[A] = [B]
    ua.sync()
    ua.sync()
    assert hub.sent("/v1/my-accounts/binding") == [(A, {"account_name": "Known 1", "fields": {"country": "Peru"}})]
    assert [n["reason"] for n in ua.take_attention(A)] == ["not_filled"]


def test_filling_is_repeated_after_a_failure_and_one_refused_value_does_not_hold_the_rest(hub, computer):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=A, rows=[{**FULL, "ad_account_id": "refuse-me"}])
    hub.give(A, "Known 1")
    hub.no_binding = True
    ua.sync()
    assert hub.rows[A]["Known 1"]["profile_id"] == ""
    hub.no_binding = False
    ua.sync()
    assert hub.rows[A]["Known 1"]["profile_id"] == "p-1" and hub.rows[A]["Known 1"]["country"] == "Peru"
    calls = len(hub.sent("/v1/my-accounts/binding"))
    ua.sync()
    assert len(hub.sent("/v1/my-accounts/binding")) == calls
    assert [n["error"] for n in ua.take_attention(A)] == ["ad account: bad value"]


def test_no_remembered_computer_owner_is_left_in_the_code():
    root = Path(__file__).resolve().parents[1]
    for folder in ("src", "config", "scripts"):
        for path in (root / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="replace")
            assert not re.search("workspace_" + "email|other_" + "workspace|_uses_other_desktop", text), path
