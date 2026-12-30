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
    import src.web.app  # noqa: F401 - its first import protects the saved token, which the plain reader below cannot open

    double = Hub()
    monkeypatch.setattr(token_vault, "read_secret_text", lambda p: Path(p).read_text(encoding="utf-8"))
    monkeypatch.setattr(token_vault, "write_secret_text", lambda p, v: Path(p).write_text(v, encoding="utf-8"))
    monkeypatch.setattr(ua, "_google_access_token", lambda: f"access-for-{ua._google_token_info()['email']}")
    monkeypatch.setattr(ua, "token_status", lambda: "ok" if Path(paths.get_google_oauth_token_path()).is_file() else "none")
    monkeypatch.setattr(ua, "_urllib_http", double)
    monkeypatch.setattr(paths, "AD_ACCOUNT_MAP_DEFAULT", "missing.csv")
    for name in ("ACL_WEB_USER", "META_AD_ACCOUNT_MAP_PATH", "GSHEET_OAUTH_TOKEN", "GSHEET_OAUTH_CLIENT"):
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
    binding = {"multilogin_instance": "B", "folder_id": "f-9", "profile_id": "p-9", "ad_account_id": "act_555555", "country": "Peru"}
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
    assert [(n["account_name"], n.get("by_name"), n["reason"]) for n in ua.take_attention(B)] == [
        ("Free 1", None, "claimed"), ("Taken 2", "Someone Else", "not_moved")]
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
    assert [(n["account_name"], n["reason"]) for n in ua.take_attention(B)] == [
        ("Free 1", "claimed"), ("Taken 2", "claimed"), ("Mine 3", "refused")]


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


# -- review of 310a7c4a9 ----------------------------------------------------------------

def page_of(email_tag):
    return {"X-ACL-Person": email_tag}


@pytest.fixture
def report(monkeypatch, enriched_df):
    """The real report over prepared statistics; every person has the same "Logged as" name."""
    from src.analysis_agent import bi_archive, bi_stats
    from src.analysis_agent import morning_service as ms
    from src.web import cache

    asked = []
    monkeypatch.setattr(bi_stats, "bi_enabled", lambda: False)
    monkeypatch.setattr(bi_archive, "archive_version", lambda: "v1")
    monkeypatch.setattr(bi_archive, "archive_days", lambda: ["2026-12-01"])
    monkeypatch.setattr(ms, "_load_enriched_df", lambda **_k: enriched_df)
    monkeypatch.setattr(ms, "fetch_account_rows", lambda **k: asked.append(k) or [
        {"account_label": "From the sheet", "alias": "From the sheet", "country_code": "MX", "is_ready": True}])
    monkeypatch.setenv("MY_CM_NAME", "Same Manager")
    cache.cache_clear()
    cache.sheet_reads = asked
    yield cache
    del cache.sheet_reads
    cache.cache_clear()


def in_report(cache):
    return {r["account_label"] for r in cache.get_cached_report()[0]["_account_rows"]} - {"From the sheet"}


def test_the_report_in_memory_belongs_to_one_person_and_follows_their_list(hub, computer, report):
    from src.web import app as app_mod

    computer()
    hub.give(A, "ZetaAlpha 1", country="Mexico", profile_id="p-a")
    hub.give(B, "OmegaBeta 2", country="Mexico", profile_id="p-b")
    sign_in(A)
    assert in_report(report) == {"ZetaAlpha 1"} and report.report_ready()
    first = report.get_cached_report()[0]
    page_a = app_mod.report_for_period(first, report.get_cached_report()[1], "2026-12-01", "2026-12-01")
    sign_in(B)
    assert not report.report_ready() and not report.has_entry()        # not even while the memory is short
    assert in_report(report) == {"OmegaBeta 2"}
    assert not app_mod._period_cached(first, "2026-12-01", "2026-12-01") and page_a is not None
    page = Client(app_mod.app).get("/builder-panel", params={"country": app_mod._anchor_slug("Mexico")}).text
    assert "OmegaBeta 2" in page and "ZetaAlpha" not in page
    # An account that comes from the Hub or is removed changes the report at once and without the accounts sheet.
    reads = len(report.sheet_reads)
    hub.give(B, "OmegaBeta 3", country="Mexico")
    ua.sync()
    assert in_report(report) == {"OmegaBeta 2", "OmegaBeta 3"}
    hidden_accounts.set_hidden("OmegaBeta 2", True)
    assert in_report(report) == {"OmegaBeta 3"} and len(report.sheet_reads) == reads
    report.get_cached_report(force_rebuild=True)
    assert len(report.sheet_reads) == reads + 1                        # Refresh does ask the sheet
    account_links.link("OmegaBeta 3", "country", "Chile", buyer="")
    assert report.report_ready()                                       # a country is drawn over the report: no new one
    sign_in(A)
    assert in_report(report) == {"ZetaAlpha 1"}


def test_a_page_built_in_the_background_is_the_page_of_the_person_who_asked(hub, computer, report, monkeypatch):
    from src.web import app as app_mod

    computer()
    hub.give(A, "Alpha 1", country="Mexico")
    hub.give(B, "Beta 2", country="Mexico")
    sign_in(A)
    jobs, who = [], signed_in.signed_in()
    monkeypatch.setattr(app_mod, "start_background_build", lambda job, token=None: jobs.append(job))
    with signed_in.person_scope(who):
        app_mod._start_warm("", "", "all")
    sign_in(B)
    jobs[0]()
    assert not report.report_ready()
    with signed_in.person_scope(who):
        assert report.report_ready() and in_report(report) == {"Alpha 1"}


@pytest.mark.parametrize("before", ["signed_in", "signs_in_again", "signed_out"])
def test_the_reported_computer_with_48_accounts_is_filled_however_the_person_signs_in(hub, computer, before):
    folder = computer()
    rows = [{**FULL, "account_name": f"Acc {i}", "profile_id": f"p-{i}", "ad_account_id": f"act_{1000 + i}"} for i in range(48)]
    older_computer(folder, synced_by=A, key_of=B, rows=rows, links=[("Acc 1", "Peru")])
    for i in range(48):
        hub.give(B, f"Acc {i}", **({"ad_account_id": f"act_{1000 + i}"} if i < 4 else {}))
    if before == "signed_out":
        Path(paths.get_google_oauth_token_path()).unlink()
        (folder / "user_session.json").write_text(json.dumps({"workspace_" + "email": A, "blocked": True}), "utf-8")
    if before == "signed_in":
        ua.sync()
    else:
        hub.down = True                                    # the first sign-in after the update does not reach the Hub
        ua._forget_key(blocked=True)
        grant(B)
        ua.sync()
        hub.down = False
        sign_in(B)
    for i in range(48):
        assert (hub.rows[B][f"Acc {i}"]["profile_id"], hub.rows[B][f"Acc {i}"]["ad_account_id"]) == (f"p-{i}", f"act_{1000 + i}")
    assert shown()["Acc 1"]["proxy_pass"] == "secret" and ("Acc 1", "Peru") in countries() and len(shown()) == 48
    hub.rows[B].clear()
    sign_in(C)                                             # used once: not for whoever comes later
    assert shown() == {} and hub.names(C) == []


def test_the_person_who_worked_here_still_has_the_change_after_somebody_else_signed_in_first(hub, computer):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS)
    hub.give(B, "Mine 3")
    sign_in(C)
    assert shown() == {} and hub.names(C) == []
    sign_in(B)
    assert hub.rows[B]["Mine 3"]["profile_id"] == "p-3" and set(shown()) == {"Free 1", "Taken 2", "Mine 3"}


def test_an_older_version_used_in_between_does_not_start_the_change_again(hub, computer):
    folder = computer()
    hub.give(A, "Alpha 1", profile_id="p-a")
    sign_in(A)
    write_map(folder / "ad_account_map.csv", [{"account_name": "Alpha 1"}, {"account_name": "Only here"}])
    sign_in(B)
    (folder / "user_session.json").write_text(json.dumps(
        {"key": key(B), "google_binding": ua._google_binding(), "workspace_" + "email": B}), "utf-8")
    ua.sync()
    assert hub.names(B) == [] and shown() == {}


