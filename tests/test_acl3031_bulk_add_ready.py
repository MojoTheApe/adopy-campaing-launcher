"""ACL-3031: аккаунт из «Add accounts to my map» сам находит профиль по названию и свой кабинет изнутри профиля."""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

from tests.test_acl2920_assign_follows_logged_as import _post
from tests.test_acl3012_local_bulk_add import buyer  # noqa: F401 — та же машина байера во временной папке
from src.web import bulk_ready

A1, A2 = "act_" + "3" * 15, "act_" + "4" * 15   # номера собираем в тесте: сканер секретов не любит длинные цифры


class Fakes:
    """Каталог Multilogin, открытие профиля и Ads Manager — подделки; счётчики показывают, что трогали."""

    def __init__(self, catalog=None, default=None, listed=None, list_error=None, opened=True):
        self.catalog = catalog or []
        self.default = default if default is not None else {"ok": True, "act": A1, "account_name": "Cab 1"}
        self.listed = listed if listed is not None else [{"act": A1, "name": "Cab 1"}]
        self.list_error = list_error
        self.opened = opened
        self.searched, self.opens, self.lists = [], [], []

    def steps(self):
        from src.web import app as app_mod

        def search(name):
            self.searched.append(name)
            return list(self.catalog), ""          # весь каталог: отбор по названию — дело bulk_ready

        def open_profile(pid, folder, inst, label):
            self.opens.append(pid)
            return (self.opened, "" if self.opened else "The profile window is open by hand.")

        def read_default(pid, folder, inst):
            return dict(self.default)

        def list_accounts(name, hint):
            self.lists.append((name, hint))
            if self.list_error:
                raise RuntimeError(self.list_error)
            return list(self.listed)

        return bulk_ready.Steps(search=search, patch=app_mod._bulk_ready_patch, open_profile=open_profile,
                                read_default=read_default, list_accounts=list_accounts)


@pytest.fixture
def fakes(buyer, monkeypatch):  # noqa: F811
    from src.web import app as app_mod

    f = Fakes()
    monkeypatch.setattr(app_mod, "_bulk_ready_steps", f.steps)
    return f


def _add(text):
    from src.web import app as app_mod

    return _post(app_mod.api_user_assign_local_add, {"text": text})[1]


def _ready(name, choice=None):
    from src.web import app as app_mod

    return _post(app_mod.api_user_assign_local_ready, {"account_name": name, "choice": choice})[1]


def _row(name):
    from src.web import app as app_mod

    with open(app_mod.get_ad_account_map_path(), encoding="utf-8-sig", newline="") as f:
        return next(r for r in csv.DictReader(f) if r["account_name"] == name)


def test_one_profile_and_one_ad_account_make_the_account_ready(fakes):
    fakes.catalog = [{"profile_id": "p-g9", "folder_id": "f-9", "instance": "B", "name": "gamma  9"}]
    _add("Gamma 9, PE")
    d = _ready("Gamma 9")
    assert d["ok"] and d["profile"]["state"] == "ok" and d["ad_account"]["state"] == "ok"
    row = _row("Gamma 9")
    assert (row["profile_id"], row["folder_id"], row["multilogin_instance"], row["ad_account_id"]) == \
        ("p-g9", "f-9", "B", A1)
    assert row["country"] == "Peru"                     # прежние поля строки на месте
    assert d["readiness"] == {"profile": True, "ad_account": True, "act": A1, "page": False, "ready": True}
    assert "active campaigns" in d["page_note"]
    assert fakes.opens == ["p-g9"] and fakes.lists == [("Gamma 9", A1)]   # список — изнутри профиля, с его кабинетом


def test_no_profile_is_shown_on_the_line_and_nothing_is_opened(fakes):
    _add("Gamma 9, PE")
    d = _ready("Gamma 9")
    assert d["profile"]["state"] == "none" and "Gamma 9" in d["profile"]["error"]
    assert d["readiness"]["ready"] is False and fakes.opens == []
    assert _row("Gamma 9")["profile_id"] == ""


def test_several_profiles_wait_for_a_pick_then_the_pick_is_linked(fakes):
    fakes.catalog = [{"profile_id": "p-a", "folder_id": "", "instance": "A", "name": "Gamma 9"},
                     {"profile_id": "p-b", "folder_id": "", "instance": "B", "name": "Gamma 9"}]
    _add("Gamma 9, PE")
    d = _ready("Gamma 9")
    assert d["profile"]["state"] == "several" and [c["profile_id"] for c in d["profile"]["candidates"]] == ["p-a", "p-b"]
    assert _row("Gamma 9")["profile_id"] == "" and fakes.opens == []
    d = _ready("Gamma 9", {"profile_id": "p-b"})
    assert d["profile"]["state"] == "ok" and _row("Gamma 9")["profile_id"] == "p-b"
    assert d["readiness"]["ready"] is True
    bad = _ready("Gamma 9", {"profile_id": "p-zz"})            # уже связан: выбор профиля больше не нужен
    assert bad["profile"]["state"] == "ok"


def test_several_ad_accounts_offer_a_choice_and_write_only_the_pick(fakes):
    fakes.catalog = [{"profile_id": "p-g9", "name": "Gamma 9"}]
    fakes.listed = [{"act": A2, "name": "Cab 2"}, {"act": A1, "name": "Cab 1"}]
    _add("Gamma 9, PE")
    d = _ready("Gamma 9")
    assert d["ad_account"]["state"] == "choose"
    assert [c["act"] for c in d["ad_account"]["choices"]] == [A1, A2]   # кабинет Ads Manager — первым
    assert _row("Gamma 9")["ad_account_id"] == ""
    d = _ready("Gamma 9", {"act": A2})
    assert d["ad_account"] == {"state": "ok", "act": A2} and _row("Gamma 9")["ad_account_id"] == A2
    assert len(fakes.opens) == 1                                 # выбор не открывает профиль второй раз


