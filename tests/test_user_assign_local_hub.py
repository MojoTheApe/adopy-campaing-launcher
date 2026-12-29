"""ACL-3245: «Add accounts to my map» также пишет в хаб (POST /v1/my-accounts/add, ключ юзера).

Хаб подменён: ни одного настоящего запроса. Конфиг машины — во временной папке."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.test_acl2920_assign_follows_logged_as import _post
from src.web import hidden_accounts, user_accounts as uacc

EMAIL = "buyer.one@example.com"
KEY = EMAIL + ".1999999999." + "a" * 64
GOOGLE = "ya29.fake-google-token"


def _key(name):
    return " ".join(str(name).split()).casefold()


class FakeHub:
    """Хаб для user_accounts: /v1/my-accounts/add с занятыми аккаунтами, /v1/my-accounts для синхронизации."""

    def __init__(self):
        self.mode = "ok"            # ok | down | <HTTP-код>
        self.taken = {}             # ключ имени -> имя байера (None — без имени)
        self.mine = {}              # ключ имени -> строка, активная у юзера
        self.retry = set()          # ключи имён, на которые хаб отвечает retry
        self.calls = []             # (method, path, body|None, headers)

    def adds(self):
        return [c[2]["rows"] for c in self.calls if c[1] == "/v1/my-accounts/add"]

    def __call__(self, method, url, headers, body):
        path = url.split("https://hub.example", 1)[-1]
        data = json.loads(body.decode("utf-8")) if body else None
        self.calls.append((method, path, data, dict(headers)))
        if path == "/v1/session":
            return 200, {}, {"key": KEY, "email": EMAIL, "role": "buyer"}
        if self.mode == "down":
            raise OSError("connection refused")
        if self.mode != "ok":
            return int(self.mode), {}, {"error": "hub says no"}
        if headers.get("Authorization") != f"Bearer {KEY}":
            return 401, {}, {"error": "unauthorized"}
        if path == "/v1/my-accounts/add":
            results = []
            for row in data["rows"]:
                k = _key(row["account_name"])
                if k in self.retry:
                    results.append({"account_name": row["account_name"], "status": "retry"})
                elif k in self.taken:
                    results.append({"account_name": row["account_name"], "status": "taken", "by_name": self.taken[k]})
                elif k in self.mine and not self.mine[k].get("removed_at"):
                    results.append({"account_name": row["account_name"], "status": "already_mine"})
                else:
                    self.mine[k] = {**row, "removed_at": None}
                    results.append({"account_name": row["account_name"], "status": "added"})
            return 200, {}, {"ok": True, "results": results}
        if path == "/v1/my-accounts":
            accounts = [{"ad_account_id": "", "page_id": "", "page_name": "", "country": "", "multilogin_instance": "",
                         "folder_id": "", "profile_id": "", **r} for r in self.mine.values()]
            etag = '"' + str(abs(hash(json.dumps(accounts, sort_keys=True)))) + '"'
            if headers.get("If-None-Match") == etag:
                return 304, {"etag": etag}, None
            return 200, {"etag": etag}, {"accounts": accounts}
        return 404, {}, {"error": "not found"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Машина байера без ключа владельца; ключ юзера хаба есть (если тест его не уберёт)."""
    from config import paths, token_vault
    from src.web import account_links, app as app_mod

    monkeypatch.delenv("ACL_HUB_OWNER_KEY", raising=False)
    monkeypatch.setenv("ACL_HUB_URL", "https://hub.example")
    monkeypatch.setenv("ACL_LIBRARY_TOKEN", "")
    local = tmp_path / "local"
    local.mkdir()
    map_path = local / "map.csv"
    map_path.write_text("account_name,ad_account_id,page_id,multilogin_instance,folder_id,profile_id,country\n"
                        "Alpha 1,act_111111,77,A,f-1,p-1,Peru\n", encoding="utf-8")
    monkeypatch.setattr(paths, "get_local_config_dir", lambda: str(local))
    monkeypatch.setattr(paths, "get_ad_account_map_path", lambda: str(map_path))
    monkeypatch.setattr(paths, "get_hidden_accounts_path", lambda: str(local / "hidden.json"))
    monkeypatch.setattr(hidden_accounts, "get_hidden_accounts_path", lambda: str(local / "hidden.json"))
    monkeypatch.setattr(account_links, "get_local_config_dir", lambda: str(local))
    monkeypatch.setattr(account_links, "get_ad_account_map_path", lambda: str(map_path))
    (local / "token.json").write_text('{"refresh_token":"test-google-grant"}', encoding="utf-8")
    monkeypatch.setattr(paths, "get_google_oauth_token_path", lambda: str(local / "token.json"))
    monkeypatch.setattr(uacc, "token_status", lambda: "ok")
    monkeypatch.setattr(token_vault, "write_secret_text", lambda p, t: open(p, "w", encoding="utf-8").write(t))
    monkeypatch.setattr(token_vault, "read_secret_text", lambda p: open(p, encoding="utf-8").read())
    hub = FakeHub()
    monkeypatch.setattr(uacc, "_urllib_http", hub)
    uacc._save_key(KEY)
    from config import signed_in

    signed_in.write_label(local, signed_in.person_id(EMAIL), [signed_in.person_id(EMAIL)])   # ACL-3603: already changed
    with patch.object(app_mod, "get_ad_account_map_path", return_value=str(map_path)), \
            patch("src.analysis_agent.gsheet_accounts.fetch_account_rows", return_value=[]):
        yield hub, local


