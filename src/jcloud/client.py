"""Поиск лендингов в JCloudFront по MCP (Streamable HTTP), только чтение (ACL-2852).

На десктопе используется настроенный локальный MCP или ACL Hub. Для локального режима:
токен читается из окружения машины (`JCLOUD_MCP_TOKEN`, его кладёт `load_env`) и
уходит только в заголовок `Authorization` запроса к MCP. В ответы, сообщения об
ошибках и логи он не попадает: любое сообщение проходит через `_redact`.

Что вводит человек, определяется по виду строки:
  https://…   -> kind=url
  /путь       -> kind=path
  Variant     -> код из статистики (1_ar_fm), уходит как набрано с kind=variant:
                 JCloudFront сам проверяет точный путь, затем код внутри адреса.
Выдача всегда сгруппирована по конфигурации (ACL-1872): одна карточка на уникальную
конфигурацию, `count` — сколько лендингов в группе; выбирается представитель группы.
Полный URL сначала превращается в лендинг (kind=url), затем берутся варианты его
шаблона по `source_landing_id` на всех доменах.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import os
import re
import threading
from typing import Any

PAGE_SIZE = 20
TIMEOUT_S = 25.0
#: Поля карточки, которые отдаём в браузер. Полный ответ MCP наружу не уходит.
ITEM_FIELDS = ("id", "title", "url", "domain", "path", "template", "language", "status", "page_type")
#: Карточка группы: поля представителя + число лендингов и id конфигурации.
GROUP_FIELDS = ITEM_FIELDS + ("count", "configuration_id")

_MESSAGES = {
    "workspace_denied": "Check the selected buyer and prepare the assigned account in Builder.",
    "hub_session": "Sign in to ACM again or ask the administrator to check your access.",
    "hub_setup": "JCloudFront search is not enabled on ACM Hub yet.",
    "hub_unavailable": "ACM Hub could not reach the JCloudFront catalog. Try again later.",
    "not_configured": "JCloudFront is not connected on this machine (no MCP address or token).",
    "unavailable": "JCloudFront client is not installed (package mcp).",
    "unreachable": "JCloudFront is not reachable. On the test setup, check that the SSH tunnel is open.",
    "unauthorized": "JCloudFront refused the token. Ask the administrator for a new one.",
    "timeout": "JCloudFront did not answer in time. Try again.",
    "invalid_query": "This does not look like a landing URL, a /path or a landing name.",
    "query_too_broad": "Too many landings match. Narrow the search (add the domain or a longer name).",
    "snapshot_changed": "The catalog changed while you were paging. Search again from the first page.",
    "failed": "JCloudFront returned an error. Try again.",
}


def _paused(result: Any) -> dict | None:
    """ACL-3655: ответ о паузе с оставшимися секундами; без известной паузы — None (сообщение прежнее)."""
    err = result.get("error") if isinstance(result, dict) else None
    if not isinstance(err, dict) or err.get("paused") is not True:
        return None
    seconds = err.get("retry_after_seconds")
    if type(seconds) is not int or seconds < 1:
        return None
    unit = "second" if seconds == 1 else "seconds"
    return _error("paused", f"JCloudFront search is paused. Try again in {seconds} {unit}.",
                  retry_after_seconds=seconds)


def classify_query(text: str) -> tuple[str, str]:
    """(kind, query): kind is url | path | name."""
    q = (text or "").strip()
    if re.match(r"^https?://", q, re.I):
        return "url", q
    if q.startswith("/"):
        return "path", q
    return "name", q


def _web_config() -> dict:
    """Only the gateway-owned shared file selects the Web catalog transport."""
    from dotenv import dotenv_values

    path = (os.environ.get("ACL_SHARED_ENV") or "").strip()
    if not path:
        raise OSError("Web shared catalog configuration is unavailable")
    try:
        # dotenv_values(path=...) silently treats a missing file as an empty
        # config; open it explicitly to distinguish that from an empty file.
        with open(path, encoding="utf-8-sig") as stream:
            return dict(dotenv_values(stream=stream, interpolate=False))
    except (OSError, UnicodeError, ValueError):
        raise OSError("Web shared catalog configuration is unavailable") from None


def _settings() -> tuple[str, str]:
    from src.web import web_child

    try:
        values = _web_config() if web_child.is_web_child() else os.environ
    except OSError:
        return "", ""
    if web_child.is_web_child() and (values.get("JCLOUD_WEB_USE_HUB") or "").strip() not in ("", "0", "1"):
        return "", ""
    url = (values.get("JCLOUD_MCP_URL") or "").strip()
    token = (values.get("JCLOUD_MCP_TOKEN") or "").strip()
    if web_child.is_web_child():
        from config.token_vault import decode_env_value, VaultError
        from urllib.parse import urlsplit

        try:
            parts = urlsplit(url)
            supported = parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1"))
            if not supported or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
                return "", ""
            token = decode_env_value(token)
        except (ValueError, VaultError):
            return "", ""
    return url, token


def configured() -> bool:
    url, token = _settings()
    return bool(url and token) if _local_mode() else bool(_hub_key())


def _redact(text: str) -> str:
    token = _settings()[1]
    return text.replace(token, "***") if token and text else text


def _error(code: str, message: str | None = None, **extra: Any) -> dict:
    return {"ok": False, "state": "failed", "code": code,
            "message": _redact(message or _MESSAGES.get(code, _MESSAGES["failed"])), **extra}


def _leaves(exc: BaseException):
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            yield from _leaves(sub)
    else:
        yield exc


def _classify_exception(exc: BaseException) -> str:
    import httpx

    if isinstance(exc, _HubError):
        return str(exc)
    for leaf in _leaves(exc):
        if isinstance(leaf, httpx.HTTPStatusError) and leaf.response.status_code in (401, 403):
            return "unauthorized"
        if isinstance(leaf, (httpx.TimeoutException, asyncio.TimeoutError)):
            return "timeout"
        if isinstance(leaf, (httpx.TransportError, OSError)):
            return "unreachable"
    return "failed"


#: Сколько сессия MCP живёт без вызовов. Дольше не держим: сервер мог её закрыть.
IDLE_S = 120.0
#: Потолки на открытие (рукопожатие) и закрытие сессии; вызов ограничен TIMEOUT_S + 5.
OPEN_S = TIMEOUT_S
CLOSE_S = 5.0
#: Сколько вызывающий ждёт ответ фонового потока; после этого поток считается зависшим и заменяется.
CALL_WAIT_S = TIMEOUT_S * 2 + 10


@contextlib.asynccontextmanager
async def _open_session(url: str, token: str):
    """Одно соединение с MCP: исходит из httpx, нужен только заголовок Authorization."""
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, timeout=TIMEOUT_S) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


async def _invoke(session, tool: str, args: dict) -> dict:
    response = await session.call_tool(tool, args)
    data = getattr(response, "structuredContent", None)
    if getattr(response, "isError", False) or not isinstance(data, dict):
        raise RuntimeError("JCloudFront returned an invalid response")
    return data


def _finish(fut: concurrent.futures.Future, *, result=None, exc: BaseException | None = None) -> None:
    """Ответ вызывающему; вызывающий мог уже уйти по таймауту, тогда это не ошибка."""
    if fut.done():
        return
    if exc is not None:
        fut.set_exception(exc)
    else:
        fut.set_result(result)


class _Worker:
    """Фоновый поток держит одну открытую сессию MCP и обслуживает вызовы по очереди (ACL-2881).

    Сессию открывает и закрывает одна и та же задача: так требует anyio. Устаревшая сессия
    переоткрывается, вызов повторяется один раз; после IDLE_S простоя или смены адреса/токена
    следующий вызов открывает новую. Открытие, рукопожатие и закрытие ограничены по времени;
    если поток всё равно завис, вызывающий по таймауту бросает его и следующий вызов запускает
    новый поток со свежей очередью.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue | None = None
        self._thread: threading.Thread | None = None

    def _ensure(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue]:
        with self._lock:
            if not (self._thread and self._thread.is_alive() and self._loop):
                ready = threading.Event()
                box: dict = {}

                def run() -> None:
                    loop = asyncio.new_event_loop()
                    queue: asyncio.Queue = asyncio.Queue()
                    box["pair"] = (loop, queue)
                    ready.set()
                    try:
                        loop.run_until_complete(self._serve(queue))
                    finally:
                        loop.close()

                self._thread = threading.Thread(target=run, name="jcloud-mcp", daemon=True)
                self._thread.start()
                ready.wait(5)
                self._loop, self._queue = box["pair"]
            return self._loop, self._queue

    @staticmethod
    async def _serve(queue: asyncio.Queue) -> None:
        pending = None  # (tool, args, future, retries, settings)
        while True:
            if pending is None:
                pending = await queue.get()
                if pending is None:
                    return
            settings = pending[4]
            opened = False
            stack = contextlib.AsyncExitStack()
            try:
                async with asyncio.timeout(OPEN_S):
                    session = await stack.enter_async_context(_open_session(*settings))
                opened = True
                while True:
                    if pending is None:
                        try:
                            pending = await asyncio.wait_for(queue.get(), IDLE_S)
                        except asyncio.TimeoutError:
                            break  # простой: закрываем, следующий вызов откроет заново
                        if pending is None:
                            return
                    tool, args, fut, retries, wanted = pending
                    if wanted != settings:
                        break  # адрес или токен сменились: переоткрываем, вызов не теряем
                    try:
                        data = await asyncio.wait_for(_invoke(session, tool, args), TIMEOUT_S + 5)
                    except Exception as exc:  # noqa: BLE001
                        if retries < 1:
                            pending = (tool, args, fut, retries + 1, wanted)  # устаревшая сессия
                        else:
                            _finish(fut, exc=exc)
                            pending = None
                        break
                    _finish(fut, result=data)
                    pending = None
            except Exception as exc:  # noqa: BLE001 — не открылось соединение или рукопожатие
                # Сбой уже начатой сессии не трогает вызов: он повторится или уже завершён.
                if pending is not None and not opened:
                    _finish(pending[2], exc=exc)
                    pending = None
            finally:
                try:
                    async with asyncio.timeout(CLOSE_S):
                        await stack.aclose()
                except BaseException as exc:  # noqa: BLE001 — зависшее/упавшее закрытие не должно держать поток
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise

    def call(self, tool: str, args: dict, settings: tuple[str, str] | None = None) -> dict:
        loop, queue = self._ensure()
        fut: concurrent.futures.Future = concurrent.futures.Future()
        loop.call_soon_threadsafe(queue.put_nowait, (tool, args, fut, 0, settings if settings is not None else _settings()))
        try:
            return fut.result(timeout=CALL_WAIT_S)
        except concurrent.futures.TimeoutError:
            self._abandon(loop, queue)
            raise

    def _abandon(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue) -> None:
        """Поток завис: следующий вызов получит новый; старый уйдёт, если когда-нибудь отвиснет."""
        with self._lock:
            if self._queue is queue:
                self._thread = self._loop = self._queue = None
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(queue.put_nowait, None)

    def stop(self) -> None:
        with self._lock:
            thread, loop, queue = self._thread, self._loop, self._queue
            self._thread = self._loop = self._queue = None
        if thread and thread.is_alive() and loop and queue:
            loop.call_soon_threadsafe(queue.put_nowait, None)
            thread.join(5)