@pytest.mark.parametrize("first", [A, B])
def test_accounts_waiting_in_another_persons_queue_are_not_claimed(hub, computer, first):
    folder = computer()
    older_computer(folder, synced_by=first, key_of=B, rows=ROWS, links=LINKS)
    ua.queue_pending(A, [{"account_name": "Free 1", "profile_id": "p-1"}])
    ua.sync()
    assert hub.names(B) == ["Mine 3", "Taken 2"] and set(shown()) == {"Mine 3", "Taken 2"}
    assert {(n["account_name"], n["reason"]) for n in ua.take_attention(B)} == {
        ("Mine 3", "claimed"), ("Taken 2", "claimed"), ("Free 1", "not_moved")}
    sign_in(A)
    assert hub.names(A) == ["Free 1"]


CHANGES = ("/account-map-patch", "/account-map-remove", "/account-links", "/account-link-patch", "/api/accounts-hidden",
           "/api/available-accounts/hidden", "/api/builder-hidden", "/api/account-notes", "/api/user-assign/local-preview",
           "/api/user-assign/local-add", "/api/user-assign/local-ready", "/api/user-assign/send", "/api/user-assign/remove",
           "/mlx-profile-open", "/account-probe/ad-account", "/api/user-assign/local-offered")
BODY = {"account_name": "Added 1", "account": "Added 1", "label": "Added 1", "accounts": ["Added 1"], "text": "Added 1, PE",
        "profile_id": "p", "action": "link", "kind": "country", "value": "Peru", "hidden": True, "link": "https://x.test"}


def sign_out():
    ua._forget_key(blocked=True)
    Path(paths.get_google_oauth_token_path()).unlink()


def signed_out_before_the_update(folder):
    """What the older version leaves after a sign-out."""
    Path(paths.get_google_oauth_token_path()).unlink()
    (folder / "user_session.json").write_text(json.dumps({"workspace_" + "email": A, "blocked": True}), "utf-8")


def files(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def can_sign_in(folder):
    (folder / "oauth_client.json").write_text('{"installed": {"client_id": "synthetic"}}', encoding="utf-8")


@pytest.mark.parametrize("computer_is", ["signed out", "new"])
def test_signed_out_no_account_can_be_added_or_changed(hub, computer, computer_is):
    from src.web import app as app_mod

    folder, client = computer(), Client(app_mod.app)
    if computer_is == "new":
        can_sign_in(folder)
    else:
        sign_in(A)
        sign_out()
    signed_in.tag()
    before = files(folder)
    for path in CHANGES:
        got = client.post(path, json=BODY, headers=page_of(signed_in.tag()))
        assert got.status_code == 403 and got.json()["error"] == "Sign in with Google to add accounts.", path
        assert got.headers["x-acl-sign-in"] == "1", path
    assert files(folder) == before
    # What comes before the sign-in is not refused.
    for path in ("/multilogin-signin", "/multilogin-save-token", "/api/machine-paths", "/api/user-accounts/sync",
                 "/api/user-assign/local-hub-notes"):
        assert "x-acl-sign-in" not in client.post(path, json={}, headers=page_of(signed_in.tag())).headers, path
    sign_in(B)
    assert hub.names(B) == [] and shown() == {}
    assert client.post("/account-map-patch", json=BODY, headers=page_of(signed_in.tag())).json()["ok"]
    assert hub.names(B) == ["Added 1"]


def test_a_computer_without_the_hub_works_as_before(hub, computer):
    from src.web import app as app_mod

    computer()
    client = Client(app_mod.app)
    got = client.post("/account-map-patch", json=BODY, headers=page_of("")).json()
    assert got["ok"] and set(shown()) == {"Added 1"}
    assert client.post("/account-links", json=BODY, headers=page_of("")).json()["ok"] and countries() == [("Added 1", "Peru")]


def test_every_route_that_writes_accounts_needs_a_person():
    """A new route that writes the map, the countries or the removed accounts has to be in the list."""
    import inspect

    from src.web import app as app_mod

    writes = re.compile(r"write_csv_atomic|account_map_patch\(|_user_assign_add_to_map|account_links\.(add_value|link|unlink|place|close)|"
                        r"_hidden\.set_hidden|_bulk_ready_steps")
    found = {r.path for r in app_mod.app.routes if "POST" in (getattr(r, "methods", None) or ())
             and writes.search(inspect.getsource(r.endpoint))}
    assert {"/account-map-patch", "/account-links", "/account-map-remove"} <= found <= app_mod._NEEDS_A_PERSON
    assert app_mod._NEEDS_A_PERSON == set(CHANGES)


def test_row_added_signed_out_does_not_go_to_the_next_person(hub, computer):
    """The reviewer's probe: the row is written past the refusal, as an earlier version did."""
    folder = computer()
    sign_in(A)
    sign_out()
    _save(account_name="Added signed out", profile_id="p")
    for email in (B, A):
        sign_in(email)
        ua.sync()
        assert hub.names(email) == [] and shown() == {}
    assert "Added signed out" in (folder / "people" / "signed-out" / "ad_account_map.csv").read_text("utf-8")


@pytest.mark.parametrize("first", [A, B])
def test_accounts_an_older_version_stored_signed_out_are_told_and_not_claimed(hub, computer, first):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS, links=LINKS)
    (folder / "user_session.json").write_text(json.dumps({"blocked": True}), "utf-8")
    (folder / "hub_pending_adds.json").write_text(json.dumps(
        {"by_email": {"": [{"account_name": "Free 1", "profile_id": "p-1"}]}}), "utf-8")
    sign_in(first)
    ua.sync()
    assert "Free 1" not in hub.names(first) and "Free 1" not in shown()
    assert "Free 1" in offer()["accounts"]
    kept = json.loads((folder / account_move.LEFT_FILE).read_text("utf-8"))["entries"]
    kept = [e for e in kept if e["row"]["account_name"] == "Free 1"]
    source = next(r for r in ROWS if r["account_name"] == "Free 1")
    assert len(kept) == 1 and {k: v for k, v in kept[0]["row"].items() if v} == {k: v for k, v in source.items() if v}
    second = B if first == A else A
    sign_in(second)
    ua.sync()
    assert "Free 1" not in hub.names(second) and "Free 1" not in shown()
    assert add_offered(["Free 1"])["added"] == ["Free 1"]  # their own choice, with everything the computer kept
    assert hub.rows[second]["Free 1"]["folder_id"] == "f-1" and shown()["Free 1"]["proxy_pass"] == "secret"


def test_the_person_is_told_which_accounts_were_saved_for_them(hub, computer):
    from src.web import app as app_mod

    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS)
    ua.sync()
    notes = Client(app_mod.app).post("/api/user-assign/local-hub-notes", json={}, headers=page_of(signed_in.tag())).json()["notes"]
    assert notes == ["ACL saved 3 accounts from this computer to your list in the hub: Free 1, Taken 2, Mine 3. "
                     "Remove any that are not yours."]


def test_a_page_of_the_other_person_cannot_change_anything(hub, computer):
    from src.web import app as app_mod

    computer()
    hub.give(A, "Alpha 1", country="Peru", profile_id="p-a")
    sign_in(A)
    old_page = signed_in.tag()
    client = Client(app_mod.app)
    assert client.post("/account-map-patch", json={"account_name": "Alpha 1", "profile_id": "p-2"},
                       headers=page_of(old_page)).json()["ok"]
    sign_in(B)
    before = sorted(p.name for p in Path(paths.person_dir()).iterdir())
    for path, body in (("/account-map-patch", {"account_name": "New Of A", "profile_id": "p"}),
                       ("/account-links", {"account_name": "New Of A", "kind": "country", "value": "Peru"}),
                       ("/account-map-remove", {"account_name": "Alpha 1"}),
                       ("/api/accounts-hidden", {"account": "Alpha 1", "hidden": True}),
                       ("/api/user-assign/local-add", {"rows": [{"account_name": "New Of A"}]}),
                       ("/goals", {"country": "Peru", "ftd": 5}), ("/rules/save", {}), ("/publish-jobs", {})):
        for headers in (page_of(old_page), {}):           # {}: a page of an older version
            refused = client.post(path, json=body, headers=headers)
            assert refused.status_code == 409 and refused.headers["x-acl-person-changed"] == "1", path
            assert refused.json()["error"] == "Another person is signed in now, so nothing was saved. Reload the page."
    ua.sync()
    assert hub.names(B) == [] and shown() == {} and sorted(p.name for p in Path(paths.person_dir()).iterdir()) == before
    assert client.post("/account-map-patch", json={"account_name": "New Of B", "profile_id": "p"},
                       headers=page_of(signed_in.tag())).json()["ok"] and hub.names(B) == ["New Of B"]