def _rows(local):
    with open(local / "map.csv", encoding="utf-8-sig", newline="") as f:
        return {r["account_name"]: r for r in csv.DictReader(f)}


def _add(text):
    from src.web import app as app_mod

    return _post(app_mod.api_user_assign_local_add, {"text": text})


def _sync(hub):
    return uacc.sync(http=hub, token_provider=lambda: GOOGLE)


def _pending(local, owner=EMAIL):
    p = local / "hub_pending_adds.json"
    if not p.is_file():
        return []
    return [r["account_name"] for r in json.loads(p.read_text(encoding="utf-8")).get("by_email", {}).get(owner, [])]


def _notes():
    from src.web import app as app_mod

    return _post(app_mod.api_user_assign_local_hub_notes, {})[1]["notes"]


# ── Add: одна отправка в хаб, ровно с добавляемыми строками ──────────────────

def test_add_sends_one_hub_call_with_exactly_the_new_rows_and_writes_them_locally(env):
    hub, local = env
    status, data = _add("Alpha 1, PE\nGamma 9, PE\nDelta 4, PE, act_444444\nNope, ZZ")
    assert status == 200 and data["ok"]
    assert data["added"] == ["Gamma 9", "Delta 4"]
    assert hub.adds() == [[
        {"account_name": "Gamma 9", "country": "Peru"},
        {"account_name": "Delta 4", "ad_account_id": "act_444444", "country": "Peru"},
    ]]
    add_call = [c for c in hub.calls if c[1] == "/v1/my-accounts/add"][0]
    assert add_call[0] == "POST" and add_call[3]["Authorization"] == f"Bearer {KEY}"
    rows = _rows(local)
    assert set(rows) == {"Alpha 1", "Gamma 9", "Delta 4"}
    assert rows["Gamma 9"]["country"] == "Peru"
    assert data["hub"] == "sent"
    assert _pending(local) == []


def test_already_mine_goes_to_the_local_map_like_added(env):
    hub, local = env
    hub.mine[_key("Gamma 9")] = {"account_name": "Gamma 9"}
    _status, data = _add("Gamma 9, PE")
    assert data["added"] == ["Gamma 9"]
    assert "Gamma 9" in _rows(local)
    assert data["results"][0]["state"] == "add" and data["results"][0]["added"] is True


def test_taken_is_not_added_locally_and_shows_the_holder_name(env):
    hub, local = env
    hub.taken[_key("Gamma 9")] = "Buyer Two"
    _status, data = _add("Gamma 9, PE\nDelta 4, PE")
    assert data["added"] == ["Delta 4"]
    taken = data["results"][0]
    assert taken["state"] == "taken" and taken["by_name"] == "Buyer Two"
    assert taken["error"] == "Already at Buyer Two"
    assert taken["added"] is False
    assert "Gamma 9" not in _rows(local)
    from src.web import account_links

    assert account_links.values_for("Gamma 9", "country") == []
    assert _pending(local) == []


def test_taken_without_a_name_says_another_buyer(env):
    hub, local = env
    hub.taken[_key("Gamma 9")] = None
    _status, data = _add("Gamma 9, PE")
    assert data["results"][0]["error"] == "Already at another buyer"
    assert "Gamma 9" not in _rows(local)


