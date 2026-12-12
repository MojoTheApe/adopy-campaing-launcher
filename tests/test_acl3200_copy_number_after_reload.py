"""ACL-3200: номер копии («copy N») снимается правкой параметра и после перезагрузки страницы.

Корень: пока cbKeep раскладывал черновик, cbCopyNumberFollows ставил точку отсчёта (`_cbNumKey`)
в null. Тогда после перезагрузки первая правка таргетинга сама становилась точкой отсчёта, и
номер оставался («…_Zebra_35_10.12 copy 1»), если до правки ничто не позвало cbUpdateName. Позвать
могла фоновая синхронизация черновиков, поэтому test_acl3085…survives_reload то проходил, то нет
(в CI 2026-12-10 и локально около 1 из 5). Дата в имени тут ни при чём: key сравнивается без даты.
Здесь правка идёт сразу после раскладки, без синхронизаций, а часы и часовой пояс страницы
закреплены: полдень, полночь, граница месяца и года, пояса вне UTC.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl2672_lazy_builder_browser import _build, _campaigns_on_server, _until, make  # noqa: E402,F401
from test_acl3085_rail_duplicate_browser import _server_fields, browser  # noqa: E402,F401

NAMES = "Array.from(document.querySelectorAll('.cb-slot .cb-name-hidden')).map(h => h.value)"
NUMBERS = "Array.from(document.querySelectorAll('.cb-slot .cb-copy-n')).map(i => i.value)"
ZEBRA = """() => { const s = document.querySelectorAll('.cb-slot')[1];
  s.querySelector('.cb-targeting-search').value = 'Zebra'; cbUpdateName(s); return s.querySelector('.cb-name-hidden').value; }"""
PAGE_DDMM = """() => { const d = new Date();
  return String(d.getDate()).padStart(2, '0') + '.' + String(d.getMonth() + 1).padStart(2, '0'); }"""


def _t(s):
    return dt.datetime.fromisoformat(s)


# (часовой пояс страницы, момент копирования, момент перезагрузки, DD.MM копирования, DD.MM перезагрузки)
CLOCKS = [
    pytest.param(None, None, None, None, None, id="today"),
    pytest.param("UTC", _t("2026-12-10T16:11:00+00:00"), _t("2026-12-10T16:12:00+00:00"), "10.12", "10.12",
                 id="ci-failure-moment-utc"),
    pytest.param("Asia/Jerusalem", _t("2026-12-10T12:00:00+02:00"), _t("2026-12-10T12:01:00+02:00"), "10.12", "10.12",
                 id="noon-jerusalem"),
    pytest.param("Asia/Jerusalem", _t("2026-12-10T23:50:00+02:00"), _t("2026-12-11T00:10:00+02:00"), "10.12", "11.12",
                 id="midnight-jerusalem"),
    pytest.param("America/Los_Angeles", _t("2026-11-30T23:50:00-08:00"), _t("2026-12-01T00:10:00-08:00"), "30.11", "01.12",
                 id="month-boundary-los-angeles"),
    # UTC в эти моменты ещё 31.12 10:00 - дата страницы берётся из её пояса.
    pytest.param("Pacific/Kiritimati", _t("2026-12-31T23:50:00+14:00"), _t("2027-01-01T00:10:00+14:00"), "31.12", "01.01",
                 id="year-boundary-kiritimati"),
]


def _duplicate(p):
    """Кампания Gold в Mexico|Demo и её копия ⧉ из рейла; обе на сервере."""
    _build(p, "mexico", "Demo", "Gold")
    _until(lambda: len(_campaigns_on_server().get("mexico|Demo") or []) == 1, p)
    p.evaluate("cbDrawer.open()")
    p.wait_for_function("document.querySelectorAll('#cbd-body .cbd-camp-dup').length === 1")
    p.locator("#cbd-body .cbd-camp-dup").first.click()
    _until(lambda: len(_campaigns_on_server().get("mexico|Demo") or []) == 2, p)
    _until(lambda: (_server_fields("mexico|Demo")[1:2] or [{}])[0].get("copy_n") == "1", p)


def _assert_number_dropped(p):
    renamed = p.evaluate(ZEBRA)
    assert "Zebra" in renamed and " copy " not in renamed, renamed
    assert p.evaluate(NUMBERS) == ["", ""]
    # Снятый номер сохранён: следующая перезагрузка его не вернёт.
    _until(lambda: not _server_fields("mexico|Demo")[1].get("copy_n"), p)


def _reload(prof, p, at=None):
    if at is not None:
        prof.ctx.clock.set_system_time(at)
    p.reload()
    p.wait_for_function("window.cbSrv && cbSrv.ready()", polling=100)
    p.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 2", timeout=8000)


# Часы страницы стартуют с заданного момента и идут дальше; до границы суток 10 минут -
# с запасом на медленный CI между копированием и перезагрузкой.
@pytest.mark.parametrize("tz, built_at, reloaded_at, built_ddmm, reloaded_ddmm", CLOCKS)
def test_copy_number_drops_on_first_edit_after_reload(make, tz, built_at, reloaded_at, built_ddmm, reloaded_ddmm):
    prof = make(eager=["mexico"], tz=tz, clock=built_at)
    p = prof.open()
    built_ddmm = built_ddmm or p.evaluate(PAGE_DDMM)
    _duplicate(p)
    base = p.evaluate("document.querySelector('.cb-slot .cb-name-hidden').value")
    assert base.endswith("_" + built_ddmm), base
    assert p.evaluate(NAMES) == [base, base + " copy 1"]

    _reload(prof, p, reloaded_at)
    reloaded_ddmm = reloaded_ddmm or p.evaluate(PAGE_DDMM)
    # Номер пережил перезагрузку (и смену дня): key сравнивается без даты.
    assert p.evaluate(NUMBERS) == ["", "1"]
    names = p.evaluate(NAMES)
    assert names[1] == names[0] + " copy 1", names
    assert names[0].endswith("_" + reloaded_ddmm), names
    # Первая же правка параметра - сразу после раскладки, без синхронизаций - номер снимает.
    _assert_number_dropped(p)


@pytest.mark.parametrize("tz, built_at, reloaded_at", [
    pytest.param("Asia/Jerusalem", _t("2026-12-10T23:50:00+02:00"), _t("2026-12-11T00:10:00+02:00"), id="midnight-jerusalem"),
    pytest.param("Pacific/Kiritimati", _t("2026-12-31T23:50:00+14:00"), _t("2027-01-01T00:10:00+14:00"), id="year-boundary-kiritimati"),
])
def test_copy_number_kept_after_reload_without_edit(make, tz, built_at, reloaded_at):
    """Пересборка имени без правки (и через границу суток) номер не снимает, в том числе на сервере."""
    prof = make(eager=["mexico"], tz=tz, clock=built_at)
    p = prof.open()
    _duplicate(p)
    _reload(prof, p, reloaded_at)
    p.evaluate("document.querySelectorAll('.cb-slot').forEach(s => cbUpdateName(s))")
    p.evaluate("cbDrawer.open()")
    p.wait_for_function("document.querySelectorAll('#cbd-body .cbd-camp').length === 2")
    p.wait_for_timeout(1500)                       # пауза записи черновика прошла
    p.evaluate("document.querySelectorAll('.cb-slot').forEach(s => cbUpdateName(s))")
    assert p.evaluate(NUMBERS) == ["", "1"]
    names = p.evaluate(NAMES)
    assert names[1] == names[0] + " copy 1", names
    assert _server_fields("mexico|Demo")[1].get("copy_n") == "1"


def test_copy_that_is_a_twin_again_keeps_its_number_after_reload(make):
    """Правка, после которой копия снова тёзка другой карточки, номер оставляет (ACL-3131)."""
    prof = make(eager=["mexico"])
    p = prof.open()
    _duplicate(p)
    _reload(prof, p)
    original = p.evaluate("""() => { const s = document.querySelectorAll('.cb-slot')[0];
      s.querySelector('.cb-targeting-search').value = 'Zebra'; cbUpdateName(s); return s.querySelector('.cb-name-hidden').value; }""")
    renamed = p.evaluate(ZEBRA)
    assert renamed == original + " copy 1", (original, renamed)
    assert p.evaluate(NUMBERS) == ["", "1"]


def test_copy_number_drops_after_cross_tab_sync(make):
    """Копия пришла из другой вкладки через серверную копию (cbKeep apply), а не из своего localStorage."""
    first = make(eager=["mexico"])
    a = first.open()
    _build(a, "mexico", "Demo", "Gold")
    _until(lambda: len(_campaigns_on_server().get("mexico|Demo") or []) == 1, a)
    second = make(eager=["mexico"])
    b = second.open()
    b.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 1", timeout=8000)
    _until(lambda: "acl.builder.v2" in (b.evaluate("Object.keys(localStorage)") or []), b)
    a.evaluate("cbDrawer.open()")
    a.wait_for_function("document.querySelectorAll('#cbd-body .cbd-camp-dup').length === 1")
    a.locator("#cbd-body .cbd-camp-dup").first.click()
    _until(lambda: len(_campaigns_on_server().get("mexico|Demo") or []) == 2, a)
    # Во второй вкладке localStorage знает одну кампанию; копия приходит слиянием с сервером.
    assert len(json.loads(b.evaluate("localStorage.getItem('acl.builder.v2')"))["forms"]["mexico|Demo"]["campaigns"]) == 1
    _reload(second, b)
    assert b.evaluate(NUMBERS) == ["", "1"]
    _assert_number_dropped(b)


def test_copy_number_drops_after_lazy_hydration(make):
    """Тот же путь через ленивую страну (cbKeep.restoreForms после /builder-panel)."""
    seed = make(eager=["mexico"])
    sp = seed.open()
    _duplicate(sp)
    seed.close()

    prof = make(eager=[])
    p = prof.open()
    # Страна с черновиком строится сама, но тем же ленивым путём: тело с /builder-panel.
    p.evaluate("cid => aclBuilderLazy.ensure(cid)", "mexico")
    p.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 2", timeout=8000)
    assert "mexico" in prof.panel_hits, prof.panel_hits
    assert p.evaluate(NUMBERS) == ["", "1"]
    _assert_number_dropped(p)