def test_every_changing_route_is_refused_for_the_page_of_another_person(hub, computer):
    """The check is in front of all routes: a route added later is covered without a line of its own."""
    from src.web import app as app_mod

    computer()
    sign_in(A)
    sign_in(B)
    client = Client(app_mod.app)
    routes = {(m, r.path) for r in app_mod.app.routes for m in getattr(r, "methods", None) or ()
              if m not in ("GET", "HEAD", "OPTIONS")}
    assert len(routes) > 100
    allowed = {("POST", p) for p in ("/api/connections/sign-in", "/api/connections/check", "/api/user-accounts/sync")}
    for method, path in sorted(routes - allowed) + [("POST", "/a-route-of-tomorrow")]:
        got = getattr(client, method.lower())(re.sub(r"{[^}]+}", "x", path), headers=page_of(""))
        assert got.status_code == 409 and "x-acl-person-changed" in got.headers, path


def test_every_page_of_the_app_marks_its_requests(hub, computer):
    from src.web import app as app_mod

    computer()
    sign_in(A)
    sign_in(B)
    for template in Path(app_mod._TEMPLATES_DIR).glob("*.html"):
        text = template.read_text("utf-8")
        if "<head>" in text and not template.name.startswith("_"):
            assert '{% include "_web_storage.html" %}' in text.partition("<script")[0], template.name
    head = app_mod.templates.env.get_template("_web_storage.html").render()
    assert "data-acl-page-person" in head and f'("{signed_in.tag()}")' in head