def test_check_stays_local_and_calls_no_hub(env):
    from src.web import app as app_mod

    hub, local = env
    _s, data = _post(app_mod.api_user_assign_local_preview, {"text": "Gamma 9, PE"})
    assert [r["state"] for r in data["results"]] == ["add"]
    assert hub.calls == []


def test_nothing_new_means_no_hub_call(env):
    hub, _local = env
    _status, data = _add("Alpha 1, PE\nNope, ZZ")
    assert data["added"] == [] and hub.calls == []
    assert "hub" not in data                                # нечего слать — ответ как раньше


# ── хаб недоступен: добавляем локально, говорим прямо, строки ждут ───────────

@pytest.mark.parametrize("mode", ["down", "500", "503", "401", "404", "429"])
def test_hub_down_adds_locally_marks_rows_and_queues_them(env, mode):
    hub, local = env
    hub.mode = mode
    status, data = _add("Gamma 9, PE\nDelta 4, PE")
    assert status == 200 and data["ok"]
    assert data["added"] == ["Gamma 9", "Delta 4"]
    assert set(_rows(local)) == {"Alpha 1", "Gamma 9", "Delta 4"}
    assert data["hub"] == "pending"
    assert "not in the hub yet" in data["hub_message"]
    reason = "did not answer" if mode == "down" else f"HTTP {mode}"
    assert reason in data["hub_message"]
    assert all(r["hub"] == "pending" for r in data["results"])
    assert _pending(local) == ["Gamma 9", "Delta 4"]


def test_hub_retry_answer_adds_locally_and_queues_that_row_only(env):
    hub, local = env
    hub.retry.add(_key("Gamma 9"))
    _status, data = _add("Gamma 9, PE\nDelta 4, PE")
    assert data["added"] == ["Gamma 9", "Delta 4"]
    assert [r.get("hub") for r in data["results"]] == ["pending", "sent"]
    assert _pending(local) == ["Gamma 9"]


def test_hub_refuses_the_rows_adds_locally_says_so_and_does_not_queue(env):
    hub, local = env
    hub.mode = "400"
    _status, data = _add("Gamma 9, PE")
    assert data["added"] == ["Gamma 9"]
    assert data["hub"] == "refused"
    assert "hub says no" in data["hub_message"]
    assert _pending(local) == []


def test_hub_answer_without_results_is_treated_as_down(env, monkeypatch):
    hub, local = env
    monkeypatch.setattr(uacc, "_urllib_http", lambda m, u, h, b: (200, {}, {"ok": True}))
    _status, data = _add("Gamma 9, PE")
    assert data["added"] == ["Gamma 9"] and data["hub"] == "pending"
    assert _pending(local) == ["Gamma 9"]


def test_hub_error_never_fails_the_page(env, monkeypatch):
    def boom(*_a):
        raise RuntimeError("unexpected")

    hub, local = env
    monkeypatch.setattr(uacc, "_urllib_http", boom)
    status, data = _add("Gamma 9, PE")
    assert status == 200 and data["ok"] and data["added"] == ["Gamma 9"]
    assert data["hub"] == "pending"


def test_local_write_failure_does_not_queue_the_row(env, monkeypatch):
    from src.web import app as app_mod

    hub, local = env
    hub.mode = "down"

    async def broken(_req):
        from fastapi.responses import JSONResponse

        return JSONResponse({"ok": False, "error": "disk full"}, status_code=500)

    monkeypatch.setattr(app_mod, "account_map_patch", broken)
    _status, data = _add("Gamma 9, PE")
    assert data["added"] == []
    assert _pending(local) == []


# ── без ключа юзера — ровно как сегодня ─────────────────────────────────────

def test_no_user_key_adds_locally_as_today_and_queues_until_sign_in(env):
    hub, local = env
    uacc._forget_key(blocked=True)
    status, data = _add("Gamma 9, PE")
    assert status == 200 and data["added"] == ["Gamma 9"]
    assert _rows(local)["Gamma 9"]["country"] == "Peru"               # запись в карту — как раньше
    assert hub.calls == []                                            # без ключа хаб не вызывается
    assert data["hub"] == "pending" and data["results"][0]["hub"] == "pending"
    assert "not signed in to the hub" in data["hub_message"] and "Add it again after you sign in" in data["hub_message"]
    assert _pending(local, owner="") == ["Gamma 9"]
    assert _pending(local) == []


