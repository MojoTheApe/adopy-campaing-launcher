"""Graph API только на чтение — поверх `fetch()` во вкладке профиля.

Транспорт — `token_capture.InPageGraph`: запрос уходит с IP, отпечатком и
куками профиля, токен из вкладки не выходит.

Политика (решение владельца, ACL-1756):
- ни опроса, ни таймеров — вызов только по явному запросу; между вызовами
  пауза не меньше `min_interval_s`; `max_calls` — потолок только там, где его
  задали явно (`None` — без потолка: чтения аккаунтов и публикация, ACL-2668);
- 190 (и 102) — токен умер: ОДИН раз переснять во вкладке и повторить; снова
  190 — стоп «logged out / checkpoint»; 190 с подкодом checkpoint (459, 464) —
  стоп сразу, без перезагрузки;
- сбой сети при вызове — стоп, без повтора;
- 4/17/32/613/80000–80014 — лимит: не повторяем, стоп с подсказкой, сколько
  ждать (`estimated_time_to_regain_access`);
- 368 — блок по правилам: стоп сразу, никогда не повторяем;
- страница ушла на checkpoint/логин — стоп;
- заголовки `x-business-use-case-usage` / `x-ad-account-usage` /
  `x-app-usage`: от `SLOW_PCT` паузы втрое длиннее, от `STOP_PCT` — стоп
  до следующего вызова.

После любого стопа клиент больше не делает вызовов: решает человек.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
from typing import Any, Callable

from src.fb_api.telemetry import scrub

TOKEN_CODES = {102, 190}
RATE_CODES = {4, 17, 32, 613} | set(range(80000, 80015))
POLICY_CODES = {368}
#: Meta временно заблокировала действие (1404078, 2859015) или запретила аккаунту рекламу
#: (1404163): каталог ошибок помечает их неповторяемыми, значит продолжать прогон нельзя (ACL-1805).
BLOCK_CODES = {1404078, 2859015, 1404163}
#: Подкоды 190, при которых сессия стоит на checkpoint: перезагрузка Ads
#: Manager не поможет, только лишний заход в кабинет — стоп сразу (ревью O3).
CHECKPOINT_SUBCODES = {459, 464}
#: ACL-3135: 368 with this subcode is a restriction of one Facebook Page, not a block of the account.
PAGE_RESTRICTED_SUBCODE = 1404155
#: ACL-2595: Meta's "Please authenticate your account" (code 31 / subcode 3858385): the ad account is under a
#: security check and cannot create or change ads until it is confirmed in Ads Manager. Not a step refusal:
#: it stops the account like a checkpoint (every further write is one more signal to Meta).
AUTH_REQUIRED = (31, 3858385)

#: ACL-2301: сетевой сбой ЧТЕНИЯ повторяется на каждом вызове отдельно: 3 попытки с паузами 5/10/20 с.
NETWORK_BACKOFF_S = (5.0, 10.0, 20.0)
#: Пауза режется на куски, между которыми задание подаёт признак жизни (сторож тишины, ACL-2278).
BACKOFF_SLICE_S = 5.0
#: Предохранитель на всю сессию: не расходуется одним редким сбоем, но не даёт крутиться бесконечно.
NETWORK_RETRIES_PER_SESSION = 30
SLOW_PCT = 50.0
STOP_PCT = 80.0

_ACT_RE = re.compile(r"^(?:act_)?(\d{5,})$")
_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

#: Что показывает таблица Ads Manager по умолчанию: всё, кроме архива и удалённого.
SHOWN_STATES = ["ACTIVE", "PAUSED", "PENDING_REVIEW", "DISAPPROVED", "PREAPPROVED",
                "PENDING_BILLING_INFO", "CAMPAIGN_PAUSED", "ADSET_PAUSED", "IN_PROCESS",
                "WITH_ISSUES"]


class GraphError(RuntimeError):
    """Graph вернул ошибку, после которой можно продолжать (не стоп)."""

    def __init__(self, message: str, *, code: int | None = None, subcode: int | None = None,
                 status: int | None = None, details: dict | None = None):
        super().__init__(scrub(message))
        self.code = code
        self.subcode = subcode
        self.status = status
        self.details = details or {}


def error_details(gerr: dict, reply: dict) -> dict:
    """Что Meta сказала об ошибке, плюс куда и как мы ходили — для разбора.

    Значения вычищаются сразу при сборке (ревью r5): `.details` уходит дальше
    как есть, и номера кабинетов, бизнесов и токены там не нужны.
    """
    out: dict[str, Any] = {}
    for key in ("type", "error_subcode", "fbtrace_id", "is_transient",
                "error_user_title", "error_user_msg"):
        value = gerr.get(key)
        if value not in (None, ""):
            out[key] = scrub(str(value)[:600 if key == "error_user_msg" else 200])
    # ACL-1891: при неверном смещении загрузки Meta может назвать нужное - только цифры.
    data = gerr.get("error_data")
    if isinstance(data, dict):
        for key in ("start_offset", "end_offset"):
            value = str(data.get(key) or "")
            if value.isdigit() and len(value) <= 13:
                out[key] = value
    endpoint = reply.get("endpoint")
    if isinstance(endpoint, dict):
        for key in ("host", "version", "credentials"):
            if endpoint.get(key):
                out[key] = scrub(str(endpoint[key])[:80])
    if reply.get("status") is not None:
        out["http_status"] = str(reply.get("status"))
    return out


def _with_details(text: str, details: dict) -> str:
    if not details:
        return text
    return text + " [" + ", ".join(f"{k}={v}" for k, v in details.items()) + "]"


def _read_context(path: str, params: dict | None) -> dict[str, str]:
    """Only finite local categories may leave the request as diagnostics.

    Do not parse URLs, decode paths or copy parameters: malformed/unknown input
    stays unknown, rather than allowing a request value to become error text.
    """
    context = {"method": "GET", "operation": "unknown"}
    if not isinstance(path, str) or len(path) > 128:
        return context
    if path == "/search":
        context["operation"] = "search"
        search_type = params.get("type") if isinstance(params, dict) else None
        if isinstance(search_type, str) and search_type in {"adgeolocation", "adlocale", "adinterest"}:
            context["search_type"] = search_type
    elif path == "/me/adaccounts":
        context["operation"] = "adaccounts"
    elif path == "/me/accounts":
        context["operation"] = "profile_pages"
    elif match := re.fullmatch(r"/act_[0-9]{1,32}/(campaigns|promote_pages|adspixels|insights|targetingsearch)", path):
        context["operation"] = match.group(1)
    elif re.fullmatch(r"/[0-9]{1,32}/leadgen_forms", path):
        context["operation"] = "leadgen_forms"
    return context


#: ACL-3106: the only hosts whose pages can be a Facebook lock (checkpoint, two-step, hacked-protection). A settings
#: host such as accountscenter.facebook.com or the link shim l.facebook.com never is. The page script gets the same
#: list (`token_capture.helper_source`), so Python and the page read one table.
LOCK_HOSTS = ("facebook.com", "www.facebook.com", "web.facebook.com", "m.facebook.com", "mbasic.facebook.com",
              "mobile.facebook.com", "touch.facebook.com", "d.facebook.com", "business.facebook.com",
              "adsmanager.facebook.com", "secure.facebook.com", "free.facebook.com", "0.facebook.com",
              "x.facebook.com", "iphone.facebook.com")
#: ACL-3106: the locale hosts (ru-ru., es-la., de-de., ...) serve the whole www site, so they are lock hosts too.
LOCK_LOCALE_HOST_RE = r"^[a-z]{2}-[a-z]{2}\.facebook\.com$"


def is_lock_host(host: str) -> bool:
    """ACL-3106: can a page on this host be a Facebook lock? Settings hosts (accountscenter.) and the link shims
    (l., lm.) never are. The page script runs the same list and pattern."""
    low = str(host or "").lower().rstrip(".")
    return low in LOCK_HOSTS or re.match(LOCK_LOCALE_HOST_RE, low) is not None
#: ACL-3106: first path segments that are a lock page (the whole first segment, never a substring).
LOCK_FIRST_SEGMENTS = ("checkpoint", "two_step_verification", "two_factor")


def _legacy_stop_kind(path: str) -> str:
    """The reading of builds before ACL-3106 (substring rules), kept verbatim only to name in telemetry an address
    that used to be read as a lock (`profile_lock_ignored`). Never decides a stop."""
    low = str(path or "").lower()
    if low.startswith(("/login", "/recover")):
        return "login"
    if re.search(r"/hacked-protection/details(/|$)", low):
        return ""
    if low == "/checkpoint" or low.startswith("/checkpoint/") or "two_step" in low or "two_factor" in low or "/hacked-protection" in low:
        return "checkpoint"
    return ""


def classify_stop_url(path: str, host: str = "") -> str:
    """ACL-2091: one reading of a Facebook page address: `login`, `checkpoint` or "" (nothing special).

    ACL-3106: `checkpoint` is a lock page only by its FIRST path segment (/checkpoint, /two_step_verification,
    /two_factor, /hacked-protection except its /details notice page, ACL-3068) and only on a `LOCK_HOSTS` host when
    `host` is given. A settings or verification page that merely mentions two_factor is not a lock.
    `login` keeps its path rule on every host: a logged-out page is a logout wherever it is.
    Used by the tab look, the warm path, the timeout probe and the owned-tab check; the page script in
    `token_capture` runs the same rules (pinned by a Node parity test).
    """
    low = str(path or "").lower()
    if low.startswith(("/login", "/recover")):
        return "login"
    if host and not is_lock_host(host):
        return ""
    segs = [s for s in low.split("/") if s]
    first = segs[0] if segs else ""
    if first in LOCK_FIRST_SEGMENTS:
        return "checkpoint"
    if first == "hacked-protection" and (segs[1] if len(segs) > 1 else "") != "details":
        return "checkpoint"
    return ""


def _safe_part(text: str) -> str:
    out = re.sub(r"[^a-z0-9._-]+", "-", text)
    return re.sub(r"[0-9]+", "N", out).strip("-")


def stop_signal(url: str = "", *, host: str = "", path: str = "") -> str:
    """ACL-3106: the address a stop was seen on, safe for the error text, the hold file, telemetry and Sentry.

    Host plus at most 3 path segments, lower-case, percent-decoded once, digit runs -> `N`, other characters -> `-`;
    no scheme, user, query or fragment; at most 80 characters. Empty when there is no address.
    """
    if url:
        try:
            parts = urllib.parse.urlsplit(str(url))
            host, path = parts.hostname or "", parts.path
        except ValueError:
            return ""
        if not host:
            return ""
    path = re.split(r"[?#]", str(path or ""), maxsplit=1)[0]
    try:
        path = urllib.parse.unquote(path)
    except Exception:  # noqa: BLE001 - an undecodable path keeps its raw form (then sanitized)
        pass
    host = _safe_part(str(host or "").lower())
    segs = [_safe_part(s) for s in path.lower().split("/")]
    segs = [s for s in segs if s][:3]
    if not host and not segs:
        return ""
    text = host + "/" + "/".join(segs) if host else "/" + "/".join(segs)
    return text.rstrip("/")[:80]


def graph_signal(code: Any, sub: Any) -> str:
    """ACL-3106: the signal of a stop decided by a Graph answer: `Graph <code>/<subcode>` (empty without a code)."""
    if code is None:
        return ""
    return f"Graph {code}/{sub}" if sub is not None else f"Graph {code}"


def page_state_stop(state: dict | None) -> "GraphStop | None":
    """ACL-3106: the stop of a page state from the page script: `Checkpoint` / `LoggedOut(page_seen=True)` named by
    the page it was seen on (`stop_signal` of its host and path; a bare state gives no signal), else None.
    One builder for the Graph client, the cold Publish open and the cold read."""
    state = state or {}
    kind = state.get("kind")
    if kind not in ("checkpoint", "login"):
        return None
    sig = stop_signal(host=str(state.get("host") or ""), path=str(state.get("path") or ""))
    if kind == "checkpoint":
        return Checkpoint("the profile is on a Facebook checkpoint", signal=sig)
    return LoggedOut("the profile is logged out of Facebook", page_seen=True, signal=sig)


class GraphStop(RuntimeError):
    """Остановка: дальше этот клиент не зовёт Graph вовсе."""

    kind = "stopped"

    def __init__(self, message: str, *, code: int | None = None, subcode: int | None = None,
                 retry_after_s: float | None = None, signal: str = ""):
        super().__init__(scrub(message))
        self.code = code
        self.subcode = subcode
        self.retry_after_s = retry_after_s
        #: ACL-3106: what the stop was seen on (`stop_signal` of the page, or "Graph <code>/<subcode>"); never raw.
        self.signal = scrub(str(signal or ""))[:80]


class LoggedOut(GraphStop):
    """The session is gone. `page_seen` is True only when the browser showed the login page (ACL-2091):
    a token-only logout (Graph 190, page still on Ads Manager) heals by itself and is never a hold."""

    kind = "logged_out"

    def __init__(self, message: str, *, page_seen: bool = False, **kw: Any):
        super().__init__(message, **kw)
        self.page_seen = bool(page_seen)


class Checkpoint(GraphStop):
    kind = "checkpoint"


class AuthRequired(Checkpoint):
    """ACL-2595: Meta asks to authenticate this ad account (31/3858385). A checkpoint-kind stop (persisted hold,
    no retry, nothing more is written); the class only lets the texts say what to do."""


class RateLimited(GraphStop):
    kind = "rate_limited"


class CallBudget(RateLimited):
    """Свой потолок вызовов на одно чтение исчерпан (ACL-1760).

    Meta ничего не говорила: это не её лимит, охлаждения профиля нет. Наследует
    `RateLimited`, чтобы прежние `except RateLimited` продолжали ловить стоп.
    """

    kind = "call_budget"


class PolicyBlocked(GraphStop):
    kind = "policy_block"


def keeps_tab_open(stop: Any) -> bool:
    """ACL-2549: a stop whose tab must be LEFT open for the buyer: checkpoint, login page (page evidence only;
    a token-only logout heals itself) and policy block. A frozen tab is never kept."""
    if isinstance(stop, LoggedOut):
        return bool(stop.page_seen)
    return isinstance(stop, (Checkpoint, PolicyBlocked))


class PageFailed(GraphStop):
    kind = "page_failed"


class NotSent(PageFailed):
    """ACL-2639: a write refused BEFORE sending (the Python policy or the page helper): nothing reached Meta."""


class PageUnresponsive(GraphStop):
    """Вкладка Ads Manager перестала отвечать (ACL-1761): не логин и не checkpoint.

    Охлаждение профиля 10 минут, повторов нет.
    """

    kind = "page_unresponsive"


class FormPhotoRefused(RuntimeError):
    """ACL-2533: the form-background upload was refused BEFORE anything was sent (policy, no session values, no file).

    Not a `GraphStop`: nothing is wrong with the profile or the page, so the client is not stopped and the profile
    gets no cooldown. The text is for the person.
    """

    def __init__(self, message: str, *, code: str = ""):
        super().__init__(scrub(message))
        self.code = code


class WriteUnknown(RuntimeError):
    """Запись ушла (или могла уйти), а ответа нет (ACL-1761).

    Не повторяется никогда. Пока вызывающий не сверит чтением (`reconciled`),
    клиент не делает НИ ОДНОЙ новой записи; чтения разрешены — ими и сверяют.
    """

    def __init__(self, message: str, *, path: str = "", reason: str = "", code: int | None = None,
                 subcode: int | None = None, status: int | None = None, details: dict | None = None):
        super().__init__(scrub(message))
        self.path = path
        #: ACL-2392: what Meta said, so a deterministic rejection (see `REJECTION_SUBCODES`) can be told from "unknown".
        self.code = code
        self.subcode = subcode
        self.status = status
        self.details = details or {}
        #: ACL-2301: `network`/`network_timeout` - ответа не было, запись могла и не дойти;
        #: ACL-2338: `cdp_timeout` - то же для вызова в странице; `context_stale`/`page_closed` - причина,
        #: но не повод для повтора;
        #: пусто - Meta ответила чем-то неясным (5xx, код 1/2, не-JSON): её запись повторять нельзя.
        self.reason = reason


class RuploadLost(RuntimeError):
    """ACL-2639: a request to the resumable service was sent (or may have been) and no answer came back.

    Not a Graph write: nothing is "unreconciled". The caller reads the offset (GET) and continues from it.
    """

    def __init__(self, message: str, *, reason: str = ""):
        super().__init__(scrub(message))
        self.reason = reason


class WritesBlocked(RuntimeError):
    """Новая запись не отправлена: у прошлой результат неизвестен и не сверен (ревью M4).

    Отдельно от `WriteUnknown`: эта запись к Meta точно НЕ уходила, сверять её
    нечего, и снимать флаг прошлой записи нельзя.
    """

    def __init__(self, path: str = ""):
        super().__init__(scrub("an earlier write has an unknown result and was not reconciled; "
                               "no further writes until it is"))
        self.path = path


#: Ответы Graph, после которых неизвестно, создан ли объект: «неизвестная
#: ошибка», «сервис временно недоступен», 5xx.
UNKNOWN_RESULT_CODES = {1, 2}
#: ACL-2392: подкоды, с которыми Meta отказывает детерминированно, хотя ответ выглядит как «неизвестная ошибка»
#: (код 1 / http 500): после сверки чтением, что ничего не записано, это отказ, а не неизвестный результат.
REJECTION_SUBCODES = frozenset({1870226})
#: ACL-2575: Meta's definite refusal of an uploaded file (1487411 FileTypeNotSupported, HTTP 500, is_transient=False):
#: a refusal of that file, never "the write result is unknown".
FILE_REFUSAL_SUBCODES = frozenset({1487411})
#: ACL-2814: подкоды, с которыми Meta отвечает определённым отказом при любом пути записи (1784033: пиксель, который
#: продвигает объявление, больше недоступен; HTTP 500, is_transient=False). Отказ, а не «результат неизвестен».
DEFINITE_REFUSAL_SUBCODES = frozenset({1784033})
#: Отказы помощника страницы ДО отправки: к Meta ничего не ушло.
#: ACL-2338: `reason` of a `call_unknown` reply that is carried into `WriteUnknown.reason`.
_UNKNOWN_REASONS = {"cdp_timeout", "context_stale", "page_closed"}
_NOT_SENT = {"write_refused", "read_only", "no_file", "bad_option", "no_fetch", "retired",
             "bad_path", "forbidden_param", "no_session", "no_worker"}


AUTH_REQUIRED_TITLE = "please authenticate your account"


def is_definite_refusal(subcode: int | None, details: dict, text_rule: bool = True) -> bool:
    """ACL-2814: Meta's definite refusal, even with HTTP 500: `is_transient=False` together with Meta's own text
    (error_user_title / error_user_msg), or a known refusal subcode that is not marked transient."""
    if str(details.get("is_transient", "")).lower() != "false" or subcode in FILE_REFUSAL_SUBCODES:
        return False  # a file refusal off the image upload path keeps its ACL-2575 behaviour
    return bool((text_rule and (details.get("error_user_title") or details.get("error_user_msg")))
                or subcode in DEFINITE_REFUSAL_SUBCODES)


def is_auth_required(code: int | None, subcode: int | None = None, title: str = "") -> bool:
    """31/3858385, or code 31 with Meta's title "Please authenticate your account" (the subcode may be absent)."""
    if (code, subcode) == AUTH_REQUIRED:
        return True
    return code == AUTH_REQUIRED[0] and str(title or "").strip().lower() == AUTH_REQUIRED_TITLE


