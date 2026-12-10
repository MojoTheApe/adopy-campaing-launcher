"""Своя вкладка профиля поверх сырого CDP-клиента ACL-1702, без Playwright.

Websocket-клиент не пишем второй раз: берём `RawCdp` из
`src.fb_ads_rpa.tab_watchdog` (стандартная библиотека, одно соединение к
браузеру, свой срок на каждый вызов). Здесь — только то, что нужно Graph-вызовам
изнутри профиля:

- вкладка всегда СВОЯ (`Target.createTarget`, как у Playwright — без
  `background`) и закрывается за собой:
  если робот или человек в этот момент работает в том же профиле, их вкладки
  мы не трогаем;
- подключение к ней — `Target.attachToTarget` с `flatten`, команды идут с
  `sessionId` по тому же соединению;
- последнюю вкладку браузера не закрываем: Chrome закрылся бы целиком, а с
  ним и профиль Multilogin (то же правило, что у сторожа ACL-1702).

Помощник живёт в ОТДЕЛЬНОМ мире вкладки (`Page.createIsolatedWorld` +
`Runtime.evaluate` с `contextId`): скрипты страницы его не видят, в главном
мире не остаётся ни одного свойства, и мы НИЧЕГО не оборачиваем на странице
(ревью r8: обёртки `fetch`/XHR убраны вовсе). Поэтому и `Network.*` не слушаем:
токен Ads Manager в Python не попадает (см. `token_capture`).

Троттлинг фона (живой пилот 5265, «CDP read timed out»): вкладка открыта
фоновой в окне, которое может быть свёрнуто, и Chrome душит её таймеры и
рендер. Снимаем так же, как робот (`browser._disable_background_throttling`):
`Emulation.setFocusEmulationEnabled` + `Page.setWebLifecycleState: active` —
на НАШЕЙ сессии, окно не показывается и фокус не забирается. Скринкаст робота
(`_keep_renderer_active`) не берём: ему нужен ответ на каждый кадр, а сырой
клиент события не читает.

Каждый вызов CDP, не дождавшийся ответа, — `CdpTimeout` с именем метода и
сроком: по сообщению видно, на каком шаге встали.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
import time
import urllib.parse
import urllib.request
from typing import Any, Callable

from src.fb_ads_rpa.tab_watchdog import CdpError, RawCdp

__all__ = ["CdpError", "CdpTimeout", "PageError", "StaleContextError",
           "SessionLostError", "PageIdentityError", "PageTab"]

#: Срок одного служебного вызова CDP (создать вкладку, подключиться, …).
CALL_S = 10.0
#: Срок вопроса браузеру об URL вкладки после таймаута (рендерер мог зависнуть).
TARGET_INFO_S = 5.0


def host_and_path(url: str) -> str:
    """`host/path` без query, фрагмента и логина: в текст ошибки токены не попадают."""
    try:
        parts = urllib.parse.urlsplit(url or "")
        return f"{parts.hostname or ''}{parts.path or ''}"
    except ValueError:
        return ""


class PageError(CdpError):
    """Скрипт во вкладке бросил исключение или вернул не то."""




#: Сетевые коды прокси/TLS на первой навигации (ACL-2321).
PROXY_NET_ERRORS = ("ERR_SSL_PROTOCOL_ERROR", "ERR_PROXY_CONNECTION_FAILED",
                    "ERR_TUNNEL_CONNECTION_FAILED", "ERR_TIMED_OUT")
_PROXY_ADVICE = ("Check the proxy of this profile in Multilogin, then try again. "
                 "Nothing was sent by this attempt.")
#: Резерв бюджета подготовки на саму повторную навигацию (пауза не съедает его целиком).
_RETRY_NAV_RESERVE_S = 15.0


def proxy_not_connected_message(code: str) -> str:
    """Текст человеку: SSL — «(SSL error)», остальные коды — нейтрально, с самим кодом."""
    what = "SSL error" if code == "ERR_SSL_PROTOCOL_ERROR" else f"network error {code}"
    return f"The profile's proxy did not connect ({what}). {_PROXY_ADVICE}"


_PAUSE_BEAT_S = 5.0


def proxy_network_error_code(text: str) -> str:
    """Код из списка прокси/TLS-ошибок, если он есть в тексте; иначе пустая строка."""
    upper = str(text or "").upper()
    for code in PROXY_NET_ERRORS:
        if code in upper:
            return code
    return ""


class ProxyNotConnectedError(PageError):
    """Прокси профиля не соединился даже после повтора; в Meta ничего не отправлялось."""

class CdpTimeout(CdpError, TimeoutError):
    """Браузер не ответил на вызов CDP в срок; в тексте — метод и срок."""


class StaleContextError(CdpError):
    """Отдельный мир исчез (документ сменился): создать заново и повторить."""


class SessionLostError(CdpError):
    """The owned target's CDP session detached; the sent call is never replayed."""


class PageIdentityError(CdpError):
    """The owned target no longer shows the expected Ads Manager account."""

    def __init__(self, kind: str = "other", signal: str = ""):
        self.kind = kind
        #: ACL-3106: the sanitized address the owned tab was found on (`graph.stop_signal`), for the stop text.
        self.signal = signal
        super().__init__("the owned tab no longer shows the expected Ads Manager account")