def test_rows_added_before_the_sign_in_are_not_sent_for_the_person_who_signs_in(env):
    """ACL-3603: they are nobody's; the person is told once and adds their own ones again."""
    hub, local = env
    uacc._forget_key(blocked=True)
    _add("Gamma 9, PE")
    uacc._save_key(KEY)
    _sync(hub)
    assert hub.adds() == [] and "Gamma 9" not in _rows(local)
    assert _pending(local, owner="") == [] and _pending(local) == []
    assert _notes() == ["Added on this computer while nobody was signed in: Gamma 9. It is not in your list. "
                        "If it is yours, add it here."]
    _add("Gamma 9, PE")
    _sync(hub)
    assert hub.adds() == [[{"account_name": "Gamma 9", "country": "Peru"}]] and "Gamma 9" in _rows(local)


def test_no_key_and_nothing_new_answers_exactly_as_today(env):
    hub, local = env
    uacc._forget_key()
    _status, data = _add("Alpha 1, PE")
    assert set(data) == {"ok", "added", "results"}
    assert not (local / "hub_pending_adds.json").exists()


# ── очередь: следующая синхронизация шлёт один раз, успех чистит ─────────────

def test_next_sync_sends_pending_once_and_success_clears_it(env):
    hub, local = env
    hub.mode = "down"
    _add("Gamma 9, PE\nDelta 4, PE")
    hub.mode = "ok"
    hub.calls.clear()
    out = _sync(hub)
    assert out["ok"] and out["pending_sent"] == 2 and "pending_left" not in out
    assert hub.adds() == [[{"account_name": "Gamma 9", "country": "Peru"},
                           {"account_name": "Delta 4", "country": "Peru"}]]
    assert _pending(local) == []
    hub.calls.clear()
    _sync(hub)
    assert hub.adds() == []                                 # второй раз не шлём


def test_pending_left_by_a_previous_run_is_sent_on_the_first_sync(env):
    """Очередь живёт в файле, не в памяти: после перезапуска первая синхронизация её отправляет."""
    hub, local = env
    (local / "hub_pending_adds.json").write_text(json.dumps(
        {"by_email": {EMAIL: [{"account_name": "Gamma 9", "country": "Peru"}]}}), encoding="utf-8")
    _sync(hub)
    assert hub.adds() == [[{"account_name": "Gamma 9", "country": "Peru"}]]
    assert _pending(local) == []


def test_sync_keeps_pending_rows_while_the_hub_is_down(env):
    hub, local = env
    hub.mode = "down"
    _add("Gamma 9, PE")
    _sync(hub)
    hub.mode = "ok"
    real = hub.__call__
    out = _sync(lambda m, u, h, b: (503, {}, None) if u.endswith("/v1/my-accounts/add") else real(m, u, h, b))
    assert out["pending_left"] == 1
    assert "Gamma 9" in _rows(local)
    assert _pending(local) == ["Gamma 9"]