def test_the_page_says_what_happened_and_never_drops_typed_text(tmp_path):
    import shutil
    import subprocess

    from src.web import app as app_mod

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = app_mod.templates.env.get_template("_page_person.html").render(page_person=lambda: "folder-of-a")
    code = re.search(r"<script[^>]*>(.*)</script>", script, re.S).group(1)
    harness = tmp_path / "page.cjs"
    harness.write_text("""
const vm = require('vm'), assert = require('assert');
const page = (fields) => {
  const seen = { sent: [], asked: [], reloads: 0, answer: false };
  const w = { URL, Headers, Promise, Object, Array, location: { href: 'http://localhost/', origin: 'http://localhost',
      reload: () => { seen.reloads += 1; } }, document: { querySelectorAll: () => fields } };
  w.window = w;
  w.fetch = async (url, init) => { seen.sent.push([String(url), init]);
    return { status: seen.status || 200, headers: new Headers(seen.status === 409 ? { 'X-ACL-Person-Changed': '1' }
      : seen.status === 403 ? { 'X-ACL-Sign-In': seen.mark || '1' } : {}), json: async () => ({ status: seen.sync }) }; };
  w.aclConfirm = async (text, opts) => { seen.asked.push([opts.title, text, opts.okLabel]); return seen.answer; };
  const line = { textContent: '', kids: [], getClientRects: () => [1], querySelector: () => line.kids[0] || null,
    appendChild: (b) => line.kids.push(b) };
  seen.line = line; seen.opened = 0;
  w.NodeFilter = { SHOW_TEXT: 4 };
  w.setTimeout = setImmediate;
  w.aclConnections = { open: () => { seen.opened += 1; } };
  seen.bottom = [];
  w.document.body = { appendChild: (el) => seen.bottom.push(el) };
  w.document.createElement = () => ({ style: {}, on: {}, kids: [], addEventListener(e, f) { this.on[e] = f; },
    setAttribute() {}, appendChild(el) { this.kids.push(el); } });
  w.document.createTreeWalker = () => { let left = line.textContent ? 1 : 0;
    return { nextNode: () => (left-- > 0 ? { nodeValue: line.textContent, parentElement: line } : null) }; };
  vm.runInNewContext(CODE, w);
  return [w, seen];
};
const box = (value) => ({ type: 'text', value, defaultValue: '', getClientRects: () => [1] });
(async () => {
  let [w, seen] = page([box('typed')]);
  await w.fetch('/goals', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
  assert.deepStrictEqual({ ...seen.sent[0][1].headers }, { 'Content-Type': 'application/json', 'X-ACL-Person': 'folder-of-a' });
  await w.fetch('/goals', { method: 'delete', headers: new Headers({ Accept: 'x' }) });
  assert.strictEqual(seen.sent[1][1].headers.get('x-acl-person'), 'folder-of-a');
  await w.fetch('/goals');
  await w.fetch('https://elsewhere.test/x', { method: 'POST' });
  assert.strictEqual(seen.sent[2][1], undefined);
  assert.strictEqual(seen.sent[3][1].headers, undefined);
  seen.status = 409;
  await w.fetch('/goals', { method: 'POST' });
  await new Promise(setImmediate);
  assert.strictEqual(seen.reloads, 0);                       // not without an answer: something is typed here
  assert.strictEqual(seen.asked[0][0], 'Another person is signed in now');
  assert.match(seen.asked[0][1], /Your last change was not saved/);
  assert.match(seen.asked[0][1], /Copy anything you typed/);
  assert.match(seen.bottom[0].textContent, /not being saved/);
  await w.fetch('/goals', { method: 'POST' });               // the next refused autosave asks nothing
  w.aclPersonChanged(false);
  await new Promise(setImmediate);
  assert.deepStrictEqual([seen.asked.length, seen.bottom.length, seen.reloads], [1, 1, 0]);
  seen.bottom[0].kids[0].on.click();
  assert.strictEqual(seen.reloads, 1);
  [w, seen] = page([box('typed')]);
  seen.answer = true;
  w.aclPersonChanged(false);
  await new Promise(setImmediate);
  assert.deepStrictEqual([seen.reloads, seen.bottom.length], [1, 0]);
  [w, seen] = page([box('')]);
  w.aclPersonChanged(false);                                 // nothing typed and nothing refused: just the right page
  assert.deepStrictEqual([seen.reloads, seen.asked.length], [1, 0]);
  const pause = () => new Promise((r) => setTimeout(r, 50));
  [w, seen] = page([]);
  seen.status = 403;
  for (let i = 0; i < 2; i += 1) {                           // the way to sign in stands after the message, once
    await w.fetch('/account-links', { method: 'POST' });
    seen.line.textContent = 'Save failed: Sign in with Google to add accounts.';
    await pause();
  }
  assert.deepStrictEqual([seen.line.kids.length, seen.line.kids[0].textContent, seen.opened], [1, 'Sign in', 0]);
  seen.line.kids[0].on.click({ preventDefault() {}, stopPropagation() {} });
  assert.strictEqual(seen.opened, 1);
  [w, seen] = page([]);                                      // a control that shows no message: the dialog itself
  seen.status = 403;
  await w.fetch('/account-links', { method: 'POST' });
  await pause();
  assert.strictEqual(seen.opened, 1);
  [w, seen] = page([]);                                      // Google worked, the Hub did not: try again, no sign-in
  Object.assign(seen, { status: 403, mark: 'hub', sync: 'no_session' });
  await w.fetch('/account-links', { method: 'POST' });
  seen.line.textContent = 'Could not reach the ACL Hub. Try again.';
  await pause();
  const button = seen.line.kids[0];
  assert.deepStrictEqual([seen.line.kids.length, button.textContent, seen.opened], [1, 'Try again', 0]);
  const click = async () => { button.on.click({ preventDefault() {}, stopPropagation() {} }); await pause(); };
  await click();
  const [url, init] = seen.sent[seen.sent.length - 1];
  assert.deepStrictEqual([url, init.body, seen.reloads, button.disabled], ['/api/user-accounts/sync', '{"retry":true}', 0, false]);
  seen.sync = 'updated';
  await click();
  assert.strictEqual(seen.reloads, 1);
})().catch((e) => { console.error(e); process.exit(1); });
""".replace("CODE", json.dumps(code)), encoding="utf-8")
    done = subprocess.run([node, str(harness)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr


def test_a_job_can_be_stopped_only_by_the_person_who_started_it(hub, computer, monkeypatch):
    from src.web import app as app_mod, publish_jobs as jobs

    computer()
    hub.give(A, "Alpha 1")
    sign_in(A)
    for name in ("_jobs", "_job_people"):
        monkeypatch.setattr(jobs, name, {})
    monkeypatch.setattr(jobs, "use_rpa_publish", lambda: True)
    job, client = jobs.create_job("Alpha 1", "PE", [], dry_run=True), Client(app_mod.app)
    sign_in(B)
    for action in ("cancel", "close-profile"):
        got = client.post(f"/publish-jobs/{job}/{action}", headers=page_of(signed_in.tag()))
        assert (got.status_code, got.json()) == (404, {"error": "Job not found"})
    assert not jobs._jobs[job]["cancel_requested"]
    sign_in(A)
    assert client.post(f"/publish-jobs/{job}/cancel", headers=page_of(signed_in.tag())).status_code == 200


def test_a_job_started_signed_out_is_not_the_next_persons(hub, computer, monkeypatch):
    from src.web import publish_jobs as jobs

    computer()
    sign_in(A)
    ua._forget_key(blocked=True)
    for name in ("_jobs", "_job_people"):
        monkeypatch.setattr(jobs, name, {})
    monkeypatch.setattr(jobs, "use_rpa_publish", lambda: True)
    job = jobs.create_job("Alpha 1", "PE", [], dry_run=True)
    assert jobs.is_mine(job)
    sign_in(B)
    assert not jobs.is_mine(job)


@pytest.mark.parametrize("error", [PermissionError("busy"), token_vault.VaultError("busy")])
def test_a_file_that_cannot_be_read_for_a_moment_signs_nobody_out(hub, computer, monkeypatch, error):
    computer()
    hub.give(A, "Alpha 1")
    sign_in(A)
    real = token_vault.read_secret_text
    signed_in._seen = ()

    def busy(_path):
        raise error

    monkeypatch.setattr(token_vault, "read_secret_text", busy)
    assert set(shown()) == {"Alpha 1"} and signed_in.signed_in() == A and not ua.load_key()
    monkeypatch.setattr(token_vault, "read_secret_text", real)
    Path(paths.get_google_oauth_token_path()).unlink()
    assert signed_in.signed_in() == ""                     # a file that is gone is a sign-out


def test_the_change_brings_the_persons_work_with_their_accounts(hub, computer, monkeypatch):
    from src.analysis_agent.rules.store import RulesStore
    from src.web import builder_hidden, draft_status, goals, limited_qa, publish_history

    folder = computer()
    monkeypatch.setenv("MY_CM_NAME", "Manager B")
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS)
    hub.give(A, "Taken 2")
    with signed_in.settings_folder():
        for n, name in enumerate(("Free 1", "Taken 2")):
            assert draft_status.save(paths.get_draft_status_path(), name, {"state": "ready"}) is None
            publish_history._written.discard(f"job-{n}")
            publish_history.record_job({"job_id": f"job-{n}", "account_label": name, "status": "done"})
            builder_hidden.hide("", "Peru", [name])
        for who in ("Manager A", "Manager B"):
            goals.save(who, [{"country": "Peru", "ftd": 7}])
            RulesStore().create_from_preset("stop_loss_new_tests", who)
        (folder / limited_qa._HISTORY_NAME).write_text(json.dumps({"version": 1, "requests": [
            {"request_id": f"00000000-0000-4000-8000-00000000000{n}", "facebook_account": name, "status": "succeeded"}
            for n, name in enumerate(("Free 1", "Taken 2"))]}), "utf-8")
    ua.sync()
    assert list(json.loads(Path(paths.get_draft_status_path()).read_text("utf-8"))) == ["Free 1"]
    assert [r["account_label"] for r in publish_history.recent()] == ["Free 1"]
    assert [r["facebook_account"] for r in limited_qa.list_requests()] == ["Free 1"]
    assert builder_hidden.load("") == {builder_hidden.key("Peru", "Free 1")}
    assert goals.known_managers() == ["Manager B"] and goals.for_cm("Manager B")[0]["ftd"] == 7
    assert [r["owner_cm"] for r in RulesStore().list_rules()] == ["Manager B"]


def test_a_landing_check_and_the_rules_stay_with_the_person_they_started_for(hub, computer, monkeypatch):
    from src.analysis_agent.rules.engine import RulesEngine
    from src.analysis_agent.rules.store import RulesStore
    from src.web import app as app_mod

    computer()
    sign_in(A)
    seen, go, calls = [], threading.Event(), []
    monkeypatch.setattr(app_mod, "_lqa_landing_on", lambda: True)
    monkeypatch.setattr(app_mod._landing_check, "ready", lambda _r: True)
    monkeypatch.setattr(app_mod._landing_check, "due", lambda *_a, **_k: True)
    monkeypatch.setattr(app_mod, "_lqa_landing_run", lambda *_a: (go.wait(10), seen.append(signed_in.current())))
    engine = RulesEngine(RulesStore(), None)
    monkeypatch.setattr(engine, "run_job", lambda job: (go.wait(10), calls.append((job["trigger"], signed_in.current()))))
    assert app_mod._lqa_landing_start({"request_id": "rid-3603", "result_urls": ["https://x.example"], "target_domain": "x"})
    future = app_mod._lqa_landing_inflight["rid-3603"]
    engine.enqueue("workbook")
    sign_in(B)
    assert engine.enqueue("workbook")                      # B's own evaluation is another one
    go.set()
    future.result(10)
    assert engine.wait_idle(10)
    engine.stop()
    assert seen == [A] and calls == [("workbook", A), ("workbook", B)]


# -- second review: the order of sign-ins does not matter -------------------------------------

def work_of(folder, names, manager):
    """Drafts, statuses, history and goals of the version before, in the settings folder."""
    from src.web import builder_drafts, draft_status, goals, publish_history

    with signed_in.settings_folder():
        builder_drafts.save("keep", 1, {"v": 4, "forms": {f"pe|{n}": {"campaigns": [{"id": f"c-{n}"}]} for n in names}}, None)
        for n in names:
            assert draft_status.save(paths.get_draft_status_path(), n, {"state": "ready"}) is None
            publish_history._written.discard(f"job-{n}")
            publish_history.record_job({"job_id": f"job-{n}", "account_label": n, "status": "done"})
        goals.save(manager, [{"country": "Peru", "ftd": 7}])


def seen_by(hub, email):
    """Everything this person has: the Hub list, the list on the screen and their work."""
    from src.web import builder_drafts, publish_history

    sign_in(email)
    ua.sync()
    rows = {n: {f: v for f, v in r.items() if v} for n, r in shown().items()}
    statuses = Path(paths.get_draft_status_path())
    forms = ((builder_drafts.load().get("keep") or {}).get("data") or {}).get("forms") or {}
    mine = set(rows)
    return {"hub": {n: {f: hub.rows[email][n][f] for f in FIELDS} for n in hub.names(email)}, "rows": rows, "countries": countries(),
            "forms": sorted(f for f in forms if f.rpartition("|")[2] in mine),
            "statuses": sorted(set(json.loads(statuses.read_text("utf-8")) if statuses.is_file() else {}) & mine),
            "history": sorted({r["account_label"] for r in publish_history.recent()} & mine)}


WHO_FIRST = [(A, B, C), (A, C, B), (B, A, C), (B, C, A), (C, A, B), (C, B, A)]


@pytest.mark.parametrize("failing", ["", "offline", "add"])
@pytest.mark.parametrize("before", ["signed_in", "signed_out"])
def test_every_order_of_sign_ins_gives_everybody_the_same(hub, computer, monkeypatch, before, failing):
    """The folder holds the list of A, B worked with it, C is new on this computer."""
    monkeypatch.setenv("MY_CM_NAME", "Same Manager")
    known = [*ROWS, {**FULL, "account_name": "Of A 4", "profile_id": "p-4"}, {**FULL, "account_name": "Of C 5", "profile_id": "p-5"}]
    real_add, results = ua.add_to_hub, []
    for i, order in enumerate(WHO_FIRST):
        folder = computer(f"order-{i}")
        hub.rows.clear(), hub.links.clear(), hub.hidden.clear()
        older_computer(folder, synced_by=A, key_of=B, rows=known, links=[*LINKS, ("Of A 4", "Peru")])
        work_of(folder, [r["account_name"] for r in known], "Same Manager")
        hub.give(B, "Mine 3")                              # the reported case: a Hub row without its connection
        hub.give(B, "Taken 2")
        hub.give(A, "Of A 4", profile_id="p-4")
        hub.give(C, "Of C 5")
        if before == "signed_out":
            signed_out_before_the_update(folder)
        for email in order:
            if failing == "offline":
                hub.down = True
            if failing == "add":
                monkeypatch.setattr(ua, "add_to_hub", lambda *_a, **_k: {"status": "offline", "email": "x", "error": "x"})
            ua._forget_key(blocked=True)
            grant(email)
            ua.sync()
            hub.down = False
            monkeypatch.setattr(ua, "add_to_hub", real_add)
            sign_in(email)
        results.append({e: seen_by(hub, e) for e in (A, B, C)})
    for order, got in zip(WHO_FIRST, results):
        assert got == results[0], order
    a, b, c = (results[0][e] for e in (A, B, C))
    free = ["Free 1"] if before == "signed_in" else []     # nobody was signed in: a free account is nobody's
    assert sorted(b["hub"]) == sorted(b["rows"]) == [*free, "Mine 3", "Taken 2"] and list(a["hub"]) == ["Of A 4"] == list(a["rows"])
    assert b["hub"]["Mine 3"]["profile_id"] == "p-3" and b["rows"]["Mine 3"]["tracking_link"] == "https://t.example/3"
    assert b["forms"] == sorted(f"pe|{n}" for n in b["rows"])
    assert b["statuses"] == b["history"] == sorted(b["rows"])
    assert ("Mine 3", "Chile") in b["countries"] and a["forms"] == ["pe|Of A 4"] and a["rows"]["Of A 4"]["proxy_pass"] == "secret"
    if before == "signed_in":                              # C has never worked here: only what the Hub says
        assert c["hub"]["Of C 5"]["profile_id"] == "" and c["forms"] == []
    else:
        assert c["hub"]["Of C 5"]["profile_id"] == "p-5" and c["forms"] == ["pe|Of C 5"]


@pytest.mark.parametrize("before", ["signed_in_offline", "signed_out"])
def test_48_accounts_are_filled_when_the_owner_of_the_folder_signs_in_first(hub, computer, before):
    folder = computer()
    rows = [{**FULL, "account_name": f"Acc {i}", "profile_id": f"p-{i}", "ad_account_id": f"act_{1000 + i}"} for i in range(48)]
    older_computer(folder, synced_by=A, key_of=B, rows=rows)
    for i in range(48):
        hub.give(B, f"Acc {i}")
    if before == "signed_out":
        signed_out_before_the_update(folder)
    else:
        hub.down = True
        ua.sync()
        hub.down = False
    sign_in(A)
    assert hub.names(A) == [] and shown() == {}
    sign_in(B)
    assert all(hub.rows[B][f"Acc {i}"]["profile_id"] == f"p-{i}" for i in range(48))
    assert len(shown()) == 48 and all(r["proxy_pass"] == "secret" for r in shown().values())


def app_post(path, body=None):
    from src.web import app as app_mod

    return Client(app_mod.app).post(path, json=body or {}, headers=page_of(signed_in.tag()))


def notes():
    return app_post("/api/user-assign/local-hub-notes").json()["notes"]


def offer():
    return app_post("/api/user-assign/local-hub-notes").json().get("offer")


def add_offered(names, action="add"):
    return app_post("/api/user-assign/local-offered", {"action": action, "accounts": names}).json()


def unknown_person_worked_here(folder, rows=ROWS, links=LINKS):
    older_computer(folder, synced_by=A, key_of=B, rows=rows, links=links)
    signed_out_before_the_update(folder)


def test_free_accounts_of_a_signed_out_computer_are_listed_and_not_assigned(hub, computer):
    folder = computer()
    unknown_person_worked_here(folder)
    hub.give(A, "Taken 2")
    sign_in(A)
    assert hub.names(A) == ["Taken 2"] and set(shown()) == {"Taken 2"}
    line = {"text": "On this computer but not in your list in the Hub: Free 1, Mine 3. If they are yours, add them.",
            "accounts": ["Free 1", "Mine 3"]}
    assert offer() == line and notes() == []
    sign_in(B)                                             # Taken 2 is known to be somebody's
    assert hub.names(B) == [] and offer() == line
    ua.sync()
    assert offer() == line                                 # stays until the person answers
    kept = json.loads((folder / account_move.LEFT_FILE).read_text("utf-8"))["entries"]
    assert [e["row"]["proxy_host"] for e in kept if e["row"]["account_name"] == "Free 1"] == ["proxy.local"]


# -- a computer nobody was ever signed in on, and the accounts a person adds from the line ----------

def never_signed_in(folder, rows=ROWS, links=LINKS):
    write_map(folder / "ad_account_map.csv", rows)
    (folder / "account_links.csv").write_text(
        "account_name,kind,value\n" + "".join(f"{n},country,{v}\n" for n, v in links), "utf-8")


@pytest.mark.parametrize("queue", [False, True])
@pytest.mark.parametrize("names_in_hub", [False, True])
def test_the_first_person_on_a_never_signed_in_computer_gets_its_accounts(hub, computer, names_in_hub, queue):
    folder = computer()
    never_signed_in(folder)
    if queue:                                              # the older version queued what was added before a sign-in
        (folder / "hub_pending_adds.json").write_text(json.dumps(
            {"by_email": {"": [{"account_name": "Free 1", "profile_id": "p-1"}]}, "attention": {}}), "utf-8")
    if names_in_hub:
        hub.give(A, "Mine 3")
        hub.give(A, "Only in the Hub")
    sign_in(A)
    assert set(hub.names(A)) == {"Free 1", "Taken 2", "Mine 3", *(["Only in the Hub"] if names_in_hub else [])}
    for row in ROWS:
        got = hub.rows[A][row["account_name"]]
        assert {f: got[f] for f in FIELDS if got[f]} == {f: row[f] for f in FIELDS if row.get(f)}
    assert shown()["Free 1"]["proxy_pass"] == "secret" and ("Free 1", "Peru") in countries()
    new = "2 accounts from this computer to your list in the hub: Free 1, Taken 2" if names_in_hub \
        else "3 accounts from this computer to your list in the hub: Free 1, Taken 2, Mine 3"
    assert notes() == [f"ACL saved {new}. Remove any that are not yours."] and offer() is None
    ua.sync()
    assert notes() == [] and offer() is None
    sign_in(B)
    assert hub.names(B) == [] and shown() == {} and offer() is None


@pytest.mark.parametrize("trace", ["blocked", "email in the queue", "answers", "empty queue", "people", "settings", "list",
                                   "signed out", "google of somebody"])
def test_any_trace_of_an_earlier_person_assigns_nothing(hub, computer, trace):
    folder = computer()
    never_signed_in(folder)
    token = Path(paths.get_google_oauth_token_path())
    write = {"blocked": ("user_session.json", {"blocked": True}),
             "email in the queue": ("hub_pending_adds.json", {"by_email": {C: [{"account_name": "Other"}]}}),
             "answers": ("hub_pending_adds.json", {"by_email": {}, "attention": {C: [{"account_name": "Other"}]}}),
             "empty queue": ("hub_pending_adds.json", {"by_email": {}, "attention": {}}),
             "settings": ("settings_sync.json", {}), "list": ("server_accounts.json", {"names": [], "etag": "x"}),
             "signed out": (token.with_name(token.stem + "_signed_out.flag").name, {}),
             "google of somebody": (token.name, {"refresh_token": "grant-for-nobody-knows-whom"})}
    if trace == "people":
        (folder / "people" / "0123").mkdir(parents=True)
    else:
        (folder / write[trace][0]).write_text(json.dumps(write[trace][1]), "utf-8")
    sign_in(A)
    assert hub.names(A) == [] and shown() == {} and offer()["accounts"] == ["Free 1", "Taken 2", "Mine 3"]


def test_the_google_account_used_here_before_the_hub_is_the_same_person(hub, computer):
    from src.analysis_agent import connection_settings as cs

    for first, saved in ((A, ["Free 1", "Mine 3", "Taken 2"]), (B, [])):
        folder = computer(f"one-{first}")
        hub.rows.clear()
        never_signed_in(folder)
        grant(A)
        cs.remember_account_email(A)
        sign_in(first)
        assert hub.names(first) == saved
        sign_in(A)
        assert hub.names(A) == ["Free 1", "Mine 3", "Taken 2"]


@pytest.mark.parametrize("person", [A, B])
def test_the_button_saves_the_listed_accounts_with_everything_the_computer_knew(hub, computer, monkeypatch, person):
    monkeypatch.setenv("MY_CM_NAME", "M")
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS, links=LINKS)
    work_of(folder, [r["account_name"] for r in ROWS], "M")
    signed_out_before_the_update(folder)
    sign_in(person)
    listed = offer()["accounts"]
    assert listed == ["Free 1", "Taken 2", "Mine 3"] and hub.names(person) == []
    got = add_offered(["Free 1", "Mine 3", "Never listed"])
    assert got["ok"] and got["added"] == ["Free 1", "Mine 3"] and got["offer"]["accounts"] == ["Taken 2"]
    assert got["message"] == "Added 2 accounts to your list."
    assert hub.names(person) == ["Free 1", "Mine 3"] and not re.search("proxy|secret|t[.]example/", json.dumps(hub.calls))
    source = next(r for r in ROWS if r["account_name"] == "Free 1")
    assert {f: hub.rows[person]["Free 1"][f] for f in FIELDS if source.get(f)} == {f: source[f] for f in FIELDS if source.get(f)}
    seen = seen_by(hub, person)
    assert seen["rows"]["Free 1"].items() >= source.items() and ("Free 1", "Peru") in seen["countries"]
    assert seen["forms"] == ["pe|Free 1", "pe|Mine 3"] and seen["statuses"] == seen["history"] == ["Free 1", "Mine 3"]


