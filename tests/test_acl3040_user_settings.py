"""ACL-3040: привязки к странам и убранное из стран едут за юзером (сверка с хабом через /v1/my-settings)."""
import json

import pytest

from src.web import account_links, builder_hidden, user_accounts as ua, user_settings as us
from tests.test_acl2899_user_accounts import (  # noqa: F401  (фикстура env и помощники)
    GOOGLE, Hub, acc, env, run, write_map,
)

EMAIL = "buyer@adopy.test"
KEY = "k"


@pytest.fixture(autouse=True)
def _buyer(monkeypatch, env):
    monkeypatch.setattr("src.web.buyer.get_selected_cm", lambda: "")


class SettingsHub:
    """Хаб-двойник: хранит строки как настоящий (имена без регистра, мягкие записи, ETag)."""

    def __init__(self):
        self.hidden = {}   # имя.lower -> (имя, hidden)
        self.links = {}    # (имя, kind, value).lower -> (имя, kind, value, removed)
        self.posts = []
        self.fail_post = False
        self.status = 200
        self.version = 0

    def __call__(self, method, url, headers, body):
        if not url.endswith("/v1/my-settings"):
            return 404, {}, None
        if self.status != 200:
            return self.status, {}, None
        if method == "POST":
            if self.fail_post:
                return 503, {}, None
            data = json.loads(body)
            self.posts.append(data)
            for r in data.get("hidden", []):
                self.hidden[r["account_name"].lower()] = (r["account_name"], r["hidden"])
            for r in data.get("links", []):
                k = (r["account_name"].lower(), r["kind"], r["value"].lower())
                self.links[k] = (r["account_name"], r["kind"], r["value"], bool(r.get("removed")))
            self.version += 1
            return 200, {}, {"ok": True}
        etag = f'"v{self.version}"'
        if headers.get("If-None-Match") == etag:
            return 304, {"etag": etag}, None
        return 200, {"etag": etag}, {
            "hidden": [{"account_name": n, "hidden": int(h), "updated_at": "t"} for n, h in self.hidden.values()],
            "links": [{"account_name": n, "kind": k, "value": v, "removed_at": "t" if rm else None, "updated_at": "t"}
                      for n, k, v, rm in self.links.values()],
        }

    def active_links(self):
        return sorted((n, v) for n, k, v, rm in self.links.values() if not rm)

    def hidden_now(self):
        return sorted(n for n, h in self.hidden.values() if h)


def settings(hub, email=EMAIL):
    return us.sync(hub, KEY, email)


def use_machine(monkeypatch, tmp_path, name):
    """Переключить файлы на «другую машину»: свои списки, связи и снимок сверки."""
    from config import paths

    local = tmp_path / name
    local.mkdir(exist_ok=True)
    monkeypatch.setattr(paths, "get_local_config_dir", lambda: str(local))
    monkeypatch.setattr(paths, "get_builder_hidden_path", lambda: str(local / "builder.json"))
    monkeypatch.setattr(builder_hidden, "get_builder_hidden_path", lambda: str(local / "builder.json"))
    monkeypatch.setattr(account_links, "get_local_config_dir", lambda: str(local))
    return local


def country_links():
    return sorted((r["account_name"], r["value"]) for r in account_links.load() if r["kind"] == "country" and r["account_name"])


# ── чистая сверка ────────────────────────────────────────────────────────

def test_plan_separates_own_and_foreign_changes():
    p = us.plan(local={"a", "c"}, base={"a", "b"}, remote={"a", "b", "d"})
    assert p == {"push_add": {"c"}, "push_remove": {"b"}, "pull_add": {"d"}, "pull_remove": set()}


def test_plan_same_change_on_both_sides_is_nothing():
    p = us.plan(local={"a", "c"}, base={"a"}, remote={"a", "c"})
    assert not any(p.values())
    p = us.plan(local={"a"}, base={"a", "b"}, remote={"a"})
    assert not any(p.values())