_worker = _Worker()


def _local_mode() -> bool:
    if os.environ.get("ACL_WEB_USER", "").strip():
        try:
            config = _web_config()
        except OSError:
            return True  # Config failure must not choose a different provider.
        mode = (config.get("JCLOUD_WEB_USE_HUB") or "").strip()
        if mode:
            return mode != "1"
        # Existing server-local configuration remains explicit; otherwise use
        # the established authenticated Hub catalog route.
        return bool(config.get("JCLOUD_MCP_URL") or config.get("JCLOUD_MCP_TOKEN"))
    mode = os.environ.get("JCLOUD_LOCAL_MCP")
    if mode in ("0", "1"):
        return mode == "1"
    # An existing installation keeps its configured transport until explicitly switched.
    return all(_settings())


def _hub_key() -> str:
    from src.web import user_accounts, web_child

    key = user_accounts.load_key()
    if web_child.is_web_child() and user_accounts._email_of(key) != web_child.web_user():
        return ""
    return key


def account_access(account: str) -> str | None:
    result = account_snapshot(account)
    return result if isinstance(result, str) else None


def account_snapshot(account: str):
    """Resolve Web scope from a fresh named-user Hub response, never the local map."""
    from src.web import web_child, user_accounts

    if not web_child.is_web_child():
        return None
    key = _hub_key()
    if not key or not account:
        return "hub_session"

    import httpx

    from src.web import landing_workspace, operational_auth
    try:
        from src.web import builder_access
        shared = builder_access.landing_row(account)
        if shared:
            return shared["_delegated_grant"]
        delegated = landing_workspace.delegated_rows()
        if delegated is not None:
            matches = [row for row in delegated[1] if row.get("account_name") == account]
            if len(matches) != 1:
                return "workspace_denied"
            return landing_workspace.check_projection(matches[0]) or "workspace_denied"
    except operational_auth.Denied as exc:
        return "hub_unavailable" if exc.status == 503 else "workspace_denied"
    url = user_accounts.hub_url() + "/v1/my-accounts"
    if not url.startswith("https://"):
        return "hub_unavailable"
    try:
        response = httpx.get(url, headers={"Authorization": "Bearer " + key}, timeout=TIMEOUT_S, follow_redirects=False)
        if response.status_code in (401, 403):
            return "hub_session"
        if response.status_code != 200:
            return "hub_unavailable"
        rows = response.json()["accounts"]
        if not isinstance(rows, list):
            return "hub_unavailable"
    except (httpx.RequestError, ValueError, KeyError, TypeError):
        return "hub_unavailable"
    matches = [row for row in rows if isinstance(row, dict)
               and row.get("user_email") == web_child.web_user()
               and row.get("account_name") == account and not row.get("removed_at")]
    return None if len(matches) == 1 else "hub_session"