def classify(code: int | None, subcode: int | None = None) -> str:
    if code in TOKEN_CODES:
        return "token"
    if code in RATE_CODES:
        return "rate_limit"
    if subcode == PAGE_RESTRICTED_SUBCODE:
        return "other"  # a definite refusal of this Page: no account stop, no hold, no resend
    if code in POLICY_CODES or code in BLOCK_CODES or subcode in BLOCK_CODES:
        return "policy"
    return "other"


def normalize_act(act_id: str) -> str:
    m = _ACT_RE.match((act_id or "").strip())
    if not m:
        raise ValueError("ad account id must look like act_<digits>")
    return f"act_{m.group(1)}"


def _as_json(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def usage_from_headers(headers: dict | None) -> dict:
    """Самый нагруженный лимит из заголовков и сколько ждать (сек).

    Номера бизнесов (ключи `x-business-use-case-usage`) наружу не идут.
    """
    headers = {str(k).lower(): v for k, v in (headers or {}).items()}
    pcts: list[float] = []
    wait_min = 0.0

    app = _as_json(headers.get("x-app-usage"))
    if isinstance(app, dict):
        pcts += [float(app.get(k) or 0) for k in ("call_count", "total_cputime", "total_time")]

    acc = _as_json(headers.get("x-ad-account-usage"))
    if isinstance(acc, dict):
        pcts.append(float(acc.get("acc_id_util_pct") or 0))

    buc = _as_json(headers.get("x-business-use-case-usage"))
    if isinstance(buc, dict):
        for items in buc.values():
            for item in items if isinstance(items, list) else [items]:
                if not isinstance(item, dict):
                    continue
                pcts += [float(item.get(k) or 0) for k in ("call_count", "total_cputime", "total_time")]
                wait_min = max(wait_min, float(item.get("estimated_time_to_regain_access") or 0))

    return {"max_pct": max(pcts) if pcts else None, "wait_s": wait_min * 60.0,
            "seen": bool(pcts)}


class GraphClient:
    """Чтения Graph API для пилота. Одна вкладка — один клиент."""

    def __init__(self, transport: Any, *, min_interval_s: float = 2.0, max_calls: int | None = 40,
                 reacquire_timeout_s: float = 60.0, allow_writes: bool = False,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 authorize: Callable[[], None] | None = None):
        self.transport = transport
        self._authorize = authorize
        setter = getattr(transport, "set_dispatch_guard", None)
        if callable(setter):
            setter(authorize)
        self.min_interval_s = float(min_interval_s)
        self.max_calls = None if max_calls is None else int(max_calls)
        self.reacquire_timeout_s = reacquire_timeout_s
        self._sleep = sleep
        self._clock = clock
        self._last_call: float | None = None
        self._slow = False
        self._reacquired = False
        self.calls = 0
        #: Пути, чей список не влез в лимит страниц (ACL-1760).
        self.truncated: list[str] = []
        self.stopped: GraphStop | None = None
        self.last_usage: dict = {}
        #: Видел ли клиент хоть раз заголовки лимитов (CORS может их прятать).
        self.usage_headers_seen = False
        #: ACL-1761: запись разрешена только явно (создатель кампаний).
        self.allow_writes = bool(allow_writes)
        #: Путь записи с неизвестным результатом; пока не `None`, записей нет.
        self.unreconciled: str | None = None
        self.writes = 0
        #: ACL-2301: сколько сетевых повторов чтения было за сессию (потолок-предохранитель).
        self.network_retries = 0

    @property
    def requires_current_authorization(self) -> bool:
        return self._authorize is not None

    def _authorize_dispatch(self) -> None:
        if self._authorize is not None:
            try:
                self._authorize()
            except GraphStop as exc:
                raise self._stop(exc) from exc.__cause__

    def reset_budget(self, max_calls: int | None) -> None:
        """Новый потолок вызовов (на одну кампанию); `None` — без потолка (ACL-2668).

        Снимается только стоп по СВОЕМУ потолку (`CallBudget`, Meta молчала):
        он не должен кончать следующие кампании задания (ревью, minor 5).
        Стопы Meta (190/368/лимит/checkpoint) остаются.
        """
        self.max_calls = None if max_calls is None else int(max_calls)
        self.calls = 0
        if type(self.stopped) is CallBudget:
            self.stopped = None

    def reconciled(self, path: str) -> bool:
        """Сверка чтением нашла объект ИМЕННО этой записи — снять её флаг.

        Флаг другой записи не трогается (ревью M4). True — снят.
        """
        if self.unreconciled is not None and self.unreconciled == path:
            self.unreconciled = None
            return True
        return False

    # -- служебное
    def _budget_spent(self) -> bool:
        """Свой потолок исчерпан. Без потолка (`max_calls is None`) — никогда (ACL-2668)."""
        return self.max_calls is not None and self.calls >= self.max_calls

    def _stop(self, exc: GraphStop) -> GraphStop:
        self.stopped = exc
        return exc

    def release_optional_stop(self, exc: GraphStop) -> bool:
        """ACL-2639: lift the stop of a request that never reached Meta - only `NotSent` (refused by the Python
        policy or the page helper before sending; used for the resumable upload service requests), and only when it
        is the current stop. Login, checkpoint, limits, the budget, policy blocks stay stops. True - lifted. An older
        stop is never lifted here."""
        if self.stopped is exc and isinstance(exc, NotSent):
            self.stopped = None
            return True
        return False

    def optional_write_ok(self) -> bool:
        """ACL-2639: an optional write may be made now: no stop, no unreconciled write, a call left in the budget."""
        return (self.stopped is None and self.unreconciled is None and self.allow_writes
                and not self._budget_spent())

    def resume_after_unsent(self, exc: GraphStop) -> bool:
        """ACL-2000: снять стоп, поставленный отказом ДО отправки (`no_file`: файл не лёг в страницу).

        К Meta ничего не ушло, поэтому тот же кусок можно отправить снова. Любой другой стоп
        (логин, checkpoint, лимит) снимать нельзя - возвращает False.
        """
        if self.stopped is exc and isinstance(exc, PageFailed) and "(no_file" in str(exc):
            self.stopped = None
            return True
        return False

    def _pace(self) -> None:
        if self._last_call is None:
            return
        interval = self.min_interval_s * (3 if self._slow else 1)
        wait = self._last_call + interval - self._clock()
        if wait > 0:
            self._sleep(wait)

    def _check_page(self) -> dict:
        try:
            state = self.transport.state() or {}
        except GraphStop as exc:
            # Транспорт сам распознал причину зависания вкладки (логин/checkpoint/молчит).
            raise self._stop(exc) from exc
        stop = page_state_stop(state)
        if stop is not None:
            raise self._stop(stop)
        return state

    # -- повтор чтения (ACL-2301)
    @staticmethod
    def _note_retry(path: str, attempt: int, error: str, wait_s: float) -> None:
        """Строка `graph_retry` в телеметрии: какой вид пути, какая попытка, какая ошибка."""
        try:
            from src.fb_ads_rpa import run_telemetry

            kind = re.sub(r"\d+", "<id>", str(path).split("?")[0])[:80]
            run_telemetry.record("graph_retry", None, diag={
                "path_kind": scrub(kind), "attempt": attempt, "error": error, "wait_s": wait_s})
        except Exception:  # noqa: BLE001 - телеметрия не должна ломать вызов
            pass

    def _backoff(self, seconds: float) -> None:
        """Пауза между повторами кусками: задание подаёт признак жизни, сторож тишины молчит."""
        left = float(seconds)
        while left > 0:
            self._beat()
            step = min(BACKOFF_SLICE_S, left)
            self._sleep(step)
            left -= step
        self._beat()

    @staticmethod
    def _beat() -> None:
        try:
            from src.fb_ads_rpa import run_telemetry

            run_telemetry.beat()
        except Exception:  # noqa: BLE001
            pass

    # -- один вызов
    def get(self, path: str, params: dict | None = None, *, _net_attempt: int = 0) -> dict:
        if self.stopped is not None:
            raise self.stopped
        if self._budget_spent():
            raise self._stop(CallBudget(f"call budget of {self.max_calls} reached"))
        self._pace()
        self.calls += 1
        self._last_call = self._clock()
        try:
            self._authorize_dispatch()
            reply = self.transport.request("GET", path, params or {})
        except GraphStop as exc:
            raise self._stop(exc) from exc
        self._last_call = self._clock()

        err = reply.get("error")
        if isinstance(err, str):
            if err == "no_token":
                self._check_page()
                return self._token_dead(path, params, None, None)
            if err in {"network", "network_timeout"}:
                # ACL-2301: чтение безопасно повторить; бюджет повторов - на КАЖДЫЙ вызов, а не один на сессию.
                state = self._check_page()
                if (state.get("kind") == "ads_manager" and state.get("has_token") is True
                        and _net_attempt < len(NETWORK_BACKOFF_S)
                        and self.network_retries < NETWORK_RETRIES_PER_SESSION):
                    wait = NETWORK_BACKOFF_S[_net_attempt]
                    self.network_retries += 1
                    self._note_retry(path, _net_attempt + 1, err, wait)
                    self._backoff(wait)
                    return self.get(path, params, _net_attempt=_net_attempt + 1)
            raise self._stop(PageFailed(f"the page could not call Graph API ({err})"))

        usage = usage_from_headers(reply.get("headers"))
        self.last_usage = usage
        self.usage_headers_seen = self.usage_headers_seen or bool(usage["seen"])
        body = reply.get("body") if isinstance(reply.get("body"), dict) else {}
        status = reply.get("status")

        gerr = body.get("error") if isinstance(body, dict) else None
        if isinstance(gerr, dict):
            code = _int(gerr.get("code"))
            sub = _int(gerr.get("error_subcode"))
            msg = str(gerr.get("message") or "Graph API error")
            details = error_details(gerr, reply)
            details.update(_read_context(path, params))
            msg = _with_details(msg, details)
            kind = classify(code, sub)
            if is_auth_required(code, sub, str(gerr.get("error_user_title") or "")):
                raise self._stop(AuthRequired(f"Meta asks to authenticate this account ({code}/{sub}): {msg}",
                                              code=code, subcode=sub, signal=graph_signal(code, sub)))
            if kind == "policy":
                raise self._stop(PolicyBlocked(f"Graph API refused ({code}): {msg}", code=code, subcode=sub))
            if kind == "rate_limit":
                raise self._stop(RateLimited(f"Graph API rate limit ({code}): {msg}", code=code,
                                             subcode=sub, retry_after_s=usage["wait_s"] or None))
            if kind == "token":
                if sub in CHECKPOINT_SUBCODES:
                    raise self._stop(Checkpoint(f"the session is on a Facebook checkpoint ({code}/{sub})",
                                                code=code, subcode=sub, signal=graph_signal(code, sub)))
                self._check_page()
                return self._token_dead(path, params, code, sub)
            raise GraphError(f"Graph API error {code}: {msg}", code=code, subcode=sub, status=status,
                             details=details)

        if "non_json" in body:
            # HTML вместо JSON — чаще всего перенаправление на логин/checkpoint.
            self._check_page()
            raise self._stop(PageFailed("Graph API answered with a page instead of JSON"))

        if usage["wait_s"] > 0:
            raise self._stop(RateLimited("Meta asked to wait before the next call",
                                         retry_after_s=usage["wait_s"]))
        pct = usage["max_pct"]
        if pct is not None and pct >= STOP_PCT:
            # Этот ответ отдаём, а следующий вызов уже не делаем.
            self._stop(RateLimited(f"API usage at {pct:.0f}% — stopping before the limit"))
        elif pct is not None and pct >= SLOW_PCT:
            self._slow = True
        return body

    def validate_page(self, act: str, page_id: str, link: str = "") -> dict:
        """One explicit no-creation proof. Unknown or unsupported responses never pass."""
        from src.fb_api.page_validation import params

        params(act, page_id, link)
        validate = getattr(self.transport, "validate_page", None)
        if not callable(validate):
            raise GraphError("Safe account-bound Page validation is unavailable")
        if self.stopped is not None:
            raise self.stopped
        if self.unreconciled is not None:
            raise WritesBlocked(self.unreconciled)
        if self._budget_spent():
            raise self._stop(CallBudget(f"call budget of {self.max_calls} reached"))
        self._pace()
        self.calls += 1
        self._last_call = self._clock()
        try:
            self._authorize_dispatch()
            reply = validate(act, page_id, link)
        except GraphStop as exc:
            raise self._stop(exc)
        except ValueError as exc:
            raise GraphError(f"Page validation refused before sending: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - no retry and no creation on unknown validation
            raise GraphError("Meta did not confirm Page validation") from exc
        self._last_call = self._clock()
        if not isinstance(reply, dict) or reply.get("error"):
            raise GraphError("Meta did not confirm Page validation")
        usage = usage_from_headers(reply.get("headers"))
        self.last_usage = usage
        self.usage_headers_seen = self.usage_headers_seen or bool(usage["seen"])
        body, status = reply.get("body"), reply.get("status")
        gerr = body.get("error") if isinstance(body, dict) else None
        if isinstance(gerr, dict):
            code, sub = _int(gerr.get("code")), _int(gerr.get("error_subcode"))
            msg = str(gerr.get("message") or "Page validation refused")
            kind = classify(code, sub)
            if is_auth_required(code, sub, str(gerr.get("error_user_title") or "")):
                raise self._stop(AuthRequired(f"Meta asks to authenticate this account ({code}/{sub}): {msg}",
                                              code=code, subcode=sub, signal=graph_signal(code, sub)))
            if kind == "policy":
                raise self._stop(PolicyBlocked(msg, code=code, subcode=sub))
            if kind == "rate_limit":
                raise self._stop(RateLimited(msg, code=code, subcode=sub))
            if kind == "token":
                if sub in CHECKPOINT_SUBCODES:
                    raise self._stop(Checkpoint(msg, code=code, subcode=sub, signal=graph_signal(code, sub)))
                raise self._stop(LoggedOut(msg, code=code, subcode=sub, signal=graph_signal(code, sub)))
            raise GraphError(msg, code=code, subcode=sub, status=status)
        if (not isinstance(status, int) or not 200 <= status < 300
                or not isinstance(body, dict) or body.get("success") is not True or "id" in body or "error" in body):
            raise GraphError("Meta did not explicitly confirm no-creation Page validation")
        pct = usage["max_pct"]
        if usage["wait_s"] > 0 or pct is not None and pct >= STOP_PCT:
            raise self._stop(RateLimited("Meta usage limit reached during Page validation",
                                         retry_after_s=usage["wait_s"] or None))
        if pct is not None and pct >= SLOW_PCT:
            self._slow = True
        return body

    # -- одна запись (ACL-1761)
    def post(self, path: str, params: dict | None = None, *, files: dict | None = None,
             filename: str = "", on_ad: bool = False, children_active: bool = False,
             form_page: str = "", progress: Callable[[float], None] | None = None,
             cancelled: Callable[[], bool] | None = None) -> dict:
        """POST ровно один раз. Никаких повторов, пересъёмки токена и т.п.

        - отказ до отправки (политика, нет токена) — стоп, к Meta ничего не ушло;
        - сбой после отправки, 5xx, код 1/2, не-JSON — `WriteUnknown`: сверить чтением;
        - 190/368/лимит/checkpoint — стоп, как у чтений, но без повтора;
        - прочая ошибка Graph — `GraphError`: Meta отказала, объекта нет.
        """
        if not self.allow_writes:
            raise ValueError("read-only client: writes are not enabled")
        if self.stopped is not None:
            raise self.stopped
        if self.unreconciled is not None:
            raise WritesBlocked(self.unreconciled)
        if self._budget_spent():
            raise self._stop(CallBudget(f"call budget of {self.max_calls} reached"))
        self._pace()
        self.calls += 1
        self.writes += 1
        self._last_call = self._clock()
        try:
            # `on_ad` (ACL-1775) передаём, только когда он есть: прежние транспорты его не знают.
            extra = {"on_ad": True} if on_ad else {}
            # ACL-2114: ACTIVE у набора/объявления под подтверждённой PAUSED кампанией; иначе ключа нет.
            if children_active:
                extra["children_active"] = True
            # ACL-1776: создание формы Страницы - своя цепочка политики, Страница плана.
            if form_page:
                extra["form_page"] = str(form_page)
            # ACL-1899: прогресс и Stop нужны только записи с файлом; прежние транспорты их не знают.
            if files and progress is not None:
                extra["progress"] = progress
            if files and cancelled is not None:
                extra["cancelled"] = cancelled
            self._authorize_dispatch()
            reply = self.transport.write(path, params or {}, files=files, filename=filename, **extra)
        except ValueError as exc:
            # Политика Python: ничего не отправлено.
            raise self._stop(NotSent(f"write refused before sending: {exc}")) from exc
        except GraphStop as exc:
            # Вкладка не отвечала ДО отправки (мир готовится до самого POST).
            raise self._stop(exc) from exc
        self._last_call = self._clock()

        err = reply.get("error") if isinstance(reply, dict) else "bad_reply"
        if isinstance(err, str):
            if err in _NOT_SENT:
                why = reply.get("why") if isinstance(reply, dict) else ""
                raise self._stop(NotSent(f"the page refused the write ({err}{': ' + str(why) if why else ''})"))
            if err == "no_token":
                self._check_page()
                raise self._stop(LoggedOut("no session token in the page; the write was not sent"))
            self.unreconciled = path
            why_unknown = ""
            if err in {"network", "network_timeout"}:
                why_unknown = err
            elif err == "call_unknown" and isinstance(reply, dict) and reply.get("reason") in _UNKNOWN_REASONS:
                why_unknown = str(reply["reason"])
            raise WriteUnknown(f"the write result is unknown ({why_unknown or err})", path=path,
                               reason=why_unknown)

        body = reply.get("body") if isinstance(reply.get("body"), dict) else {}
        status = reply.get("status")
        gerr = body.get("error") if isinstance(body, dict) else None
        if isinstance(gerr, dict):
            code = _int(gerr.get("code"))
            sub = _int(gerr.get("error_subcode"))
            details = error_details(gerr, reply)
            msg = _with_details(str(gerr.get("message") or "Graph API error"), details)
            kind = classify(code, sub)
            if is_auth_required(code, sub, str(gerr.get("error_user_title") or "")):
                raise self._stop(AuthRequired(f"Meta asks to authenticate this account ({code}/{sub}): {msg}",
                                              code=code, subcode=sub, signal=graph_signal(code, sub)))
            if kind == "policy":
                raise self._stop(PolicyBlocked(f"Graph API refused ({code}): {msg}", code=code, subcode=sub))
            if kind == "rate_limit":
                raise self._stop(RateLimited(f"Graph API rate limit ({code}): {msg}", code=code, subcode=sub))
            if kind == "token":
                if sub in CHECKPOINT_SUBCODES:
                    raise self._stop(Checkpoint(f"the session is on a Facebook checkpoint ({code}/{sub})",
                                                code=code, subcode=sub, signal=graph_signal(code, sub)))
                self._check_page()
                raise self._stop(LoggedOut("the session token is no longer valid; the write was not retried",
                                           code=code, subcode=sub, signal=graph_signal(code, sub)))
            if (sub in FILE_REFUSAL_SUBCODES and str(details.get("is_transient", "")).lower() == "false"
                    and path.endswith("/adimages")):
                raise GraphError(f"Graph API error {code}: {msg}", code=code, subcode=sub, status=status,
                                 details=details)
            if code in UNKNOWN_RESULT_CODES or (isinstance(status, int) and status >= 500):
                # the text rule is only for 5xx answers; Graph codes 1/2 keep unknown/readback behaviour
                if is_definite_refusal(sub, details, text_rule=(isinstance(status, int) and status >= 500
                                                                and code not in UNKNOWN_RESULT_CODES)):
                    # ACL-2814: Meta said no, in so many words: nothing was written, so no readback and no resend.
                    raise GraphError(f"Graph API error {code}: {msg}", code=code, subcode=sub, status=status,
                                     details=details)
                self.unreconciled = path
                raise WriteUnknown(f"Graph API error {code} — the write result is unknown: {msg}", path=path,
                                   code=code, subcode=sub, status=status if isinstance(status, int) else None,
                                   details=details)
            raise GraphError(f"Graph API error {code}: {msg}", code=code, subcode=sub, status=status,
                             details=details)
        if "non_json" in body or (isinstance(status, int) and status >= 500):
            # Запись могла дойти до Meta: метку ставим ДО любой проверки страницы,
            # которая теперь может сама кинуть стоп (вкладка молчит, ACL-1761 B1).
            self.unreconciled = path
            self._check_page_after_write(path)
            raise WriteUnknown("Graph API did not answer the write with JSON; the result is unknown", path=path,
                               status=status if isinstance(status, int) else None)
        return body

    def upload_service_ready(self) -> tuple[bool, str]:
        """ACL-2639: does the page that sends the video bytes know the resumable service and its session token?
        Local: no Meta call, not counted. A transport without the check answers (False, ...): no service."""
        check = getattr(self.transport, "upload_service_ready", None)
        if not callable(check):
            return False, "upload service not supported here"
        return check()

    def refresh_upload_service(self) -> bool:
        """ACL-2639: read the upload service address and session token again (local, no Meta call). True if the
        page has them afterwards; a transport without the hook answers False."""
        hook = getattr(self.transport, "refresh_upload_service", None)
        if not callable(hook):
            return False
        try:
            return bool(hook())
        except GraphStop:
            raise
        except Exception:  # noqa: BLE001 - a refresh that fails changes nothing
            return False

    def rupload(self, method: str, path: str, *, headers: dict | None = None, chunk: Any = None,
                progress: Callable[[float], None] | None = None,
                cancelled: Callable[[], bool] | None = None, host_kind: str | None = None) -> dict:
        """ACL-2639: ONE request to the resumable service of Ads Manager (GET the offset / POST one served segment).

        Not a Graph call: it is NOT counted in the call budget (the budget is Graph's) and never touches the
        write-reconciliation flag. Returns {status, body}. Refused before sending (policy, page) - stop like a write;
        no answer after sending - `RuploadLost` (the caller asks the offset and continues, never from zero).
        """
        if self.stopped is not None:
            raise self.stopped
        self._pace()
        self._last_call = self._clock()
        extra: dict[str, Any] = {}
        if host_kind:
            extra["host_kind"] = host_kind
        if chunk is not None and progress is not None:
            extra["progress"] = progress
        if chunk is not None and cancelled is not None:
            extra["cancelled"] = cancelled
        try:
            self._authorize_dispatch()
            reply = self.transport.rupload(method, path, headers=headers, chunk=chunk, **extra)
        except ValueError as exc:
            raise self._stop(NotSent(f"write refused before sending: {exc}")) from exc
        except GraphStop as exc:
            raise self._stop(exc) from exc
        self._last_call = self._clock()
        err = reply.get("error") if isinstance(reply, dict) else "bad_reply"
        if isinstance(err, str):
            if err in _NOT_SENT:
                why = reply.get("why") if isinstance(reply, dict) else ""
                raise self._stop(NotSent(f"the page refused the write ({err}{': ' + str(why) if why else ''})"))
            if err == "no_token":
                self._check_page()
                raise self._stop(LoggedOut("no session token in the page; the request was not sent"))
            raise RuploadLost(f"no answer from the upload service ({err})",
                              reason="stream_rejected" if reply.get("stream_rejected") is True else err)
        status = reply.get("status")
        body = reply.get("body") if isinstance(reply.get("body"), dict) else {}
        if not isinstance(status, int):
            raise RuploadLost("the upload service gave no status", reason="bad_reply")
        # The helper names the host it used: anything but the generic or a regional rupload host is a stop.
        from src.fb_api import write_policy as _wp

        host = (reply.get("endpoint") or {}).get("host") if isinstance(reply.get("endpoint"), dict) else None
        if host and not _wp.rupload_host_ok(host):
            raise self._stop(PageFailed("the upload service answered from an unexpected host; stopped"))
        out = {"status": status, "body": body}
        if reply.get("host_kind") in ("generic", "regional"):
            out["host_kind"] = reply["host_kind"]
        return out

    def probe_worker(self) -> tuple[bool, str]:
        """ACL-2629: can the page's Web Worker be fed the file bytes (CSP, interception, hash)? Local: no Meta call,
        not counted in the budget. A transport without the worker path answers (False, "not supported")."""
        probe = getattr(self.transport, "probe_worker", None)
        if not callable(probe):
            return False, "not supported by this transport"
        return probe()

    #: ACL-2533: the address of the form-background upload (a web-session request, not a Graph path).
    FORM_PHOTO_PATH = "/ads/leadgen/upload/photo/"

    def _leave_light_tab(self) -> None:
        """ACL-2593: the upload needs the Ads Manager page (fb_dtsg / LSD), which a light work tab never has.

        A light transport hands the lease over to an Ads Manager tab first (`leave_light`, set by the lease
        owner) and the Page pinned for the writes is pinned again there. Nothing has been sent yet, so the
        upload that follows is the only one. No hook or a failed switch: refused before sending.
        """
        old = self.transport
        if getattr(old, "light", False) is not True:
            return
        hook = getattr(old, "leave_light", None)
        if not callable(hook):
            raise FormPhotoRefused("The work tab runs in the light mode and cannot upload the background "
                                   "picture; nothing was sent.", code="light_tab")
        try:
            new = hook()
            page = getattr(old, "write_page", None)
            if new is None or getattr(new, "light", False) is True:
                raise RuntimeError("no Ads Manager tab")
            if page:
                new.pin_page(page)
        except GraphStop:
            raise
        except Exception as exc:  # noqa: BLE001 - nothing was sent: a plain refusal
            raise FormPhotoRefused("The work tab could not be switched to Ads Manager for the background "
                                   f"upload; nothing was sent ({type(exc).__name__}).", code="light_switch") from exc
        self._authorize_dispatch()
        setter = getattr(new, "set_dispatch_guard", None)
        if callable(setter):
            setter(self._authorize)
        self.transport = new
        self._carry_upload_context(old, new)

    @staticmethod
    def _carry_upload_context(old: Any, new: Any) -> None:
        """ACL-2637: the separate upload tab does not depend on the work tab - it moves to the new transport, so the
        videos still go up from it (the new Ads Manager tab is controlled by a service worker). A transport that
        cannot take it gets it closed (and the upload path then fails closed, `no_file`)."""
        if getattr(old, "_upload_graph", None) is None:
            return
        adopt = getattr(new, "adopt_upload_context", None)
        try:
            if callable(adopt):
                adopt(old)
                return
        except Exception:  # noqa: BLE001 - fall through: close it
            pass
        close = getattr(old, "close_upload_context", None)
        if callable(close):
            close()

    def upload_form_photo(self, page_id: str, data: bytes, *, mime: str) -> dict:
        """ACL-2533: ONE upload of a lead form background as the pinned Page. Returns `{photo_id, width, height}`.

        Not a Graph write: the transport sends the same request Ads Manager sends, from the profile's own
        tab. It counts as one call of the budget and is never repeated. Meta's refusal is `GraphError` with
        Meta's text; a failure after sending is `WriteUnknown` (an orphan photo is harmless and is not read back).
        """
        if not callable(getattr(self.transport, "upload_form_photo", None)):
            raise ValueError("this transport cannot upload a form background")
        if self.stopped is not None:
            raise self.stopped
        self._leave_light_tab()          # ACL-2593: before anything is counted or sent
        if self._budget_spent():
            raise self._stop(CallBudget(f"call budget of {self.max_calls} reached"))
        self._pace()
        self.calls += 1
        self.writes += 1
        self._last_call = self._clock()
        try:
            self._authorize_dispatch()
            reply = self.transport.upload_form_photo(page_id, data, mime=mime)
        except ValueError as exc:
            raise FormPhotoRefused(f"The upload was refused before sending: {exc}", code="refused") from exc
        except GraphStop as exc:
            raise self._stop(exc) from exc
        self._last_call = self._clock()
        err = reply.get("error") if isinstance(reply, dict) else "bad_reply"
        if isinstance(err, str):
            if err == "no_session":
                raise FormPhotoRefused("Ads Manager did not show the session values the upload needs, so nothing "
                                       "was sent. Reload Ads Manager in the profile and press Upload again.",
                                       code="no_session")
            if err in _NOT_SENT:
                why = reply.get("why") if isinstance(reply, dict) else ""
                raise FormPhotoRefused(f"The page refused the upload before sending ({err}{': ' + str(why) if why else ''}); "
                                       "nothing was sent.", code=err)
            if err == "no_token":
                self._check_page()
                raise self._stop(LoggedOut("no session in the page; the upload was not sent"))
            if err == "upload_refused":
                raise GraphError("Meta refused the background image: "
                                 + scrub(str(reply.get("text") or "no reason given"))[:300],
                                 status=reply.get("status") if isinstance(reply.get("status"), int) else None)
            raise WriteUnknown(f"the upload result is unknown ({err})", path=self.FORM_PHOTO_PATH,
                               reason=str(reply.get("reason") or err) if isinstance(reply, dict) else err)
        if reply.get("ok") is not True or not re.fullmatch(r"[0-9]{1,25}", str(reply.get("photo_id") or "")):
            raise WriteUnknown("the upload reply had no photo id", path=self.FORM_PHOTO_PATH)
        def _num(v: Any) -> int:
            return int(v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
        return {"photo_id": str(reply["photo_id"]), "width": _num(reply.get("width")), "height": _num(reply.get("height"))}

    def _check_page_after_write(self, path: str) -> None:
        """Проверка страницы после записи с неизвестным результатом.

        Стоп страницы не превращает запись в «не отправлена»: остаётся
        `unreconciled`, наружу — `WriteUnknown` (сверка чтением и отчёт
        «проверьте Ads Manager»), а клиент остановлен честным текстом.
        """
        try:
            self._check_page()
        except GraphStop as exc:
            stop = type(exc)(f"the page stopped ({exc.kind}) after a write whose result is unknown; "
                             "check Ads Manager before publishing again")
            # ACL-3106: the rebuilt stop keeps its Graph code, what it was seen on and whether the login page was seen.
            stop.code, stop.subcode = getattr(exc, "code", None), getattr(exc, "subcode", None)
            stop.retry_after_s = getattr(exc, "retry_after_s", None)
            stop.signal = getattr(exc, "signal", "") or ""
            if hasattr(exc, "page_seen"):
                stop.page_seen = bool(getattr(exc, "page_seen", False))
            self.stopped = stop
            raise WriteUnknown(str(stop), path=path) from exc

    def _token_dead(self, path: str, params: dict | None, code: int | None, sub: int | None) -> dict:
        if self._reacquired:
            raise self._stop(LoggedOut("the session token is no longer valid (logged out or checkpoint)",
                                       code=code, subcode=sub, signal=graph_signal(code, sub)))
        self._reacquired = True
        state = self.transport.reacquire(timeout=self.reacquire_timeout_s) or {}
        # ACL-3106: the page it ended on names the stop; without one, the Graph answer does.
        sig = (stop_signal(host=str(state.get("host") or ""), path=str(state.get("path") or ""))
               or graph_signal(code, sub))
        if state.get("kind") == "checkpoint":
            raise self._stop(Checkpoint("the profile is on a Facebook checkpoint", code=code, subcode=sub,
                                        signal=sig))
        if state.get("kind") == "login" or not state.get("has_token"):
            raise self._stop(LoggedOut("could not get a fresh session token (logged out or checkpoint)",
                                       code=code, subcode=sub, signal=sig))
        return self.get(path, params)

    # -- постраничное чтение
    def get_all(self, path: str, params: dict | None = None, *, max_pages: int = 5) -> list[dict]:
        rows: list[dict] = []
        query = dict(params or {})
        for page in range(max_pages):
            body = self.get(path, query)
            rows += [r for r in (body.get("data") or []) if isinstance(r, dict)]
            paging = body.get("paging") or {}
            after = (paging.get("cursors") or {}).get("after")
            if not paging.get("next"):
                break  # следующей страницы нет — список полный
            if not after or self.stopped is not None or page == max_pages - 1:
                # Следующая страница есть, но взять её нельзя (лимит страниц, остановка
                # по usage или нет курсора): вызывающий должен сказать «неполно» (ACL-1760).
                level = (params or {}).get("level")
                self.truncated.append(path + (f"?level={level}" if level else ""))
                break
            query = {**query, "after": after}
        return rows

    # -- чтения пилота
    def ad_accounts(self) -> list[dict]:
        return self.get_all("/me/adaccounts", {
            "fields": "account_id,name,account_status,currency,timezone_name",
            "limit": 50,
        }, max_pages=3)

    def campaigns(self, act_id: str) -> list[dict]:
        return self.get_all(f"/{normalize_act(act_id)}/campaigns", {
            "fields": "name,status,effective_status,objective",
            "limit": 100,
        }, max_pages=5)

    def insights(self, act_id: str, date_preset: str) -> dict:
        if date_preset not in {"yesterday", "last_7d"}:
            raise ValueError("date_preset must be yesterday or last_7d")
        rows = self.get_all(f"/{normalize_act(act_id)}/insights", {
            "level": "account",
            "date_preset": date_preset,
            "fields": "spend,impressions,clicks,actions,account_currency",
        }, max_pages=1)
        return rows[0] if rows else {}


    # -- чтения дешборда (ACL-1760)
    def account(self, act_id: str) -> dict:
        """Сам кабинет: состояние, причина отключения, валюта."""
        return self.get(f"/{normalize_act(act_id)}", {
            "fields": "account_id,name,account_status,disable_reason,currency,timezone_offset_hours_utc,timezone_name,min_daily_budget",
        })

    def insights_range(self, act_id: str, date_from: str, date_to: str, *, level: str = "account",
                       breakdowns: str = "", fields: str = "spend,account_currency",
                       max_pages: int = 1) -> list[dict]:
        """Insights за период экрана, `date_from`…`date_to` включительно."""
        if level not in {"account", "campaign", "adset", "ad"}:
            raise ValueError("level must be account, campaign, adset or ad")
        if not (_DAY_RE.fullmatch(date_from or "") and _DAY_RE.fullmatch(date_to or "")):
            raise ValueError("dates must look like YYYY-MM-DD")
        params: dict[str, Any] = {
            "level": level,
            "time_range": {"since": date_from, "until": date_to},
            "fields": fields,
            "limit": 500,
        }
        if breakdowns:
            if breakdowns != "country":
                raise ValueError("only the country breakdown is allowed")
            params["breakdowns"] = breakdowns
        return self.get_all(f"/{normalize_act(act_id)}/insights", params, max_pages=max_pages)

    def ads(self, act_id: str, *, max_pages: int = 5) -> list[dict]:
        return self.get_all(f"/{normalize_act(act_id)}/ads", {
            "fields": "name,status,effective_status,campaign_id",
            "effective_status": SHOWN_STATES,
            "limit": 200,
        }, max_pages=max_pages)

    def shown_campaigns(self, act_id: str, *, max_pages: int = 5) -> list[dict]:
        return self.get_all(f"/{normalize_act(act_id)}/campaigns", {
            "fields": "name,status,effective_status",
            "effective_status": SHOWN_STATES,
            "limit": 200,
        }, max_pages=max_pages)


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