def test_plan_foreign_removal_reaches_this_machine():
    assert us.plan(local={"a", "b"}, base={"a", "b"}, remote={"a"})["pull_remove"] == {"b"}


# ── две машины одного юзера ──────────────────────────────────────────────

def out_of(country="CR"):
    return builder_hidden.labels_in("", country)


def test_country_and_removal_from_a_country_appear_on_machine_b(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    settings(hub)
    builder_hidden.hide("", "CR", ["Old One"])
    account_links.link("KLD_B88", "country", "CR")
    assert settings(hub)["status"] == "updated"
    assert hub.active_links() == [("KLD_B88", "CR")]

    use_machine(monkeypatch, tmp_path, "B")
    out = settings(hub)
    assert out["changed"] and out_of() == ["Old One"]
    assert country_links() == [("KLD_B88", "CR")]


def test_put_back_and_unlink_travel_back(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    account_links.link("Acc", "country", "Peru")
    settings(hub)
    use_machine(monkeypatch, tmp_path, "B")
    settings(hub)
    account_links.unlink("Acc", "country", "Peru")
    builder_hidden.hide("", "Peru", ["Acc"])
    settings(hub)
    assert hub.active_links() == []
    use_machine(monkeypatch, tmp_path, "A")
    settings(hub)
    assert country_links() == [] and out_of("Peru") == ["Acc"]
    builder_hidden.unhide("", "Peru", ["Acc"])
    account_links.link("Acc", "country", "Peru")
    settings(hub)
    use_machine(monkeypatch, tmp_path, "B")
    settings(hub)
    assert country_links() == [("Acc", "Peru")] and out_of("Peru") == []


def test_put_back_without_a_link_is_not_taken_out_again(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    settings(hub)
    builder_hidden.hide("", "CR", ["Stats Only"])
    settings(hub)
    builder_hidden.unhide("", "CR", ["Stats Only"])
    for _ in range(3):
        settings(hub)
    assert out_of() == []


def test_close_country_is_noticed_without_any_hook(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    account_links.link("X1", "country", "Chile")
    account_links.link("X2", "country", "Chile")
    settings(hub)
    use_machine(monkeypatch, tmp_path, "B")
    settings(hub)
    assert country_links() == [("X1", "Chile"), ("X2", "Chile")]
    use_machine(monkeypatch, tmp_path, "A")
    account_links.close_country("country", "Chile")
    settings(hub)
    use_machine(monkeypatch, tmp_path, "B")
    settings(hub)
    assert country_links() == []


def test_case_does_not_make_a_second_row(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    account_links.link("FacebookElf403", "country", "ecuador")
    settings(hub)
    use_machine(monkeypatch, tmp_path, "B")
    account_links.link("facebookelf403", "country", "Ecuador")
    settings(hub)
    assert len(hub.links) == 1 and hub.posts[-1:] == hub.posts[:1]  # B ничего не отправил: уже есть


def test_first_run_unites_both_sides(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    builder_hidden.hide("", "CR", ["Only A"])
    settings(hub)
    use_machine(monkeypatch, tmp_path, "B")
    builder_hidden.hide("", "CR", ["Only B"])
    settings(hub)
    assert sorted(out_of()) == ["Only A", "Only B"]


# ── что не едет ──────────────────────────────────────────────────────────

def test_nothing_but_whitelisted_fields_is_sent(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    builder_hidden.hide("", "CR", ["A2"])
    account_links.link("A1", "country", "Peru")
    settings(hub)
    body = hub.posts[0]
    assert set(body) == {"links"}
    assert all(set(r) <= {"account_name", "kind", "value", "removed"} for r in body["links"])


def test_empty_country_placeholder_is_not_sent(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    account_links.add_value("country", "Peru")
    assert settings(hub)["status"] == "not_modified" and hub.posts == []


# ── сбои ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("status", [404, 401, 500, 0])
def test_unavailable_hub_changes_nothing_and_retries_later(env, monkeypatch, tmp_path, status):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    account_links.link("A1", "country", "Peru")
    hub.status = status
    out = settings(hub)
    assert out["status"] == "unavailable" and not out["changed"]
    assert country_links() == [("A1", "Peru")] and hub.active_links() == []
    hub.status = 200
    settings(hub)
    assert hub.active_links() == [("A1", "Peru")]


def test_failed_post_keeps_snapshot_so_the_change_is_sent_next_time(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    account_links.link("A1", "country", "Peru")
    hub.fail_post = True
    assert settings(hub)["status"] == "unavailable"
    hub.fail_post = False
    settings(hub)
    assert hub.active_links() == [("A1", "Peru")]


def test_unexpected_answer_is_ignored(env, monkeypatch, tmp_path):
    use_machine(monkeypatch, tmp_path, "A")
    account_links.link("A1", "country", "Peru")
    odd = lambda m, u, h, b: (200, {}, {"accounts": []})  # noqa: E731 - ответ другого маршрута
    out = us.sync(odd, KEY, EMAIL)
    assert out["status"] == "unavailable" and country_links() == [("A1", "Peru")]


def test_exception_inside_is_swallowed(env, monkeypatch, tmp_path):
    use_machine(monkeypatch, tmp_path, "A")

    def boom(*a):
        raise RuntimeError("down")

    assert us.sync(boom, KEY, EMAIL)["status"] == "error"


def test_second_sync_without_changes_uses_etag_and_does_nothing(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    account_links.link("A1", "country", "Peru")
    settings(hub)
    settings(hub)  # полный ответ (после своей отправки ETag устарел), снимок получает новый ETag
    assert settings(hub)["status"] == "not_modified"


def test_other_user_on_the_machine_starts_from_scratch(env, monkeypatch, tmp_path):
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "A")
    account_links.link("A1", "country", "Peru")
    settings(hub, email="one@adopy.test")
    assert us.load_snapshot("two@adopy.test")["links"] == set()


# ── внутри синхронизации аккаунтов ───────────────────────────────────────

def test_account_sync_still_works_when_hub_has_no_settings_route(env):
    write_map(env, [{"account_name": "Acc", "ad_account_id": "1"}])
    r = run(Hub([acc("Acc", ad_account_id="2")]))
    assert r["status"] == "updated"


def test_country_removed_elsewhere_is_not_put_back_by_assignment(env, monkeypatch, tmp_path):
    """Страну убрали на другой машине: назначение хаба не должно поставить её снова."""
    class Both(Hub):
        def __init__(self, settings_hub, accounts):
            super().__init__(accounts)
            self.s = settings_hub

        def __call__(self, method, url, headers, body):
            if url.endswith("/v1/my-settings"):
                return self.s(method, url, headers, body)
            return super().__call__(method, url, headers, body)

    shared = SettingsHub()
    shared.links[("alpha", "country", "peru")] = ("Alpha", "country", "Peru", True)  # снято на машине A
    shared.version = 1
    write_map(env, [{"account_name": "Alpha", "country": "Peru", "ad_account_id": "1"}])
    r = ua.sync(http=Both(shared, [acc("Alpha", country="Peru")]), token_provider=lambda: GOOGLE)
    assert r["status"] == "updated"
    assert country_links() == []


def test_failed_link_apply_does_not_save_etag(env, monkeypatch, tmp_path):
    """Ревью ACL-3040: не применившаяся привязка не должна закрываться ETag-ом, иначе хаб ответит 304 и повтора не будет."""
    hub = SettingsHub()
    use_machine(monkeypatch, tmp_path, "m1")
    hub.links[("a1", "bogus", "x")] = ("A1", "bogus", "x", False)
    hub.version = 1
    settings(hub)
    snap = us.load_snapshot(EMAIL)
    assert snap["etag"] == ""
    assert ("a1", "bogus", "x") not in snap["links"]