_COMMAND_DEADLINE = ContextVar("acl_connection_cdp_deadline",default=None)


def _budget_timeout(timeout):
    deadline = _COMMAND_DEADLINE.get()
    if deadline is None:
        return timeout
    left = deadline-time.monotonic()
    if left <= 0:
        raise CdpTimeout("Connection preparation time budget exhausted")
    return min(timeout,left)


#: ACL-2283 (B): while set, a tab that has not answered yet is waited for (the callable says whether the
#: machine is still busy and the patient deadline has not passed); unset = today's short limits.
_PATIENT_CHECK = ContextVar("acl_connection_patient_check", default=None)


@contextmanager
def patient_wait(check):
    token = _PATIENT_CHECK.set(check)
    try:
        yield
    finally:
        _PATIENT_CHECK.reset(token)


def patient_active() -> bool:
    """True when a silent tab should still be waited for (busy machine, patient deadline not reached)."""
    check = _PATIENT_CHECK.get()
    if check is None:
        return False
    try:
        return bool(check())
    except Exception:  # noqa: BLE001
        return False


@contextmanager
def command_budget(seconds):
    previous = _COMMAND_DEADLINE.get()
    deadline = time.monotonic()+seconds
    token = _COMMAND_DEADLINE.set(min(previous,deadline) if previous is not None else deadline)
    try:
        yield
    finally:
        _COMMAND_DEADLINE.reset(token)


def _call(cdp: Any, method: str, params: dict | None = None, *, session_id: str = "",
          timeout: float = CALL_S, on_event: Callable[[dict], None] | None = None) -> dict:
    try:
        timeout = _budget_timeout(timeout)
        extra = {"on_event": on_event} if on_event is not None else {}
        return cdp.call(method, params or {}, session_id=session_id, timeout=timeout, **extra)
    except TimeoutError as exc:
        if isinstance(exc, CdpTimeout):
            raise
        raise CdpTimeout(f"{method}: the browser did not answer within {timeout:.0f} s") from exc


def _looks_stale(message: str) -> bool:
    low = (message or "").lower()
    return ("cannot find context" in low or "context with specified id" in low
            or "execution context was destroyed" in low or "no execution context" in low
            or "unique context id" in low)


def _profile_context(cdp: Any, timeout: float) -> tuple[str, int]:
    """Контекст существующих страниц профиля; неоднозначность не угадываем."""
    try:
        reply = _call(cdp, "Target.getTargets", timeout=timeout)
        pages = reply.get("targetInfos")
        if not isinstance(pages, list) or any(not isinstance(row, dict) for row in pages):
            raise ValueError("invalid target metadata")
        pages = [row for row in pages if row.get("type") == "page" and not row.get("subtype")]
        contexts = [row.get("browserContextId", "") for row in pages]
        if not pages:
            # У нового профиля страниц ещё нет: Chrome не перечисляет default
            # среди getBrowserContexts, поэтому пустой список означает default.
            contexts = _call(cdp, "Target.getBrowserContexts", timeout=timeout).get("browserContextIds")
            if not isinstance(contexts, list):
                raise ValueError("invalid context metadata")
        if any(not isinstance(value, str) or len(value) > 256 or (value and not value.isprintable())
               for value in contexts):
            raise ValueError("invalid context metadata")
    except CdpTimeout:
        raise
    except Exception:
        raise CdpError("could not determine the profile browser context; no tab was opened") from None
    choices = set(contexts)
    if len(choices) > 1:
        raise CdpError("the profile has multiple browser contexts; cannot safely open an owned tab")
    if not pages and choices:
        # Default существует неявно даже при одном именованном контексте.
        # Без страницы профиля выбирать между ними по порядку нельзя.
        raise CdpError("no page identifies the profile browser context; open Ads Manager in the profile first")
    context = next(iter(choices), "")
    # Только режим и количество: идентификаторы контекстов/целей и URL не пишем.
    from src.fb_api import launch as _launch
    _launch._record({"event": "fb_api_tab_context", "ok": True,
                     "context_kind": "nondefault" if context else "default", "page_count": len(pages)})
    return context, len(pages)


def is_ads_manager_url(url: str) -> bool:
    """ACL-2299: an Ads Manager page (facebook.com host, /adsmanager path). Nothing else is ever closed."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return (host == "facebook.com" or host.endswith(".facebook.com"))         and (parts.path or "").lower().startswith("/adsmanager")


def is_light_work_url(url: str) -> bool:
    """ACL-2344: the light work page (`light_tab.LIGHT_URL`). Left open by a process that died, it has no
    interception any more - a reload would go to Meta - so the restored-tab clean-up closes it too."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    return (parts.hostname or "").lower() == "adsmanager.facebook.com" and parts.path == "/__acl_work"