def test_sync_does_not_hide_a_pending_row_the_hub_still_lists_as_removed(env, monkeypatch):
    """Аккаунт был снят на хабе, байер добавил его снова, хаб не ответил: синхронизация его не прячет."""
    hub, local = env
    hub.mine[_key("Gamma 9")] = {"account_name": "Gamma 9"}
    _sync(hub)                                              # аккаунт пришёл с хаба, имя в состоянии
    hub.mine[_key("Gamma 9")]["removed_at"] = "2026-12-01T00:00:00Z"
    # убираем строку с карты, как будто байер её удалил, и добавляем снова, пока хаб лежит
    with open(local / "map.csv", encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["account_name"] != "Gamma 9"]
    with open(local / "map.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    hub.mode = "down"
    _add("Gamma 9, PE")
    assert _pending(local) == ["Gamma 9"]
    # хаб вернулся, но отправка из очереди не прошла (retry), а список ещё помнит снятие
    hub.mode = "ok"
    hub.retry.add(_key("Gamma 9"))
    _sync(hub)
    assert "Gamma 9" not in hidden_accounts.load()
    assert hidden_accounts._key("Gamma 9") not in hidden_accounts.load()
    assert _pending(local) == ["Gamma 9"]


def test_pending_row_that_turns_out_taken_leaves_the_queue_and_the_buyer_is_told_once(env):
    hub, local = env
    hub.mode = "down"
    _add("Gamma 9, PE")
    hub.mode = "ok"
    hub.taken[_key("Gamma 9")] = "Buyer Two"
    out = _sync(hub)
    assert _pending(local) == []
    assert out["pending_taken"] == [{"account_name": "Gamma 9", "by_name": "Buyer Two"}]
    assert "Gamma 9" in _rows(local)                        # строку с карты молча не удаляем
    notes = _notes()
    assert len(notes) == 1 and "Gamma 9 is already at Buyer Two" in notes[0] and "remove it" in notes[0]
    assert _notes() == []                                   # показываем один раз


def test_hub_refusing_queued_rows_on_sync_tells_the_buyer_instead_of_dropping_silently(env):
    hub, local = env
    hub.mode = "down"
    _add("Gamma 9, PE")
    hub.mode = "ok"
    real = hub.__call__
    out = _sync(lambda m, u, h, bd: (400, {}, {"error": "hub says no"}) if u.endswith("/v1/my-accounts/add")
                else real(m, u, h, bd))
    assert out["pending_refused"] == 1
    assert _pending(local) == []
    notes = _notes()
    assert len(notes) == 1 and "refused Gamma 9" in notes[0] and "hub says no" in notes[0]


def test_unknown_row_status_on_sync_is_a_refusal_not_an_endless_retry(env):
    hub, local = env
    hub.mode = "down"
    _add("Gamma 9, PE")
    hub.mode = "ok"
    real = hub.__call__
    _sync(lambda m, u, h, bd: (200, {}, {"ok": True, "results": [{"account_name": "Gamma 9", "status": "invalid"}]})
          if u.endswith("/v1/my-accounts/add") else real(m, u, h, bd))
    assert _pending(local) == []
    assert "refused Gamma 9" in _notes()[0]


def test_hub_without_the_add_endpoint_keeps_rows_queued(env):
    hub, local = env
    hub.mode = "down"
    _add("Gamma 9, PE")
    hub.mode = "ok"
    real = hub.__call__

    def no_endpoint(m, u, h, b):
        return (404, {}, {"error": "not found"}) if u.endswith("/v1/my-accounts/add") else real(m, u, h, b)

    _sync(no_endpoint)
    assert _pending(local) == ["Gamma 9"] and _notes() == []


def test_a_row_sent_successfully_on_sync_is_not_hidden_by_the_list_read_before_the_send(env):
    """Список с хаба читается до досылки: снятие в нём не прячет строку, которую досылка только что вернула."""
    hub, local = env
    hub.mine[_key("Gamma 9")] = {"account_name": "Gamma 9"}
    _sync(hub)
    hub.mine[_key("Gamma 9")]["removed_at"] = "2026-12-01T00:00:00Z"
    uacc.queue_pending(EMAIL, [{"account_name": "Gamma 9", "country": "Peru"}])
    real = hub.__call__

    def revive_on_add(m, u, h, b):
        if u.endswith("/v1/my-accounts/add"):
            hub.calls.append((m, "/v1/my-accounts/add", json.loads(b), dict(h)))
            return 200, {}, {"ok": True, "results": [{"account_name": "Gamma 9", "status": "added"}]}
        return real(m, u, h, b)

    _sync(revive_on_add)
    assert hidden_accounts._key("Gamma 9") not in hidden_accounts.load()
    assert _pending(local) == []


def test_queue_that_cannot_be_saved_is_said_plainly(env, monkeypatch):
    hub, local = env
    hub.mode = "down"

    def disk_full(*_a, **_k):
        raise uacc.PendingSaveError("disk full")

    monkeypatch.setattr(uacc, "queue_pending", disk_full)
    _status, data = _add("Gamma 9, PE")
    assert data["added"] == ["Gamma 9"]
    assert data["hub"] == "not_queued" and data["results"][0]["hub"] == "not_queued"
    assert "could not save them to send later (disk full)" in data["hub_message"]
    assert "refused" not in data["hub_message"]


def test_broken_queue_file_is_set_aside_not_overwritten_silently(env):
    hub, local = env
    (local / "hub_pending_adds.json").write_text("{not json", encoding="utf-8")
    hub.mode = "down"
    _add("Gamma 9, PE")
    assert (local / "hub_pending_adds.bad").read_text(encoding="utf-8") == "{not json"
    assert _pending(local) == ["Gamma 9"]


# ── одиночное подключение аккаунта (/account-map-patch) ─────────────────────

def _patch(body):
    from src.web import app as app_mod

    return _post(app_mod.account_map_patch, body)


def test_single_connect_of_a_new_account_sends_the_same_hub_call(env):
    hub, local = env
    status, data = _patch({"account_name": "Omega 5", "ad_account_id": "act_555555", "country": "PE",
                           "profile_id": "p-5"})
    assert status == 200 and data["ok"] and data["hub"] == "sent"
    assert hub.adds() == [[{"account_name": "Omega 5", "ad_account_id": "act_555555", "country": "PE", "profile_id": "p-5"}]]


def test_editing_an_account_the_hub_does_not_have_sends_the_whole_connection(env):
    hub, local = env
    status, data = _patch({"account_name": "Alpha 1", "profile_id": "p-new"})
    assert status == 200 and data["ok"] and data["hub"] == "sent"
    assert hub.adds() == [[{"account_name": "Alpha 1", "ad_account_id": "act_111111", "page_id": "77", "country": "Peru",
                            "multilogin_instance": "A", "folder_id": "f-1", "profile_id": "p-new"}]]


def test_connecting_a_profile_right_after_add_changes_the_hub_row(env):
    """ACL-3603: the list was not synced since Add, so the Hub answers already_mine and keeps its empty profile."""
    hub, local = env
    _add("Gamma 9, PE")
    seen = []

    def http(method, url, headers, body):
        if url.endswith("/v1/my-accounts/binding"):
            seen.append(json.loads(body))
            return 200, {}, {"ok": True}
        return hub(method, url, headers, body)

    with patch.object(uacc, "_urllib_http", http):
        _status, data = _patch({"account_name": "Gamma 9", "profile_id": "p-9"})
    assert data["hub"] == "sent" and seen == [{"account_name": "Gamma 9", "fields": {"profile_id": "p-9"}}]


def test_bulk_add_sends_one_hub_call_not_one_per_row_from_the_map_write(env):
    hub, local = env
    _add("Gamma 9, PE\nDelta 4, PE")
    assert len(hub.adds()) == 1


def test_single_connect_while_the_hub_is_down_queues_the_row(env):
    hub, local = env
    hub.mode = "down"
    _status, data = _patch({"account_name": "Omega 5", "country": "PE"})
    assert data["ok"] and data["hub"] == "pending" and "next sync" in data["hub_message"]
    assert _pending(local) == ["Omega 5"]


def test_single_connect_of_a_taken_account_saves_and_says_who_holds_it(env):
    hub, local = env
    hub.taken[_key("Omega 5")] = "Buyer Two"
    _status, data = _patch({"account_name": "Omega 5", "country": "PE"})
    assert data["ok"] and data["hub"] == "taken" and "Already at Buyer Two" in data["hub_message"]
    assert "Omega 5" in _rows(local) and _pending(local) == []


def test_single_connect_without_a_key_queues_until_sign_in(env):
    hub, local = env
    uacc._forget_key(blocked=True)
    _status, data = _patch({"account_name": "Omega 5", "country": "PE"})
    assert data["ok"] and data["hub"] == "pending" and "after you sign in" in data["hub_message"]
    assert hub.calls == [] and _pending(local, owner="") == ["Omega 5"]


def test_single_connect_hub_crash_never_fails_the_save(env, monkeypatch):
    hub, local = env

    def boom(*_a, **_k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(uacc, "add_to_hub", boom)
    status, data = _patch({"account_name": "Omega 5", "country": "PE"})
    assert status == 200 and data["ok"] and data["hub"] == "not_queued"
    assert "Omega 5" in _rows(local)


def test_pending_belongs_to_the_buyer_who_added_it(env):
    hub, local = env
    hub.mode = "down"
    _add("Gamma 9, PE")
    assert uacc.load_pending("someone.else@example.com") == []
    assert uacc.load_pending(EMAIL)[0]["account_name"] == "Gamma 9"


def test_repeated_add_while_pending_queues_the_row_once_with_the_newest_fields(env):
    hub, local = env
    hub.mode = "down"
    _add("Gamma 9, PE")
    uacc.queue_pending(EMAIL, [{"account_name": "gamma 9", "country": "Peru", "ad_account_id": "act_9"}])
    assert uacc.load_pending(EMAIL) == [{"account_name": "Gamma 9", "country": "Peru", "ad_account_id": "act_9"}]


def test_queue_and_hub_body_never_carry_local_only_fields(env):
    hub, local = env
    row = {"account_name": "X 1", "country": "Peru", "proxy_host": "h", "proxy_pass": "pw", "tracking_link": "t",
           "profile_id": "p"}
    uacc.queue_pending(EMAIL, [row])
    raw = (local / "hub_pending_adds.json").read_text(encoding="utf-8")
    assert "proxy" not in raw and "tracking" not in raw and KEY not in raw
    uacc.add_to_hub([row])
    assert hub.adds() == [[{"account_name": "X 1", "country": "Peru", "profile_id": "p"}]]


def test_broken_pending_file_is_treated_as_empty_and_kept_aside(env):
    hub, local = env
    (local / "hub_pending_adds.json").write_text("{not json", encoding="utf-8")
    assert uacc.load_pending(EMAIL) == []
    out = _sync(hub)
    assert out["ok"]
    assert (local / "hub_pending_adds.bad").is_file()


# ── повторное нажатие: второй Add ничего не шлёт ────────────────────────────

def test_second_add_of_the_same_lines_sends_nothing_new(env):
    hub, local = env
    _add("Gamma 9, PE")
    hub.calls.clear()
    _status, data = _add("Gamma 9, PE")
    assert hub.adds() == []
    assert data["results"][0]["state"] == "found"


# ── страница: подписи и защита от устаревшего ответа ─────────────────────────

def _node():
    import os
    import shutil

    node = shutil.which("node")
    if not node and os.environ.get("CI"):
        pytest.fail("node is required in CI for the page tests")
    return node


def test_page_shows_taken_not_in_hub_and_ignores_a_stale_answer():
    import subprocess

    node = _node()
    if not node:
        pytest.skip("node is not installed")
    root = Path(__file__).parent
    js = root.parent / "src" / "web" / "static" / "user_assign_local.js"
    out = subprocess.run([node, str(root / "user_assign_local_hub_harness.cjs"), str(js)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "ok" in out.stdout, out.stdout + out.stderr


def test_route_own_guard_queues_rows_when_the_hub_step_itself_crashes(env, monkeypatch):
    hub, local = env

    def boom(*_a, **_k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(uacc, "add_to_hub", boom)
    status, data = _add("Gamma 9, PE")
    assert status == 200 and data["ok"] and data["added"] == ["Gamma 9"]
    assert data["hub"] == "pending" and _pending(local) == ["Gamma 9"]


def test_queue_is_sent_on_a_not_modified_sync_too(env):
    hub, local = env
    _sync(hub)                                              # сохранён ETag: дальше хаб отвечает 304
    hub.mode = "down"
    _add("Gamma 9, PE")
    hub.mode = "ok"
    hub.calls.clear()
    out = _sync(lambda m, u, h, b: (304, {"etag": h.get("If-None-Match", "")}, None)
                if u.endswith("/v1/my-accounts") else hub(m, u, h, b))
    assert out["status"] == "not_modified" and out["pending_sent"] == 1
    assert hub.adds() == [[{"account_name": "Gamma 9", "country": "Peru"}]]
    assert _pending(local) == []


def test_a_crash_inside_the_flush_keeps_the_queue_and_protects_the_rows(env, monkeypatch):
    hub, local = env
    hub.mine[_key("Gamma 9")] = {"account_name": "Gamma 9"}
    _sync(hub)
    hub.mine[_key("Gamma 9")]["removed_at"] = "2026-12-01T00:00:00Z"
    uacc.queue_pending(EMAIL, [{"account_name": "Gamma 9", "country": "Peru"}])

    def boom(*_a):
        raise RuntimeError("disk")

    monkeypatch.setattr(uacc, "flush_pending", boom)
    out = _sync(hub)
    assert out["ok"] and out["pending_left"] == 1
    assert _pending(local) == ["Gamma 9"]
    assert hidden_accounts._key("Gamma 9") not in hidden_accounts.load()


def test_a_key_without_an_email_queues_as_unsigned_instead_of_promising_a_send(env):
    hub, local = env
    uacc._save_key("not-a-user-key")
    _status, data = _add("Gamma 9, PE")
    assert hub.adds() == []
    assert data["hub"] == "pending" and "Add it again after you sign in" in data["hub_message"]
    assert _pending(local, owner="") == ["Gamma 9"]
