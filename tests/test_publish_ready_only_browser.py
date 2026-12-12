"""Publish popup: «Publish N ready» и убрать не готовое из этой публикации (×).

Владелец 17.11: выбрал несколько кампаний, часть готова, часть нет. Не готовые
перечислены в окне; готовые он хочет отправить прямо оттуда, а лишние —
по желанию убрать крестиком. Крестик только снимает галочку и выводит
кампанию из этой публикации: черновик НЕ стирается (чёрновики стирает
только Remove человека в билдере). Окно не закрывается, страница не
перезагружается, второго подтверждения нет. Не готовое никогда не уходит.

Стенд — тот же, что у ACL-2353: настоящий шаблон, подменённые маршруты.
"""
from __future__ import annotations

import contextlib
import json
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl2353_review_browser import (  # noqa: E402,F401
    Fake, _open, _ready, _publish, _settle, _names, _body, _real, browser,
)

PIXEL_ERROR = {"audit": [{"rule": "pixel_ok", "status": "error", "ads": [], "detail": "The ad account has no pixel."}]}


def _hidden_names(p):
    return p.evaluate("() => [...document.querySelectorAll('form.open-account-form .cb-name-hidden')].map(x => x.value)")


def _setup(browser, count=3, bad_idx=(1,), tick=False):
    fake = Fake()
    p, fake, errors, ctx = _open(browser, fake=fake)
    _ready(p, count=count)
    names = _hidden_names(p)
    bad = [names[i] for i in bad_idx]
    fake.check_extra = lambda n: dict(PIXEL_ERROR) if n in bad else {}
    if tick:
        for i in range(count):
            p.locator('.cbd-camp input[type="checkbox"]').nth(i).check()
    return p, fake, errors, ctx, names, bad


@pytest.fixture(params=[1, 4], ids=["cpu1", "slow-cpu4"])
def cpu(request):
    """ACL-3224: тот же сценарий на CPU, замедленном в 4 раза (медленный раннер CI)."""
    return request.param


@contextlib.contextmanager
def _slow_cpu(p, cpu):
    """Замедлить CPU страницы на время шага (Confirm и ответ задания), потом вернуть обычную скорость."""
    cdp = p.context.new_cdp_session(p) if cpu > 1 else None
    if cdp:
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": cpu})
    try:
        yield
    finally:
        if cdp:
            cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})


def _until(p, cond, what, timeout_s=8.0):
    """Ждать условия на стороне Python: события подмены разбираются, пока страница ждёт."""
    deadline = time.monotonic() + timeout_s
    while not cond():
        assert time.monotonic() < deadline, "не дождались: " + what
        p.wait_for_timeout(20)


def _job_posted(resp):
    """Ответ на POST /publish-jobs: подмена уже записала тело задания в fake.jobs."""
    return resp.request.method == "POST" and resp.url.split("?")[0].endswith("/publish-jobs")


def _hold_prepare(p):
    """ACL-3224: держать ответ /connection/prepare (маршрут поверх подмены), пока тест его не отпустит."""
    held = []
    p.route("**/connection/prepare", lambda r: held.append(r))
    return held


def _jobs_names(fake):
    out = []
    for body in fake.jobs:
        out += _names(body)
    return out


@pytest.mark.parametrize("late", [False, True], ids=["post-at-once", "post-after-close"])
def test_ready_and_not_ready_are_listed_apart_and_the_button_counts_only_ready(browser, late, cpu):
    p, fake, errors, ctx, names, bad = _setup(browser)
    try:
        _publish(p)
        _settle(p)
        left, right = p.locator(".pc-left").inner_text(), p.locator(".pc-right").inner_text()
        for ok_name in (names[0], names[2]):
            assert ok_name in left, left
        assert "Will not be created (1)" in right and bad[0] in right
        assert "The ad account has no pixel." in right
        assert p.locator("#sfc-ok").inner_text() == "Publish 2 ready"
        assert p.locator("#sfc-ok").is_enabled()
        # Один шаг: без второго подтверждения.
        # ACL-3224: окно закрывается сразу, а POST задания уходит после ответа /connection/prepare.
        held = _hold_prepare(p) if late else []
        with _slow_cpu(p, cpu), p.expect_response(_job_posted, timeout=30000):
            p.locator("#sfc-ok").click()
            p.wait_for_function("document.querySelector('#safe-confirm-modal') === null")
            if late:  # окно уже закрыто, задание ещё не ушло - порядок медленного раннера CI
                try:
                    _until(p, lambda: held, "запрос /connection/prepare от Publish", timeout_s=15.0)
                    assert len(held) == 1 and json.loads(held[0].request.post_data)["account"] == "Demo"
                    assert fake.jobs == [], "задание ушло раньше ответа prepare"
                finally:  # отпустить и при падении: иначе ошибку закроет таймаут ожидания ответа
                    while held:
                        held.pop().fulfill(json={"ok": True, "code": "rpa_backend"})
        assert len(fake.jobs) == 1
        sent = _jobs_names(fake)
        assert sorted(sent) == sorted([names[0], names[2]]), sent   # не готовое не уходит, и крестик не нужен
        assert not _real(errors), errors
    finally:
        ctx.close()