class _HubError(Exception):
    pass


def _safe_provider_response(value: Any, secret: str) -> bool:
    """Examine decoded strings (including keys) before response shaping."""
    if isinstance(value, str):
        return secret not in value
    if isinstance(value, dict):
        return all(isinstance(key, str) and secret not in key
                   and _safe_provider_response(item, secret) for key, item in value.items())
    if isinstance(value, list):
        return all(_safe_provider_response(item, secret) for item in value)
    return value is None or type(value) in (bool, int, float)


def _call(tool: str, args: dict) -> dict:
    if _local_mode():
        if not os.environ.get("ACL_WEB_USER", "").strip():
            return _worker.call(tool, args)
        # Bind the actual dispatched credential, including during an owner
        # configuration rotation, and never return it in a provider card.
        settings = _settings()
        if not all(settings):
            raise _HubError("not_configured")
        result = _worker.call(tool, args, settings)
        if not _safe_provider_response(result, settings[1]):
            raise _HubError("failed")
        return result
    key = _hub_key()
    if not key:
        raise _HubError("hub_session")

    import httpx
    from src.web.user_accounts import hub_url

    url = hub_url() + "/v1/jcloud/search"
    if not url.startswith("https://"):
        raise _HubError("hub_unavailable")
    try:
        response = httpx.post(url, headers={"Authorization": "Bearer " + key},
                              json={"tool": tool, "args": args}, timeout=TIMEOUT_S, follow_redirects=False)
    except httpx.RequestError as exc:
        raise _HubError("hub_unavailable") from exc
    if response.status_code in (401, 403):
        raise _HubError("hub_session")
    if response.status_code in (404, 503):
        raise _HubError("hub_setup")
    if response.status_code == 504:
        raise _HubError("timeout")
    if response.status_code != 200:
        raise _HubError("hub_unavailable")
    data = response.json()
    if not isinstance(data, dict):
        raise _HubError("failed")
    return data