def test_list_failure_keeps_the_ads_manager_account_as_a_confirm_choice(fakes):
    fakes.catalog = [{"profile_id": "p-g9", "name": "Gamma 9"}]
    fakes.list_error = "the page did not answer"
    _add("Gamma 9, PE")
    d = _ready("Gamma 9")
    assert d["ad_account"]["state"] == "choose" and d["ad_account"]["choices"][0]["act"] == A1
    assert "did not answer" in d["ad_account"]["error"]
    assert _row("Gamma 9")["ad_account_id"] == ""               # без подтверждения не пишем


def test_profile_that_does_not_open_marks_only_its_line(fakes):
    fakes.catalog = [{"profile_id": "p-g9", "name": "Gamma 9"}, {"profile_id": "p-d4", "name": "Delta 4"}]
    _add("Gamma 9, PE\nDelta 4, PE")
    fakes.opened = False
    bad = _ready("Gamma 9")
    fakes.opened = True
    good = _ready("Delta 4")
    assert bad["ad_account"]["state"] == "error" and "by hand" in bad["ad_account"]["error"]
    assert _row("Gamma 9")["profile_id"] == "p-g9"               # профиль связан, кабинет — на его строке
    assert good["readiness"]["ready"] is True


def test_ready_account_is_not_opened_again(fakes):
    d = _ready("Alpha 1")                                        # в карте уже есть профиль и кабинет
    assert d["readiness"]["ready"] is True and d["readiness"]["page"] is True
    assert fakes.searched == [] and fakes.opens == [] and fakes.lists == []


def test_a_crash_in_one_step_stays_on_the_line(fakes, monkeypatch):
    fakes.catalog = [{"profile_id": "p-g9", "name": "Gamma 9"}]
    _add("Gamma 9, PE")

    def boom(*a):
        raise OSError("disk")

    monkeypatch.setattr(fakes, "default", None)
    steps = fakes.steps()
    steps.read_default = boom
    from src.web import app as app_mod

    monkeypatch.setattr(app_mod, "_bulk_ready_steps", lambda: steps)
    d = _ready("Gamma 9")
    assert d["ok"] and d["ad_account"]["state"] == "error" and "disk" in d["ad_account"]["error"]


def test_unknown_account_and_empty_name(fakes):
    assert _ready("Nobody 7")["profile"]["state"] == "error"
    from src.web import app as app_mod

    status, body = _post(app_mod.api_user_assign_local_ready, {"account_name": " "})
    assert status == 400 and not body["ok"]


def test_catalog_search_asks_every_connected_slot_and_tags_the_instance(monkeypatch):
    from src.web import app as app_mod

    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_A", "tok-a")
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", "tok-b")
    seen = []

    def fake_search(_req, headers, text):
        seen.append((headers["Authorization"], text))
        if headers["Authorization"].endswith("tok-b"):
            return [], "HTTP 401"
        return [{"profile_id": "p-1", "folder_id": "", "name": "Gamma 9"}], ""

    monkeypatch.setattr(app_mod, "_mlx_search_all", fake_search)
    found, error = app_mod._bulk_ready_search("Gamma 9")
    assert [p["instance"] for p in found] == ["A"] and "expired" in error
    assert [t for _, t in seen] == ["Gamma 9", "Gamma 9"]
    monkeypatch.delenv("MULTILOGIN_AUTOMATION_TOKEN_A")
    monkeypatch.delenv("MULTILOGIN_AUTOMATION_TOKEN_B")
    assert app_mod._bulk_ready_search("Gamma 9") == ([], "Multilogin is not connected on this computer")


def test_ad_accounts_in_profile_reads_inside_the_profile_session(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from src.analysis_agent import account_spend_api as api

    calls = []

    class Client:
        def ad_accounts(self):
            return [{"account_id": A1[4:], "name": "Cab 1"}, {"account_id": A1[4:]}, {"id": A2, "name": "Cab 2"}]

    @contextmanager
    def fake_session(account, **kw):
        calls.append((account, kw))
        yield SimpleNamespace(client=Client())

    monkeypatch.setattr(api, "_session", fake_session)
    assert api.ad_accounts_in_profile("Gamma 9", A1) == [{"act": A1, "name": "Cab 1"}, {"act": A2, "name": "Cab 2"}]
    assert calls == [("Gamma 9", {"act_hint": A1})]


def test_open_session_takes_the_hint_only_when_the_map_has_no_number(monkeypatch):
    from types import SimpleNamespace

    from src.analysis_agent import account_spend_api as api

    monkeypatch.setattr(api._as, "_entry_for", lambda a: SimpleNamespace(ad_account_id="", profile_id=""))
    with pytest.raises(api.ApiReadError, match="no ad_account_id"):
        with api._open_session("Gamma 9"):
            pass
    with pytest.raises(api.ApiReadError, match="no profile_id"):    # с подсказкой номер есть, дальше — профиль
        with api._open_session("Gamma 9", act_hint=A1):
            pass


def test_page_runs_accounts_one_after_another_after_add():
    js = (Path(__file__).resolve().parents[1] / "src" / "web" / "static" / "user_assign_local.js").read_text(encoding="utf-8")
    assert "/api/user-assign/local-ready" in js
    assert "for (var i = 0; i < names.length; i++) await prepareOne(names[i]);" in js
    assert "setInterval" not in js and "setTimeout" not in js