def test_an_account_taken_between_the_line_and_the_press_is_named_and_skipped(hub, computer):
    unknown_person_worked_here(computer())
    sign_in(A)
    listed = offer()["accounts"]
    hub.give(C, "Taken 2")
    got = add_offered(listed)
    assert got["added"] == ["Free 1", "Mine 3"] and got["taken"] == [{"account_name": "Taken 2", "by_name": "Someone Else"}]
    assert got["message"] == "Added 2 accounts to your list. Not added: Taken 2 is already at Someone Else."
    assert set(shown()) == {"Free 1", "Mine 3"} and offer() is None and hub.names(C) == ["Taken 2"]


def test_a_double_press_adds_once(hub, computer):
    unknown_person_worked_here(computer())
    sign_in(A)
    listed, answers = offer()["accounts"], []
    threads = [threading.Thread(target=lambda: answers.append(add_offered(listed))) for _ in range(2)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sorted(len(x["added"]) for x in answers) == [0, 3] and all(x["ok"] for x in answers)
    assert len(hub.sent("/v1/my-accounts/add")) == 1
    with open(paths.get_ad_account_map_path(), encoding="utf-8-sig", newline="") as f:
        assert sorted(r["account_name"] for r in csv.DictReader(f)) == ["Free 1", "Mine 3", "Taken 2"]


def test_the_line_stays_when_the_hub_does_not_answer_and_goes_when_dismissed(hub, computer):
    unknown_person_worked_here(computer())
    sign_in(A)
    listed = offer()["accounts"]
    hub.down = True
    got = add_offered(listed)
    assert not got["ok"] and got["error"] == "Could not reach the ACL Hub. Try again." and shown() == {}
    hub.down = False
    assert offer()["accounts"] == listed
    assert add_offered(listed, "dismiss")["ok"] and offer() is None
    assert add_offered(listed)["added"] == [] and hub.names(A) == []
    sign_in(B)                                             # an answer of one person is not the answer of another
    assert offer()["accounts"] == listed


def test_a_listed_account_the_hub_gives_later_is_completed_from_the_computer(hub, computer):
    unknown_person_worked_here(computer())
    sign_in(A)
    hub.give(A, "Free 1")                                  # an admin, or the person by name
    ua.sync()
    assert hub.rows[A]["Free 1"]["profile_id"] == "p-1" and shown()["Free 1"]["proxy_pass"] == "secret"
    assert offer()["accounts"] == ["Taken 2", "Mine 3"]


@pytest.fixture
def google(monkeypatch):
    """The real sign-in of the Connections dialog; only the browser is replaced."""
    from src.analysis_agent import connection_settings as cs
    from src.web import app as app_mod, my_buyers

    who = {"email": A}
    monkeypatch.setattr(cs, "sign_in", lambda: grant(who["email"]) or {"updated": 0})
    monkeypatch.setattr(cs, "_fetch_email", lambda access: access.removeprefix("access-for-"))
    monkeypatch.setattr(cs, "check_all", lambda: [])
    monkeypatch.setattr(app_mod, "_after_connections_change", lambda: None)
    monkeypatch.setattr(my_buyers, "_transport", lambda: ua._urllib_http)
    return who


NO_HUB = "Could not reach the ACL Hub. Try again."


@pytest.mark.parametrize("again", ["try again", "sign in again"])
@pytest.mark.parametrize("failure", ["no answer", "refused"])
def test_the_hub_that_fails_at_the_first_sign_in_is_named_and_nothing_is_lost(hub, computer, google, monkeypatch, failure, again):
    folder = computer()
    never_signed_in(folder)
    can_sign_in(folder)
    assert app_post("/account-map-patch", BODY).json()["error"] == "Sign in with Google to add accounts."
    if failure == "no answer":
        hub.down = True
    else:
        monkeypatch.setattr(ua, "_urllib_http", lambda *_a: (403, {}, {"error": "no"}))
    got = app_post("/api/connections/sign-in")
    assert got.status_code == 400 and got.json()["error"] == NO_HUB
    refused = app_post("/account-map-patch", BODY)
    assert refused.status_code == 403 and refused.json()["error"] == NO_HUB and refused.headers["x-acl-sign-in"] == "hub"
    assert app_post("/api/user-accounts/sync", {"retry": True}).json()["status"] == "no_session"
    assert signed_in.signed_in() == ""
    hub.down = False
    monkeypatch.setattr(ua, "_urllib_http", hub)
    if again == "try again":
        assert app_post("/api/user-accounts/sync", {"retry": True}).json()["status"] == "updated"
    else:
        assert app_post("/api/connections/sign-in").json()["ok"]
    assert hub.names(A) == ["Free 1", "Mine 3", "Taken 2"] and shown()["Free 1"]["proxy_pass"] == "secret"


def test_the_accounts_of_a_first_person_the_hub_did_not_answer_do_not_go_to_the_next(hub, computer, google):
    folder = computer()
    never_signed_in(folder)
    hub.down = True
    app_post("/api/connections/sign-in")
    hub.down, google["email"] = False, B
    app_post("/api/connections/sign-in")
    assert signed_in.signed_in() == B and hub.names(B) == []
    google["email"] = A
    app_post("/api/connections/sign-in")
    assert hub.names(A) == ["Free 1", "Mine 3", "Taken 2"] and shown()["Free 1"]["proxy_pass"] == "secret"


# -- a country the person removed on another computer --------------------------------

def moved_to_peru(hub, email):
    """On another computer the person moved Mine 3 from Chile to Peru."""
    hub.give(email, "Mine 3", profile_id="p-3", country="Peru")
    hub.links[email] = {("Mine 3", "country", "Peru"): None, ("Mine 3", "country", "Chile"): "2026-05-05"}


@pytest.mark.parametrize("case", ["folder of A", "A first", "own folder", "first ever", "unknown person", "given later", "button"])
def test_a_country_removed_on_another_computer_does_not_come_back(hub, computer, case):
    folder = computer()
    if case == "first ever":
        never_signed_in(folder)
    else:
        older_computer(folder, synced_by=A, key_of=B, rows=ROWS, links=LINKS)
    if case == "own folder":                               # its list came from the Hub, the settings never did
        (folder / "settings_sync.json").unlink()
        (folder / "server_accounts.json").write_text(json.dumps({"names": ["Mine 3"], "seeded_for": [B]}), "utf-8")
    if case in ("unknown person", "given later", "button"):
        signed_out_before_the_update(folder)
    if case == "A first":
        sign_in(A)
    if case in ("given later", "button"):
        sign_in(B)
        assert "Mine 3" in offer()["accounts"]
    if case == "button":
        hub.links[B] = {("Mine 3", "country", "Chile"): "2026-05-05"}
        assert add_offered(["Mine 3"])["added"] == ["Mine 3"]
    else:
        moved_to_peru(hub, B)
    ua.sync() if case == "folder of A" else sign_in(B)
    ua.sync()
    mine = [c for c in countries() if c[0] == "Mine 3"]
    assert mine == ([] if case == "button" else [("Mine 3", "Peru")])
    assert hub.links[B][("Mine 3", "country", "Chile")] == "2026-05-05" and shown()["Mine 3"]["tracking_link"]


def test_the_change_waits_until_the_hub_says_which_countries_were_removed(hub, computer, monkeypatch):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS, links=LINKS)
    moved_to_peru(hub, B)
    monkeypatch.setattr(ua, "_urllib_http", lambda m, u, h, b: (503, {}, None) if u.endswith("/v1/my-settings") else hub(m, u, h, b))
    ua.sync()
    assert hub.names(B) == ["Mine 3"] and countries() == [("Mine 3", "Peru")]      # only what the Hub gave
    monkeypatch.setattr(ua, "_urllib_http", hub)
    ua.sync()
    assert hub.names(B) == ["Free 1", "Mine 3", "Taken 2"] and ("Mine 3", "Peru") in countries()
    assert ("Mine 3", "Chile") not in countries() and ("Free 1", "Peru") in countries()