def _group(raw: dict) -> dict:
    """Карточка группы: представитель (его и сохраняем как выбранный лендинг) + число и id конфигурации."""
    rep = raw.get("representative") if isinstance(raw.get("representative"), dict) else raw
    card = {k: rep.get(k) for k in ITEM_FIELDS}
    config = raw.get("configuration") if isinstance(raw.get("configuration"), dict) else {}
    card["count"] = raw.get("count") or 1
    card["configuration_id"] = config.get("id")
    return card


def _shape(data: dict, *, searched_as: str, page: int) -> dict:
    if not data.get("ok", True):
        paused = _paused(data)
        if paused:
            return {**paused, "searched_as": searched_as}
        err = data.get("error") if isinstance(data.get("error"), dict) else {}
        code = str(err.get("code") or "failed")
        known = code if code in _MESSAGES else "failed"
        extra = {}
        if err.get("retry_after_seconds"):
            extra["retry_after_seconds"] = err["retry_after_seconds"]
        return _error(known, searched_as=searched_as, **extra)
    if data.get("state") == "pending":
        return {"ok": True, "state": "pending", "searched_as": searched_as,
                "retry_after_seconds": data.get("retry_after_seconds") or 3,
                "stage": data.get("stage"), "page": page}
    items = [_group(i) for i in (data.get("items") or []) if isinstance(i, dict)]
    return {"ok": True, "state": "ready", "searched_as": searched_as, "page": data.get("page") or page,
            "items": items, "total": data.get("total", len(items)),
            "matching_landings": data.get("matching_landings", data.get("total", len(items))),
            "has_more": bool(data.get("has_more")),
            "snapshot_id": data.get("snapshot_id"), "complete": data.get("complete", True) is not False,
            "unclassified_count": data.get("unclassified_count") or 0}