class PageTab:
    """Одна своя вкладка в браузере профиля."""

    def __init__(self, cdp: Any, target_id: str, session_id: str, *, cdp_url: str = ""):
        self._cdp = cdp
        self._cdp_url = cdp_url
        self.target_id = target_id
        self.session_id = session_id
        self.closed = False
        PageTab._LIVE.add(target_id)          # ACL-2299: never closed by another tab's clean-up in this process
        self._recovery_attempted = False
        self._navigation_url = ""
        #: Удалось ли снять троттлинг фона: {"focus": bool, "lifecycle": bool}.
        self.throttle: dict = {}
        #: Первая навигация после нашего холодного старта ещё впереди (ACL-2095 п. 5/7).
        self._first_nav_cold = False
        self._first_nav_done = False
        self._sleep: Callable[[float], None] = time.sleep

    @classmethod
    def open(cls, cdp_url: str, *, connect: Callable[..., Any] | None = None,
             call_s: float | None = None) -> "PageTab":
        """Подключиться к браузеру профиля и открыть в нём свою пустую вкладку.

        Холодный старт (TEST9095y, 9403A: `Page.enable` не ответил за 10 с):
        профиль, который мы только что подняли (`launch.mark_started`), на первые
        вызовы — подключение, вкладка, `Page.enable`, снятие троттлинга —
        получает `ACL_CDP_COLD_START_S` (40 с). Дальше у вкладки обычные сроки
        (`CALL_S`), а отметка порта снимается после первой удачной вкладки.
        """
        from src.fb_api import launch as _launch

        since = _launch.cold_since(cdp_url) if call_s is None else None
        cold = since is not None
        if call_s is None:
            call_s = _launch.cold_start_s() if cold else CALL_S
        call_s = _budget_timeout(call_s)
        timings: dict = {}
        step = "connect"
        began = time.monotonic()
        try:
            if cold and connect is None:
                # П. 8a: порт от MLX — ещё не готовый браузер (B97 13:27: порт отдан за
                # 11,6 с, браузер поднялся на 10–30 с позже). Ждём `/json/version`.
                step = "ready"
                ready, took = _launch.wait_ready(cdp_url, budget_s=call_s)
                timings["ready_s"] = took
                if not ready:
                    raise CdpTimeout(f"ready: the browser did not answer /json/version within {call_s:.0f} s")
                step = "connect"
            try:
                cdp = (connect or RawCdp.connect)(cdp_url, timeout=_budget_timeout(call_s))
            except TimeoutError as exc:
                raise CdpTimeout(f"connect: the browser did not answer within {call_s:.0f} s") from exc
            timings["connect_s"] = time.monotonic() - began
            if cold:
                _launch.mark_ready(cdp_url)
            step = "tab"
            tab = cls._open_on(cdp, cdp_url, call_s, timings, began)
            # П. 5/7: первая навигация после холодного старта — сначала проба прокси.
            tab._first_nav_cold = cold
        except BaseException as exc:
            if cold:
                failed = str(exc).split(":", 1)[0] if isinstance(exc, CdpTimeout) else step
                _launch.record_cold_open(ok=False, since_start_s=since, budget_s=call_s,
                                         timings={**timings, "total_s": time.monotonic() - began},
                                         step=failed)
            raise
        if cold:
            _launch.record_cold_open(ok=True, since_start_s=since, budget_s=call_s,
                                     timings={**timings, "total_s": time.monotonic() - began})
            _launch.forget(cdp_url)
        return tab

    @classmethod
    def _open_on(cls, cdp: Any, cdp_url: str, call_s: float, timings: dict, began: float) -> "PageTab":
        target_id = ""
        try:
            # Ровно как Playwright (`crBrowser`: {url:"about:blank", browserContextId}),
            # без `background`. Проба ревьюера на настоящем Chrome: вкладка с
            # background:true НИКОГДА не отвечает на Page.enable (живой 5414/5265).
            # Свёрнутое окно остаётся свёрнутым и на экран не выходит; наша вкладка
            # лишь становится активной в нём, а при закрытии браузер сам
            # активирует соседнюю.
            context, _ = _profile_context(cdp, call_s)
            params = {"url": "about:blank"}
            if context:
                params["browserContextId"] = context
            created = _call(cdp, "Target.createTarget", params, timeout=call_s)
            target_id = str(created.get("targetId") or "")
            if not target_id:
                raise CdpError("the browser did not open a tab")
            attached = _call(cdp, "Target.attachToTarget",
                             {"targetId": target_id, "flatten": True}, timeout=call_s)
            session_id = str(attached.get("sessionId") or "")
            if not session_id:
                raise CdpError("could not attach to the new tab")
            tab = cls(cdp, target_id, session_id, cdp_url=cdp_url)
            # Живой пилот 5414: «Page.enable: the browser did not answer». Мы
            # уже на ОДНОМ websocket браузера с flatten-сессией (как Playwright),
            # отдельный websocket страницы не открываем. Но если в браузере кто-то
            # держит Target.setAutoAttach{waitForDebuggerOnStart:true} (агент
            # Multilogin/Mimic, сессия робота), новая цель стартует НА ПАУЗЕ, и
            # рендерер не отвечает на Page.enable, пока её не отпустят. Playwright
            # шлёт Runtime.runIfWaitingForDebugger после подключения — делаем так
            # же, на НАШЕЙ сессии. Если цель не на паузе, команда — пустая. Это не
            # Runtime.enable: домен Runtime не включается.
            try:
                tab.call("Runtime.runIfWaitingForDebugger", timeout=call_s)
            except CdpTimeout:
                raise
            except CdpError:
                pass
            # Runtime.enable не зовём: Runtime.evaluate работает и без него, а
            # включённый домен Runtime — известный признак автоматизации.
            tab.call("Page.enable", timeout=call_s)
            timings["enable_s"] = time.monotonic() - began
            tab.throttle = tab.keep_active(timeout=call_s)
            # ACL-2299 (A): restored Ads Manager tabs of the profile load at once and freeze the tab we drive.
            tab.close_restored_ads_manager_tabs(context, timeout=call_s)
            return tab
        except BaseException:
            if target_id:
                # F4: на пути ошибки тоже не закрываем последнюю вкладку браузера
                # (Chrome и профиль Multilogin ушли бы вместе с ней).
                try:
                    cls._close_unless_last(cdp, target_id, call_s)
                except Exception:
                    pass
            try:
                cdp.close()
            except Exception:
                pass
            raise

    @staticmethod
    def _close_unless_last(cdp: Any, target_id: str, call_s: float) -> None:
        """Закрыть цель, если в браузере есть другие вкладки; единственную не трогаем.

        Список вкладок не получен — тоже не закрываем: лучше оставить
        пустую about:blank, чем уронить браузер.
        """
        infos = (cdp.call("Target.getTargets", timeout=call_s) or {}).get("targetInfos") or []
        pages = [t for t in infos if t.get("type") == "page" and not t.get("subtype")]
        if len(pages) > 1:
            cdp.call("Target.closeTarget", {"targetId": target_id}, timeout=call_s)

    #: ACL-2299: target ids of the tabs this process drives (opened by `PageTab`, not yet closed).
    _LIVE: set = set()
    #: ACL-2299: the profile's other pages before / after the clean-up and how many were closed (None - not run).
    page_count_before: int | None = None
    page_count_after: int | None = None
    closed_restored: int = 0
    skipped_attached: int = 0
    skipped_owned: int = 0

    def close_restored_ads_manager_tabs(self, context: str, *, timeout: float = CALL_S) -> int:
        """ACL-2299 (A): close the Ads Manager tabs the profile restored at its start; keep ours.

        Only pages of this profile's browser context whose address is an Ads Manager page (or an orphan
        ACL-2344 light work page, `is_light_work_url`) and that are not the tab we drive are closed. Any other page (the owner's mail, a doc, a store, an unknown or still
        blank page) is never touched. The browser answers `Target.closeTarget` even when a renderer is
        frozen. Any failure leaves the tabs as they are: the tab opens either way. The page counts before
        and after are logged in `fb_api_tab_context` and kept on the tab for the stop rows.
        """
        try:
            infos = (self._cdp.call("Target.getTargets", timeout=timeout) or {}).get("targetInfos") or []
            pages = [t for t in infos if isinstance(t, dict) and t.get("type") == "page"
                     and not t.get("subtype") and t.get("targetId") != self.target_id
                     and str(t.get("browserContextId") or "") == (context or "")]
        except Exception:  # noqa: BLE001 - the clean-up never fails the open
            return 0
        owned = set(PageTab._LIVE)
        try:
            from src.fb_api import warm as _warm
            owned |= _warm.registry().known_targets()      # tabs of the warm store (this and the other server)
        except Exception:  # noqa: BLE001
            pass
        closed = skipped_attached = skipped_owned = 0
        # The browser must keep at least one page besides the one we drive (a lone restored page that was
        # closed made Chrome/Mimic exit on the live 9095 run): nothing is closed when there is only one other
        # page, and at most `len(pages) - 1` of the others are ever closed, so one of them always stays.
        may_close = max(0, len(pages) - 1)
        kept_last = 0
        for row in pages:
            if not (is_ads_manager_url(str(row.get("url") or "")) or is_light_work_url(str(row.get("url") or ""))):
                continue
            if closed >= may_close:
                kept_last += 1
                continue
            if row.get("attached") is True:
                skipped_attached += 1          # someone has a debugger on it: it is being driven, leave it
                continue
            if str(row.get("targetId") or "") in owned:
                skipped_owned += 1             # a tab ACL itself drives (another job, the other server)
                continue
            try:
                self._cdp.call("Target.closeTarget", {"targetId": str(row.get("targetId") or "")}, timeout=timeout)
                closed += 1
            except Exception:  # noqa: BLE001
                continue
        self.page_count_before, self.page_count_after, self.closed_restored = len(pages), len(pages) - closed, closed
        self.skipped_attached, self.skipped_owned = skipped_attached, skipped_owned
        try:
            from src.fb_api import launch as _launch
            _launch._record({"event": "fb_api_tab_context", "ok": True, "phase": "after_restored_cleanup",
                             "page_count_before": len(pages), "page_count_after": len(pages) - closed,
                             "closed_ads_manager": closed, "skipped_attached": skipped_attached,
                             "skipped_owned": skipped_owned, "kept_last_page": kept_last})
        except Exception:  # noqa: BLE001
            pass
        return closed

    def browser_url(self, timeout: float = TARGET_INFO_S) -> str:
        """URL нашей цели от БРАУЗЕРНОГО процесса (`Target.getTargetInfo`, без sessionId).

        Браузер отвечает, даже когда рендерер вкладки завис. Не ответил — пустая
        строка (вызывающий оставляет исходный `CdpTimeout`).
        """
        try:
            got = self._cdp.call("Target.getTargetInfo", {"targetId": self.target_id}, timeout=timeout)
            return str(((got or {}).get("targetInfo") or {}).get("url") or "")
        except Exception:
            return ""

    # -- вызовы во вкладку
    @property
    def navigation_url(self) -> str:
        """Last successful explicit navigation intent, never a discovered URL.

        A replacement Graph helper may inherit this account binding on our tab.
        Recovery still verifies the actual target and frame against it.
        """
        return self._navigation_url

    @property
    def recovery_attempted(self) -> bool:
        """Keep strict identity checks across helper replacements after recovery."""
        return self._recovery_attempted

    def call(self, method: str, params: dict | None = None, *, timeout: float = CALL_S,
             on_event: Callable[[dict], None] | None = None) -> dict:
        if self.closed:
            raise CdpError("the tab is closed")
        if on_event is None:
            on_event = self.on_event
        try:
            return _call(self._cdp, method, params, session_id=self.session_id, timeout=timeout,
                         on_event=on_event)
        except CdpError as exc:
            if "session with given id not found" in str(exc).lower():
                raise SessionLostError("the owned tab's browser session was detached") from exc
            raise

    def call_session(self, session_id: str, method: str, params: dict | None = None, *,
                     timeout: float = CALL_S) -> dict:
        """A command for ANOTHER session of this connection (a dedicated worker of the tab, ACL-2629).

        No `on_event`: called from an event handler, the nested call defers everything it reads (see `RawCdp.call`).
        """
        if self.closed:
            raise CdpError("the tab is closed")
        return _call(self._cdp, method, params, session_id=session_id or self.session_id, timeout=timeout)

    #: Optional handler for CDP events of this tab (the light work tab's interception, ACL-2344).
    on_event: Callable[[dict], None] | None = None
    #: ACL-2344: the `light_tab.LightDocument` of a light work tab (None - an ordinary tab).
    light: Any = None

    def mark_light(self, doc: Any) -> None:
        """This tab shows the light document: identity checks accept only `LIGHT_URL`, no reload."""
        self.light = doc
        from src.fb_api.light_tab import LIGHT_URL
        self._navigation_url = LIGHT_URL

    def pump(self, seconds: float) -> int:
        """Handle `on_event` events for `seconds` without sending anything (probe only)."""
        if self.on_event is None or self.closed:
            time.sleep(max(0.0, seconds))
            return 0
        return self._cdp.drain(seconds, self.on_event)

    @staticmethod
    def _check_url(actual: str, expected: str) -> None:
        """Check location only; never navigate to repair a changed identity."""
        from src.fb_api import graph

        got, wanted = urllib.parse.urlsplit(actual), urllib.parse.urlsplit(expected)
        path = got.path.lower()
        # ACL-3106: the one lock rule (host + first segment); a 2FA setup page is only "another page" below.
        if graph.classify_stop_url(path, got.hostname or "") == "checkpoint":
            raise PageIdentityError("checkpoint", signal=graph.stop_signal(actual))
        if path.startswith(("/login", "/recover")):
            raise PageIdentityError("login")
        from src.fb_api.light_tab import LIGHT_URL
        if expected == LIGHT_URL or actual == LIGHT_URL:
            # ACL-2344: the light work tab is exactly its one document; anything else is another page
            if actual != LIGHT_URL or expected != LIGHT_URL:
                raise PageIdentityError()
            return
        account = urllib.parse.parse_qs(wanted.query).get("act")
        if (not expected or wanted.scheme != "https" or
                wanted.netloc != "adsmanager.facebook.com" or
                not account or len(account) != 1 or not account[0].isdigit() or
                (got.scheme, got.netloc, got.path) != (wanted.scheme, wanted.netloc, wanted.path) or
                urllib.parse.parse_qs(got.query).get("act") != account):
            raise PageIdentityError()

    def verify_url(self, expected_url: str) -> None:
        """Check the attached main frame, not a stale target-list snapshot."""
        frame = (self.call("Page.getFrameTree").get("frameTree") or {}).get("frame") or {}
        self._check_url(str(frame.get("url") or ""), expected_url)

    def recover_session(self, expected_url: str) -> None:
        """One reattach to our exact target on the existing browser connection.

        Only a caller that has not sent a Graph call may retry its local work.
        No endpoint discovery, replacement tab, reload, or original-call replay.
        """
        if self.closed or self._recovery_attempted:
            raise CdpError("the owned browser session cannot be recovered again")
        self._recovery_attempted = True
        self._check_url(expected_url, expected_url)
        info = _call(self._cdp, "Target.getTargetInfo", {"targetId": self.target_id}).get("targetInfo") or {}
        if info.get("targetId") != self.target_id or info.get("type") != "page" or info.get("subtype"):
            raise CdpError("the owned browser target is unavailable")
        self._check_url(str(info.get("url") or ""), expected_url)
        attached = _call(self._cdp, "Target.attachToTarget", {"targetId": self.target_id, "flatten": True})
        session_id = str(attached.get("sessionId") or "")
        if not session_id or session_id == self.session_id:
            raise CdpError("the browser did not return a new owned-tab session")
        self.session_id = session_id
        if self.light is not None:
            # ACL-2344: interception belongs to a CDP session; the new one must answer the origin again
            # before anything else can make the tab load (nothing of the origin may reach Meta)
            self.light.intercept()
        self.call("Page.enable")
        self.verify_url(expected_url)
        self.throttle = self.keep_active()

    def keep_active(self, *, timeout: float = CALL_S) -> dict:
        """Снять троттлинг фона на НАШЕЙ сессии, не показывая окно (как робот, ACL-1402)."""
        status = {"focus": False, "lifecycle": False}
        try:
            self.call("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=timeout)
            status["focus"] = True
        except (CdpTimeout, SessionLostError):
            raise
        except Exception:
            pass
        try:
            self.call("Page.setWebLifecycleState", {"state": "active"}, timeout=timeout)
            status["lifecycle"] = True
        except (CdpTimeout, SessionLostError):
            raise
        except Exception:
            pass
        return status

    def main_frame_id(self) -> str:
        tree = self.call("Page.getFrameTree").get("frameTree") or {}
        return str((tree.get("frame") or {}).get("id") or "")

    def create_isolated_world(self, world_name: str) -> int:
        """Отдельный мир верхнего фрейма: свой контекст JS, общий DOM/timeline.

        Страница его не видит, глобалей в главном мире не появляется.
        """
        frame_id = self.main_frame_id()
        if not frame_id:
            raise CdpError("the tab has no main frame yet")
        got = self.call("Page.createIsolatedWorld",
                        {"frameId": frame_id, "worldName": world_name,
                         "grantUniveralAccess": False})
        ctx = got.get("executionContextId")
        if not isinstance(ctx, int):
            raise CdpError("the browser did not return an isolated world context")
        return ctx

    def evaluate_main(self, expression: str, *, timeout: float = 10.0) -> Any:
        """ACL-2639: a tiny READ-ONLY expression in the page's MAIN world (where its module registry lives), by value.
        Only for values the isolated helper cannot see; the caller passes a fixed expression, never page data."""
        got = self.call("Runtime.evaluate", {"expression": expression, "awaitPromise": False, "returnByValue": True},
                        timeout=timeout + 5.0)
        if got.get("exceptionDetails"):
            return None
        return (got.get("result") or {}).get("value")

    def evaluate_in(self, context_id: int, expression: str, *, timeout: float = 60.0) -> Any:
        """Выполнить JS в отдельном мире (`contextId`); промис дожидается."""
        try:
            got = self.call(
                "Runtime.evaluate",
                {"expression": expression, "awaitPromise": True, "returnByValue": True,
                 "contextId": context_id},
                timeout=timeout + 5.0,
            )
        except CdpTimeout:
            raise
        except CdpError as exc:
            # Отдельный мир исчез (документ сменился) — отдельная ошибка, чтобы
            # ТОЛЬКО не-Meta вызовы (state/probe) можно было повторить в новом
            # мире; Graph-вызов не повторяется никогда (ревью r9-1).
            if _looks_stale(str(exc)):
                raise StaleContextError(str(exc)) from exc
            raise
        if got.get("exceptionDetails"):
            details = got["exceptionDetails"]
            text = (details.get("exception") or {}).get("description") or details.get("text") or ""
            raise PageError(f"page script failed: {str(text).splitlines()[0][:200] if text else ''}")
        return (got.get("result") or {}).get("value")

    def navigate(self, url: str, *, timeout: float = 30.0) -> None:
        if self._first_nav_done:
            self._navigate_body(url, timeout)
            return
        self._first_nav_done = True
        try:
            self._navigate_body(url, timeout)
        except PageError as exc:
            code = proxy_network_error_code(str(exc))
            if not code:
                raise
            self._retry_first_navigation(url, timeout, code)

    def _navigate_body(self, url: str, timeout: float) -> None:
        if self._first_nav_cold:
            self._first_nav_cold = False
            self._navigate_after_cold_start(url, timeout)
            return
        self._navigate_once(url, timeout)

    def _retry_first_navigation(self, url: str, timeout: float, code: str) -> None:
        """ACL-2321: прокси/TLS-сбой на САМОЙ ПЕРВОЙ навигации вкладки.

        Ничего ещё не ушло в Meta (запись возможна только после загрузки страницы),
        поэтому один повтор через `PROXY_NET_RETRY_S` безопасен. Профиль не
        перезапускаем и прокси не трогаем. Задание живо для сторожа тишины:
        пауза режется на куски с `run_telemetry.beat()`. В телеметрию — только код
        ошибки и исход, без адреса прокси.
        """
        from src.fb_api import launch as _launch

        self._pause(self._capped_retry_pause(_launch.PROXY_NET_RETRY_S))
        try:
            self._navigate_once(url, timeout)
        except PageError as again:
            _launch._record({"event": "fb_api_first_nav_proxy_error", "code": code,
                             "retried": True, "outcome": "failed",
                             "retry_code": proxy_network_error_code(str(again)) or "other"})
            if proxy_network_error_code(str(again)):
                raise ProxyNotConnectedError(
                    proxy_not_connected_message(proxy_network_error_code(str(again)))) from None
            raise
        _launch._record({"event": "fb_api_first_nav_proxy_error", "code": code,
                         "retried": True, "outcome": "recovered"})

    @staticmethod
    def _capped_retry_pause(seconds: float) -> float:
        """Пауза не больше остатка бюджета подготовки (warm) минус запас на саму навигацию."""
        try:
            from src.fb_api import warm as _warm

            deadline = _warm._PREPARE_DEADLINE.get()
        except Exception:
            deadline = None
        if deadline is None:
            return seconds
        left = deadline - time.monotonic() - _RETRY_NAV_RESERVE_S
        return max(0.0, min(seconds, left))

    def _pause(self, seconds: float) -> None:
        """Пауза кусками по `_PAUSE_BEAT_S`, между ними задание отмечается живым."""
        left = float(seconds)
        while left > 0:
            step = min(_PAUSE_BEAT_S, left)
            self._sleep(step)
            left -= step
            try:
                from src.fb_ads_rpa import run_telemetry as _rt

                _rt.beat()
            except Exception:
                pass

    def _navigate_once(self, url: str, timeout: float) -> None:
        got = self.call("Page.navigate", {"url": url}, timeout=timeout)
        if got.get("errorText"):
            raise PageError(f"navigation failed: {got['errorText']}")
        self._navigation_url = url

    def _navigate_after_cold_start(self, url: str, timeout: float) -> None:
        """Первая навигация после нашего старта (ACL-2095 п. 5/7).

        MLX включает вход в прокси через несколько секунд после готовности порта
        (B97 22.10: api.ipify.org → ERR_INVALID_AUTH_CREDENTIALS, та же вкладка через
        15 с — загрузилась). Поэтому сначала нейтральная проба (`ACL_PROXY_PROBE_URL`),
        на ошибку входа — один повтор через `PROXY_RETRY_S`; только потом Facebook.
        Второй отказ входа — окончательный. Проба упала иначе (сеть, DNS) — не держим.
        """
        from src.fb_api import launch as _launch

        began = time.monotonic()
        probe = _launch.proxy_probe_url()
        retried = False
        if probe:
            try:
                self._navigate_once(probe, min(timeout, 30.0))
            except CdpTimeout:
                probe = ""                # проба не ответила в срок — не решает, идём дальше
            except PageError as exc:
                if not _launch.is_proxy_auth_error(str(exc)):
                    probe = ""            # проба не про вход в прокси — не решает
                else:
                    retried = True
                    # ACL-2792: вместо одного сна PROXY_RETRY_S — короткие повторные пробы
                    # на тот же нейтральный хост в рамках того же общего бюджета.
                    waited = 0.0
                    while True:
                        step = min(_launch.PROXY_PROBE_POLL_S, _launch.PROXY_RETRY_S - waited)
                        self._sleep(step)
                        waited += step
                        try:
                            self._navigate_once(probe, min(timeout, 30.0))
                            break
                        except CdpTimeout:
                            probe = ""
                            break
                        except PageError as again:
                            if not _launch.is_proxy_auth_error(str(again)):
                                probe = ""
                                break
                            if waited >= _launch.PROXY_RETRY_S:
                                _launch._record({"event": "fb_api_proxy_probe", "ok": False, "retried": True,
                                                 "took_s": round(time.monotonic() - began, 1)})
                                raise
        if probe:
            _launch._record({"event": "fb_api_proxy_probe", "ok": True, "retried": retried,
                             "took_s": round(time.monotonic() - began, 1)})
        try:
            self._navigate_once(url, timeout)
        except PageError as exc:
            # Пробы не было (выключена/не решила) — тот же один повтор на самой первой навигации.
            if retried or not _launch.is_proxy_auth_error(str(exc)) or probe:
                raise
            self._sleep(_launch.PROXY_RETRY_S)
            self._navigate_once(url, timeout)

    def reload(self, *, timeout: float = 30.0) -> None:
        if self.light is not None:
            # ACL-2344: a reload would only drop the token; recovery is a fresh capture tab
            raise CdpError("the light work tab is never reloaded")
        self.call("Page.reload", {"ignoreCache": False}, timeout=timeout)

    def close_target(self, target_id: str) -> bool:
        """Закрыть ЧУЖУЮ нашу прежнюю вкладку (осталась от прошлого запуска дешборда).

        Только если в браузере есть другие вкладки (наша живая — одна из них);
        единственную не закрываем. Любая ошибка — False, ничего не ломаем.
        """
        if self.closed or not target_id or target_id == self.target_id:
            return False
        try:
            infos = (self._cdp.call("Target.getTargets", timeout=CALL_S) or {}).get("targetInfos") or []
            pages = [t for t in infos if t.get("type") == "page" and not t.get("subtype")]
            if len(pages) < 2 or not any(t.get("targetId") == target_id for t in pages):
                return False
            self._cdp.call("Target.closeTarget", {"targetId": target_id}, timeout=CALL_S)
            return True
        except Exception:
            return False

    # -- ACL-2549: leave the tab open
    def leave_open(self) -> None:
        """Stop driving this tab but do NOT close it: the buyer solves a checkpoint / login there.

        Marks the tab closed for us, drops it from `_LIVE` (no focus emulation or helper from now on),
        closes our CDP socket. `Target.closeTarget` is never sent; nothing is clicked, typed or navigated.
        """
        if self.closed:
            return
        self.closed = True
        PageTab._LIVE.discard(self.target_id)
        self._safe_cdp_close()

    # -- закрытие
    def close(self, *, verify: bool = False) -> None:
        """Закрыть СВОЮ вкладку. Сокет не ответил — через HTTP отладочного порта.

        Последнюю вкладку браузера не закрываем (Chrome и профиль ушли бы).
        Ctrl-C во время закрытия не отменяет попытку: ловим `KeyboardInterrupt`,
        пробуем HTTP-путь и только потом поднимаем прерывание.
        """
        if self.closed:
            return
        self.closed = True
        PageTab._LIVE.discard(self.target_id)
        try:
            ok = self._close_over_socket()
        except KeyboardInterrupt:
            try:
                self._close_over_http()
            finally:
                self._safe_cdp_close()
            raise
        except Exception:
            ok = False
        if ok and verify:
            # ACL-2637 (`verify`): the close is CHECKED - the browser must no longer list this tab as a page.
            ok = self._gone_over_socket()
        if not ok:
            try:
                self._close_over_http()
                ok = self._gone_over_http() if verify else True
            except Exception:
                ok = False
        self.close_ok = ok if verify else None
        self._safe_cdp_close()

    #: ACL-2637: result of `close()` - True: the tab is gone (or, as the last tab, shows about:blank);
    #: False: it may still be open; None: not checked (closed without `verify`, or not closed yet).
    close_ok: bool | None = None
    #: How long `close()` waits for the browser to drop the closed tab from its list.
    CLOSE_CHECK_S = 3.0

    def _gone_over_socket(self) -> bool:
        deadline = time.monotonic() + self.CLOSE_CHECK_S
        while True:
            try:
                infos = (self._cdp.call("Target.getTargets", timeout=CALL_S) or {}).get("targetInfos") or []
            except Exception:
                return False
            mine = [t for t in infos if t.get("targetId") == self.target_id and t.get("type") == "page"]
            pages = [t for t in infos if t.get("type") == "page" and not t.get("subtype")]
            if not mine or (len(pages) == 1 and str(mine[0].get("url") or "") == "about:blank"):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)

    def _gone_over_http(self) -> bool:
        host, port = self._http_host_port()
        if not port:
            return False
        targets = self._http(host, port, "/json/list")
        if not isinstance(targets, list):
            return False
        pages = [t for t in targets if t.get("type") == "page"]
        mine = [t for t in pages if t.get("id") == self.target_id]
        # the last tab is not closed but sent to about:blank (see `_close_over_socket`): that is a success too
        return not mine or (len(pages) == 1 and str(mine[0].get("url") or "") == "about:blank")

    def _close_over_socket(self) -> bool:
        """True — наша вкладка закрыта или (единственная) уведена на about:blank."""
        infos = (self._cdp.call("Target.getTargets", timeout=CALL_S) or {}).get("targetInfos") or []
        pages = [t for t in infos if t.get("type") == "page" and not t.get("subtype")]
        if len(pages) > 1 or not any(t.get("targetId") == self.target_id for t in pages):
            self._cdp.call("Target.closeTarget", {"targetId": self.target_id}, timeout=CALL_S)
        else:
            # Единственная вкладка: уводим её на пустую страницу, браузер живёт.
            self._cdp.call("Page.navigate", {"url": "about:blank"},
                           session_id=self.session_id, timeout=CALL_S)
        return True

    def _close_over_http(self) -> None:
        """Запасной путь: `/json/list` + `/json/close/<id>` на порту отладки.

        Только наша цель и только если вкладок больше одной — последнюю не трогаем.
        """
        host, port = self._http_host_port()
        if not port:
            return
        targets = self._http(host, port, "/json/list")
        if not isinstance(targets, list):
            return
        pages = [t for t in targets if t.get("type") == "page"]
        mine = [t for t in pages if t.get("id") == self.target_id]
        if mine and len(pages) > 1:
            self._http(host, port, f"/json/close/{self.target_id}")

    def _http_host_port(self) -> tuple[str, int]:
        url = self._cdp_url if "://" in (self._cdp_url or "") else f"http://{self._cdp_url}"
        parts = urllib.parse.urlsplit(url)
        return parts.hostname or "127.0.0.1", int(parts.port or 0)

    @staticmethod
    def _http(host: str, port: int, path: str, *, timeout: float = CALL_S) -> Any:
        # Без системного прокси: порт отладки — это 127.0.0.1 профиля.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(f"http://{host}:{port}{path}")
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        try:
            return json.loads(body)
        except ValueError:
            return body

    def _safe_cdp_close(self) -> None:
        try:
            self._cdp.close()
        except Exception:
            pass