WAITS = ("Some accounts of this computer are still waiting: the ACL Hub did not answer. "
         "ACL tries again when you come back to this page.")


def settings_lost(monkeypatch, hub, error, questions=99):
    """The first `questions` readings of the settings do not reach the Hub; everything else does."""
    left = [questions]

    def http(method, url, headers, raw):
        if url.endswith("/v1/my-settings") and method == "GET" and left[0] > 0:
            left[0] -= 1
            raise error
        return hub(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", http)


@pytest.mark.parametrize("questions", [99, 1])                # 1: the same sync reaches the Hub a moment later
@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("error", [TimeoutError("timed out"), ConnectionResetError("connection lost")])
def test_a_lost_answer_about_removed_countries_leaves_the_list_and_says_so(hub, computer, monkeypatch, error, own, questions):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS, links=LINKS)
    if own:
        (folder / "settings_sync.json").unlink()
        (folder / "server_accounts.json").write_text(json.dumps({"names": ["Mine 3"], "seeded_for": [B]}), "utf-8")
    moved_to_peru(hub, B)
    hub.rows[B]["Mine 3"]["country"] = "Chile"                # the assignment still has the old country
    settings_lost(monkeypatch, hub, error, questions)
    for status in ("updated", "not_modified") if questions == 99 else ("updated",):
        got = app_post("/api/user-accounts/sync").json()
        assert got["status"] == status and got["message"] == WAITS
        assert "Mine 3" in shown() and hub.names(B) == ["Mine 3"]
    monkeypatch.setattr(ua, "_urllib_http", hub)
    for _ in range(2):
        assert "message" not in app_post("/api/user-accounts/sync").json()
    assert set(shown()) == set(hub.names(B)) == {"Free 1", "Mine 3", "Taken 2"}
    assert [c for c in countries() if c[0] == "Mine 3"] == [("Mine 3", "Peru")]
    assert hub.links[B][("Mine 3", "country", "Chile")] == "2026-05-05"