def test_x_takes_the_campaign_out_keeps_the_popup_and_the_draft_survives_reload(browser, cpu):
    p, fake, errors, ctx, names, bad = _setup(browser, tick=True)
    try:
        p.evaluate("() => { window.__same_page = 'yes'; }")
        _publish(p)
        _settle(p)
        x = p.locator("#safe-confirm-modal .rv-blocked [data-rv-drop]")
        assert x.count() == 1
        x.click()
        assert p.locator("#safe-confirm-modal").count() == 1            # окно открыто
        assert p.evaluate("window.__same_page") == "yes"               # страница не перезагружалась
        assert "Will not be created" not in _body(p)
        assert p.locator("#sfc-ok").inner_text() == "Publish 2 ready"
        assert p.locator("#sfc-ok").is_enabled()
        assert fake.jobs == []
        # В билдере кампания снята с галочки, но осталась.
        assert p.evaluate("() => [...document.querySelectorAll('.cb-slot')].map(s => !!s._cbdPick)") == [True, False, True]
        assert p.evaluate("() => document.querySelectorAll('form.open-account-form .cb-slot').length") == 3
        # Подтверждение после удаления из списка не считается «изменённым».
        with _slow_cpu(p, cpu), p.expect_response(_job_posted, timeout=30000):
            p.locator("#sfc-ok").click()
            p.wait_for_function("document.querySelector('#safe-confirm-modal') === null")
        assert len(fake.jobs) == 1 and bad[0] not in _jobs_names(fake)
        assert sorted(_jobs_names(fake)) == sorted([names[0], names[2]])
        # Черновик жив после перезагрузки.
        saved = p.evaluate("() => JSON.stringify(cbKeep.all())")
        assert bad[0] in saved
        p.reload()
        p.evaluate("cbDrawer.open()")
        p.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 3")
        assert bad[0] in _hidden_names(p)
        assert not _real(errors), errors
    finally:
        ctx.close()


def test_x_works_when_nothing_was_ticked_publish_all(browser, cpu):
    p, fake, errors, ctx, names, bad = _setup(browser)
    try:
        _publish(p)
        _settle(p)
        p.locator("#safe-confirm-modal .rv-blocked [data-rv-drop]").click()
        assert p.locator("#sfc-ok").inner_text() == "Publish 2 ready"
        assert "Campaigns changed since this review" not in _body(p)
        with _slow_cpu(p, cpu), p.expect_response(_job_posted, timeout=30000):
            p.locator("#sfc-ok").click()
            p.wait_for_function("document.querySelector('#safe-confirm-modal') === null")
        assert len(fake.jobs) == 1
        assert sorted(_jobs_names(fake)) == sorted([names[0], names[2]])
    finally:
        ctx.close()


def test_nothing_ready_disables_the_button_and_shows_the_reason(browser):
    p, fake, errors, ctx, names, bad = _setup(browser, count=1, bad_idx=(0,))
    try:
        _publish(p)
        _settle(p)
        assert p.locator("#sfc-ok").inner_text() == "Publish 0 ready"
        assert p.locator("#sfc-ok").is_disabled()
        assert "Nothing can be created" in _body(p) and "The ad account has no pixel." in _body(p)
        p.locator("#sfc-ok").click(force=True)
        assert fake.jobs == []
    finally:
        ctx.close()


def test_not_ready_account_can_be_taken_out_and_is_never_sent(browser):
    fake = Fake()
    fake.ready = False
    p, fake, errors, ctx = _open(browser, fake=fake)
    try:
        _ready(p, count=2)
        _publish(p)
        _settle(p)
        assert "Not ready (1)" in _body(p)
        assert p.locator("#sfc-ok").is_disabled()
        p.locator("#safe-confirm-modal [data-rv-drop-acct]").click()
        assert p.locator("#safe-confirm-modal").count() == 1
        assert "Not ready" not in _body(p)
        assert p.locator("#sfc-ok").is_disabled()
        assert fake.jobs == []
        assert p.evaluate("() => document.querySelectorAll('form.open-account-form .cb-slot').length") == 2
    finally:
        ctx.close()