def find_stocks(query: str) -> dict:
    """Подсказки ассета (сток в JCloudFront) по началу названия: [{id, name}]."""
    q = (query or "").strip()
    if len(q) < 2:
        return {"ok": True, "stocks": []}
    if not configured():
        return _error("not_configured" if _local_mode() else "hub_session")
    try:
        data = _call("find_stocks", {"query": q})
    except ImportError:
        return _error("unavailable")
    except Exception as exc:  # noqa: BLE001
        return _error(_classify_exception(exc))
    if data.get('ok') is False:
        return _paused(data) or _error('failed')
    stocks = [{"id": s.get("id"), "name": s.get("name")} for s in (data.get("stocks") or [])
              if isinstance(s, dict) and s.get("id")]
    return {"ok": True, "stocks": stocks[:10], "matches": data.get("matches", len(stocks))}


def search(query: str, *, page: int = 1, snapshot_id: str | None = None, mode: str | None = None,
           stock_id: int | None = None) -> dict:
    """Сгруппированный поиск лендингов (одна карточка на конфигурацию).

    `mode` оставлен для старых вызовов и не нужен: способ поиска определяется видом строки.
    `stock_id` — фильтр по ассету. Без текста поиск идёт только по ассету.
    """
    kind, q = classify_query(query)
    if not q and not stock_id:
        return _error("invalid_query")
    if not configured():
        return _error("not_configured" if _local_mode() else "hub_session")
    page = max(1, int(page or 1))

    def call(args: dict, searched_as: str, *, grouped: bool = True) -> dict:
        args = dict(args)
        if grouped:
            args.update(group_by="configuration", page=page, page_size=PAGE_SIZE)
            if snapshot_id:
                args["snapshot_id"] = snapshot_id
            if stock_id:
                args["stock_ids"] = [int(stock_id)]
        else:
            args.update(page=1, page_size=1)
        try:
            return _shape(_call("search_landing_catalog", args), searched_as=searched_as, page=page)
        except ImportError:
            return _error("unavailable")
        except Exception as exc:  # noqa: BLE001 — любое падение транспорта сводим к понятной причине
            return _error(_classify_exception(exc))

    if not q:
        return call({}, "asset")
    if kind == "url":
        # Сначала сам лендинг, затем варианты его шаблона по всем доменам.
        found = call({"query": q, "kind": "url"}, "url", grouped=False)
        if found.get("state") != "ready" or not found.get("ok"):
            return found
        first_id = (found["items"][0] or {}).get("id") if found["items"] else None
        if not str(first_id or "").isdigit():
            # Адрес не нашёлся или пришёл без id - вариантов шаблона искать не по чему.
            return {**found, "items": [], "total": 0, "matching_landings": 0, "page": page}
        return call({"source_landing_id": int(first_id)}, "url")
    if kind == "path":
        return call({"query": q, "kind": "path"}, "path")
    return call({"query": q, "kind": "variant"}, "variant")