def test_a_given_account_waits_for_the_lost_answer_too(hub, computer, monkeypatch):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS, links=LINKS)
    signed_out_before_the_update(folder)
    sign_in(B)
    moved_to_peru(hub, B)
    settings_lost(monkeypatch, hub, TimeoutError("timed out"))
    for _ in range(2):
        assert ua.sync()["message"] == WAITS and "Mine 3" in shown()
    monkeypatch.setattr(ua, "_urllib_http", hub)
    assert "message" not in ua.sync()
    assert shown()["Mine 3"]["tracking_link"] and ("Mine 3", "Chile") not in countries()


@pytest.mark.parametrize("before", ["signed_in", "signed_out"])
def test_dismiss_holds_for_the_person_who_dismissed(hub, computer, before):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS)
    if before == "signed_out":
        signed_out_before_the_update(folder)
    (folder / "hub_pending_adds.json").write_text(json.dumps(
        {"by_email": {"": [{"account_name": "Free 1", "profile_id": "p-1"}]}, "attention": {}}), "utf-8")
    sign_in(C)
    listed = offer()["accounts"]
    assert "Free 1" in listed and add_offered(listed, "dismiss")["ok"]
    ua.sync()
    assert offer() is None
    sign_in(B)                                             # somebody else has not answered
    assert "Free 1" in offer()["accounts"]
    sign_in(C)
    ua.sync()
    assert offer() is None


@pytest.mark.parametrize("error, says", [
    (PermissionError(13, "Permission denied"), "account_links.csv is open in another program or locked. Close that program."),
    (OSError(28, "No space left on device"), "the disk of this computer is full. Free some space."),
    (OSError(5, "Input/output error"), "account_links.csv could not be copied (Input/output error). Restart the computer.")])
def test_a_copy_that_keeps_failing_is_named_and_repeated(hub, computer, monkeypatch, error, says):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS, links=LINKS)
    real = paths._atomic_copy

    def locked(source, target):
        if Path(source).name == "account_links.csv":
            raise error
        real(source, target)

    monkeypatch.setattr(paths, "_atomic_copy", locked)
    before = (folder / "ad_account_map.csv").read_bytes()
    for _ in range(2):
        got = app_post("/api/user-accounts/sync").json()
        assert got["status"] == "not_kept" and got["message"] == (
            f"Your accounts were not updated: {says} ACL tries again when you come back to this page.")
        assert (folder / "ad_account_map.csv").read_bytes() == before and hub.names(B) == []
    monkeypatch.setattr(paths, "_atomic_copy", real)
    assert "message" not in app_post("/api/user-accounts/sync").json()
    assert hub.names(B) == ["Free 1", "Mine 3", "Taken 2"]


@pytest.mark.parametrize("cached, saved", [(C, []), (A, [])])
def test_an_email_left_without_its_google_grant_is_a_trace(hub, computer, cached, saved):
    from src.analysis_agent import connection_settings as cs

    never_signed_in(computer())
    cs.remember_account_email(cached)
    sign_in(A)
    assert hub.names(A) == saved and offer()["accounts"] == ["Free 1", "Taken 2", "Mine 3"]


def test_the_page_shows_one_line_while_the_copy_fails(tmp_path):
    import shutil
    import subprocess

    from src.web import app as app_mod

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    person = app_mod.templates.env.get_template("_page_person.html").render(page_person=lambda: "")
    code = re.search(r"<script[^>]*>(.*)</script>", person, re.S).group(1)
    sync = (Path(app_mod.__file__).parent / "static" / "user_accounts_sync.js").read_text("utf-8")
    harness = tmp_path / "line.cjs"
    harness.write_text("""
const vm = require('vm'), assert = require('assert');
const shown = [], on = {};
let answer = { status: 'not_kept', message: 'Why <b>.' };
const w = { URL, URLSearchParams, Headers, Promise, Object, Array, setTimeout, CustomEvent: class {}, location: { href: 'http://localhost/', origin: 'http://localhost', search: '', hash: '' } };
w.window = w;
w.document = { readyState: 'complete', visibilityState: 'visible', addEventListener: (n, f) => { on[n] = f; }, querySelectorAll: () => [],
  getElementById: (id) => shown.find((x) => x.id === id) || null,
  createElement: () => ({ style: {}, setAttribute() {}, remove() { shown.splice(shown.indexOf(this), 1); }, appendChild() {} }),
  body: { appendChild: (el) => shown.push(el) } };
w.fetch = async () => ({ headers: new Headers(), json: async () => answer });
const pause = () => new Promise((r) => setTimeout(r, 20));
(async () => {
  vm.createContext(w); vm.runInContext(CODE, w); vm.runInContext(SYNC, w);
  await pause();
  assert.deepStrictEqual(shown.map((x) => x.textContent), ['Why <b>.']);
  on.visibilitychange(); await pause();
  assert.strictEqual(shown.length, 1);
  answer = { status: 'not_modified', message: 'Still waiting.' };
  on.visibilitychange(); await pause();
  assert.deepStrictEqual(shown.map((x) => x.textContent), ['Still waiting.']);
  answer = { status: 'signin_required', message: 'Sign in again.' };
  on.visibilitychange(); await pause();
  assert.strictEqual(shown.length, 0);
  answer = { status: 'not_kept', message: 'Why.' };
  on.visibilitychange(); await pause();
  assert.strictEqual(shown.length, 1);
  answer = { status: 'updated' };
  on.visibilitychange(); await pause();
  assert.strictEqual(shown.length, 0);
})().catch((e) => { console.error(e); process.exit(1); });
""".replace("CODE", json.dumps(code)).replace("SYNC", json.dumps(sync)), encoding="utf-8")
    done = subprocess.run([node, str(harness)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr


# -- the support bundle ---------------------------------------------------------------

def support_bundle(folder):
    import importlib.util
    import zipfile

    source = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "diagnostics.py"
    spec = importlib.util.spec_from_file_location("diagnostics_3603", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with zipfile.ZipFile(module.export_diagnostics(folder, folder / "manifest.json")) as z:
        return {n: z.read(n).decode("utf-8") for n in z.namelist()}


def logs_with(folder, *values):
    (folder / "logs").mkdir(exist_ok=True)
    (folder / "logs" / "x.log").write_text("proxy " + " / ".join(values) + " end\n", "utf-8")


def test_the_support_bundle_masks_the_accounts_of_everybody_on_the_computer(hub, computer):
    folder = computer()
    rows = [{**r, "proxy_pass": f"PrxPass{i}xyz"} for i, r in enumerate(ROWS)]
    older_computer(folder, synced_by=A, key_of=B, rows=rows)
    hub.give(C, "Third Person 7", profile_id="profile-of-c")
    sign_in(A)
    sign_in(C)
    sign_in(B)
    secret = ["PrxPass0xyz", "PrxPass1xyz", "PrxPass2xyz", "Free 1", "Taken 2", "Mine 3", "Third Person 7", "profile-of-c"]
    logs_with(folder, *secret)
    for only in ("everything", "people/before", account_move.LEFT_FILE):
        if only != "everything":                           # each source counts on its own
            for path in [folder / "ad_account_map.csv", *(folder / "people").glob("*/ad_account_map.csv")]:
                if only != "people/before" or path.parent.name != "before":
                    path.unlink(missing_ok=True)
            secret = secret[:6]
        text = support_bundle(folder)
        assert not [v for v in secret if any(v in t for t in text.values())], only
        assert " end" in text["logs/01.txt"]


@pytest.mark.parametrize("broken", ["ad_account_map.csv", "people/before/ad_account_map.csv", "people/0123456789abcdef/ad_account_map.csv",
                                    account_move.LEFT_FILE])
def test_an_unreadable_account_file_leaves_the_logs_out_and_says_so(hub, computer, broken):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS)
    ua.sync()
    (folder / "updates").mkdir()
    (folder / "updates" / "last_update.json").write_text('{"x": "Hidden Name 9"}', "utf-8")
    logs_with(folder, "Hidden Name 9")
    assert "logs/01.txt" in support_bundle(folder)
    (folder / broken).parent.mkdir(parents=True, exist_ok=True)
    (folder / broken).write_bytes(b"\xff\xfe\x00broken")
    text = support_bundle(folder)
    assert sorted(text) == ["README.txt", "source_vs_account.json", "summary.json"]
    assert not any("Hidden Name 9" in t for t in text.values())
    assert "Logs were left out" in text["README.txt"] and json.loads(text["summary.json"])["logs_left_out"]


def test_the_copy_of_the_old_files_has_no_credentials(hub, computer):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS, links=LINKS)
    work_of(folder, ["Free 1"], "M")
    can_sign_in(folder)
    ua.sync()
    copy = folder / "people" / "before"
    assert {p.name for p in copy.iterdir()} <= {"ad_account_map.csv", "account_links.csv", "draft_status.json", "goals.json",
                                               "publish_history.jsonl", *(p.name for p in copy.glob("builder_drafts*.json"))}
    assert (copy / "ad_account_map.csv").is_file()


def test_a_copy_that_fails_does_not_stop_the_sign_in_and_loses_nothing(hub, computer, monkeypatch):
    folder = computer()
    older_computer(folder, synced_by=A, key_of=B, rows=ROWS)
    real = signed_in._keep_copy

    def full(_base):
        raise OSError("disk full")

    before = (folder / "ad_account_map.csv").read_bytes()
    monkeypatch.setattr(signed_in, "_keep_copy", full)
    sign_out()
    sign_in(A)
    assert signed_in.signed_in() == A and (folder / "ad_account_map.csv").read_bytes() == before     # nothing changed yet
    monkeypatch.setattr(signed_in, "_keep_copy", real)
    sign_in(A)
    assert hub.names(A) == [] and shown() == {}
    sign_in(B)                                             # who worked here was not lost
    assert hub.names(B) == ["Free 1", "Mine 3", "Taken 2"] and shown()["Free 1"]["proxy_pass"] == "secret"


@pytest.mark.parametrize("error", [PermissionError("busy"), token_vault.VaultError("busy")])
@pytest.mark.parametrize("then", ["signed out", "another person", "token gone", "blocked"])
def test_the_last_known_person_never_outlives_the_session(hub, computer, monkeypatch, then, error):
    folder = computer()
    hub.give(A, "Alpha 1")
    sign_in(A)
    assert signed_in.signed_in() == A
    session = folder / "user_session.json"
    if then == "signed out":
        sign_out()
    elif then == "another person":
        ua._forget_key(blocked=True)
        grant(B)
        assert ua.open_session(ua._urllib_http, ua._google_access_token, expected_email=B)
    elif then == "token gone":
        Path(paths.get_google_oauth_token_path()).unlink()
    else:                                                  # by another program, not through this process
        session.write_text(json.dumps({"blocked": True}), "utf-8")

    def busy(_path):
        raise error

    monkeypatch.setattr(token_vault, "read_secret_text", busy)
    assert signed_in.signed_in() == "" and shown() == {}


def test_no_remembered_computer_owner_is_left_in_the_code():
    root = Path(__file__).resolve().parents[1]
    for folder in ("src", "config", "scripts"):
        for path in (root / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="replace")
            # Quoted: the old sync status. ACL-3600 has a field of the same name about a Multilogin workspace.
            assert not re.search("workspace_" + "email|[\"']other_" + "workspace[\"']|_uses_other_desktop", text), path
