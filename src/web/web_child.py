"""ACL-3098: ребёнок веб-режима — процесс ACL одного сотрудника за шлюзом.

Включается, только когда шлюз запустил процесс с `ACL_WEB_CHILD_SECRET` в env. Без этой
переменной (обычная установка на машине байера) ничего не регистрируется и дашборд работает
ровно как раньше.

Когда включён:
* все пути, кроме `/health`, требуют `x-acl-gateway`, равный секрету этого запуска (сравнение за
  постоянное время): другой процесс или пользователь на ПК не обратится к порту ребёнка напрямую;
* `x-acl-web-user` (ставит шлюз, ему верим только после секрета) должен совпасть с `ACL_WEB_USER`,
  с которым шлюз запустил процесс: защита от ошибки маршрутизации в шлюзе;
* секрет сразу убирается из окружения, чтобы Playwright, git и помощники Multilogin его не унаследовали.

ACL-3183 (PR2) — после секрета и почты:
* `WEB_REFUSED` — действия над общим ПК или общей установкой (обновление, вход Google с браузером на
  ПК): 409 для всех, админа тоже; обновлять веб-установку — на сервере;
* `ADMIN_ONLY` — настройки машины и команды (пути, лимиты, токены библиотеки и Multilogin, назначения
  аккаунтов): 403, если роль из `x-acl-web-role` не `admin`. Роли верим только после секрета: заголовок
  ставит шлюз по ответу хаба, входящие `x-acl-*` шлюз снимает.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
from pathlib import Path
from typing import Any

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger(__name__)

SECRET_ENV = "ACL_WEB_CHILD_SECRET"
USER_ENV = "ACL_WEB_USER"
SHARED_ENV = "ACL_SHARED_ENV"
GATEWAY_HEADER = b"x-acl-gateway"
USER_HEADER = b"x-acl-web-user"
ROLE_HEADER = b"x-acl-web-role"
OPEN_PATHS = frozenset({"/health"})
ADMIN_ROLE = "admin"
ANY_METHOD = frozenset({"*"})
POST = frozenset({"POST"})
#: Путь → методы. Отказ всем в веб-режиме (409): обновление тянет git/установщик общей установки,
#: вход Google открывает браузер на сервере, где его никто не увидит.
WEB_REFUSED: dict[str, frozenset[str]] = {
    "/acl/update/check": ANY_METHOD,
    "/acl/update/apply": ANY_METHOD,
    "/api/connections/sign-in": ANY_METHOD,
    "/api/connections/sign-out": ANY_METHOD,
}
#: Путь → методы, доступные только роли admin (403 остальным).
ADMIN_ONLY: dict[str, frozenset[str]] = {
    "/api/machine-paths": POST,
    "/api/run-limits": POST,
    "/api/team-library/connect": POST,
    "/api/team-library/disconnect": POST,
    "/multilogin-save-token": POST,
    "/multilogin-signin": POST,
    "/multilogin-logout": POST,
    "/multilogin-slots-repair": POST,
    "/api/user-assign/preview": POST,
    "/api/user-assign/buyer-email": POST,
    "/api/user-assign/send": POST,
    "/api/user-assign/remove": POST,
    # ACL-3173: returning any buyer's hold. (Listing them, GET /api/buyer-holds/all, checks the role
    # itself: this table closes changes only, reading stays open by its rule.)
    "/api/buyer-holds/return-any": POST,
}
LQA_REQUESTS = "/api/limited-qa/requests"

# These legacy Web operations still rely on global/local authority or delayed work without
# a durable named assignment. Keep Desktop callers and the reviewed Web pilot action paths.
UNSCOPED_WEB_PREFIXES = (
    "/api/user-assign/", "/api/lead-assign/", LQA_REQUESTS, "/api/buyer-holds/",
    "/campaign-commands/", "/account-refresh/", "/warm/", "/targeting-resolver/",
    "/api/buyer-groups/", "/account-spend/status-shot/", "/rpa-", "/rules/",
)
UNSCOPED_WEB_EXACT = frozenset({
    "/api/buyer-holds",
    "/account-spend/turn-off", "/account-spend/turn-off-history", "/account-spend/countries",
    "/api/my-buyers/watch", "/api/my-buyers/role", "/api/my-buyers/state",
    "/account-map/available", "/api/available-accounts/hidden", "/api/copy-to-accounts/targets",
    "/publish-jobs/kept/release", "/publish-jobs/kept/close", "/publish-history", "/publish-jobs/slots",
    "/api/connections/publish", "/multilogin-search", "/multilogin-start-direct",
    "/api/page-forms", "/api/page-photos", "/api/form-photo-upload", "/publish-plan", "/publish-plan/cached",
})
UNSCOPED_WEB_MESSAGE = "This operation needs a current named Hub account assignment before it can run in Web mode."

WEB_REFUSED_MESSAGE = "Not available in web mode. The admin updates and signs in on the server itself."
ADMIN_ONLY_MESSAGE = "Only an admin can change this on the shared server."


#: ACL-3521: Google returns the person here with a one-time code in the address.
SIGN_IN_RETURN = "/drive/callback?"


class _HideSignInCode(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(str(a).split("?", 1)[0] if SIGN_IN_RETURN in str(a) else a for a in record.args)
        return True


def hide_sign_in_code() -> None:
    """Request logs of the gateway and of the child keep the address without the code."""
    for name in ("uvicorn.access", "httpx"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, _HideSignInCode) for f in logger.filters):
            logger.addFilter(_HideSignInCode())


def web_user() -> str:
    """Почта сотрудника этого ребёнка (нижний регистр); пусто — не веб-режим."""
    return (os.environ.get(USER_ENV) or "").strip().lower()


def is_web_child() -> bool:
    return bool(web_user())


def user_namespace(email: str | None = None) -> str:
    """Короткий отпечаток сотрудника: имена папок и ключи без самой почты."""
    value = (web_user() if email is None else str(email or "").strip().lower())
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16] if value else ""


WEB_STORAGE_MARK = "data-acl-web-storage"
_storage_env: Any = None


def web_storage_script() -> str:
    """ACL-3217: the localStorage namespace script of this employee for `<head>`; empty on the desktop.

    Same partial as the pages (`_web_storage.html`), for HTML that was not rendered just now (a saved report).
    """
    global _storage_env
    if not user_namespace():
        return ""
    if _storage_env is None:
        import jinja2

        env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(Path(__file__).parent / "templates")),
                                 autoescape=True)
        env.globals["web_storage_ns"] = user_namespace
        _storage_env = env
    return _storage_env.get_template("_web_storage.html").render()


def with_web_storage(page: str) -> str:
    """Put the namespace script first in `<head>` of a page that has none (saved before ACL-3217)."""
    script = web_storage_script()
    if not script or WEB_STORAGE_MARK in page:
        return page
    lower = page.lower()
    head = lower.find("<head")
    end = lower.find(">", head) + 1 if head != -1 else 0
    return page[:end] + script + page[end:]


def _matches(table: dict[str, frozenset[str]], path: str, method: str) -> bool:
    methods = table.get(path)
    return methods is not None and ("*" in methods or method.upper() in methods)


def _scoped_lqa_route(path: str, method: str) -> bool:
    """Only ACL-3400 handlers that independently enforce the named assignment."""
    if path == LQA_REQUESTS:
        return method in ("GET", "POST")
    if not path.startswith(LQA_REQUESTS + "/"):
        return False
    from src.web.limited_qa import _UUID_RE

    parts = path[len(LQA_REQUESTS) + 1:].split("/")
    if not _UUID_RE.fullmatch(parts[0].lower()):
        return False
    return (len(parts) == 1 and method == "GET") or (parts[1:] == ["retry"] and method == "POST")


def web_refusal(path: str, method: str, role: str) -> tuple[int, str] | None:
    """ACL-3183: (код, текст) отказа ребёнка веб-режима или None. Роль пустая или чужая — не админ."""
    if _matches(WEB_REFUSED, path, method):
        return 409, WEB_REFUSED_MESSAGE
    if _matches(ADMIN_ONLY, path, method) and str(role or "").strip().lower() != ADMIN_ROLE:
        return 403, ADMIN_ONLY_MESSAGE
    if (path, method.upper()) in {
        ("/publish-history", "GET"),
        ("/account-map/available", "GET"), ("/api/available-accounts/hidden", "POST"),
    }:
        return None
    # These reads validate every account in the handler, including cached requests.
    if method.upper() == "POST" and path in {
        "/publish-plan", "/publish-plan/cached", "/api/page-forms", "/api/page-photos",
        "/api/copy-to-accounts/targets",
    }:
        return None
    if os.environ.get("ACL_STAGING_BUDGETS") == "1" and (
        (method == "POST" and path in {
            "/campaign-commands/preview", "/campaign-commands/bulk/preview", "/campaign-commands/execute",
        }) or (method == "GET" and re.fullmatch("/campaign-commands/(availability|op_[a-f0-9]{16})", path))
    ):
        return None
    if _scoped_lqa_route(path, method.upper()):
        return None
    if path in UNSCOPED_WEB_EXACT or path.startswith(UNSCOPED_WEB_PREFIXES):
        return 403, UNSCOPED_WEB_MESSAGE
    return None


def _header(scope: Scope, name: bytes) -> str:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            return value.decode("latin-1")
    return ""


class WebChildGuard:
    """ASGI-прослойка: только шлюз и только для своего сотрудника. Ставится снаружи всех остальных."""

    def __init__(self, app: ASGIApp, *, secret: str, user: str) -> None:
        self.app = app
        self._secret = secret.encode("utf-8")
        self._user = str(user or "").strip().lower().encode("utf-8")

    def _gateway_and_user_ok(self, scope: Scope) -> str:
        """Пусто — запрос от шлюза для своего сотрудника; иначе причина отказа."""
        got = _header(scope, GATEWAY_HEADER).encode("utf-8")
        if not self._secret or not hmac.compare_digest(got, self._secret):
            return "gateway required"
        user = _header(scope, USER_HEADER).strip().lower().encode("utf-8")
        if not self._user or not hmac.compare_digest(user, self._user):
            return "wrong user for this workspace"
        return ""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            # ACL-3199 N7: у дашборда нет websocket-маршрутов, но без секрета соединение не открывается.
            if self._gateway_and_user_ok(scope):
                await send({"type": "websocket.close", "code": 1008})
                return
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http" or scope.get("path") in OPEN_PATHS:
            await self.app(scope, receive, send)
            return
        got = _header(scope, GATEWAY_HEADER).encode("utf-8")
        if not self._secret or not hmac.compare_digest(got, self._secret):
            await self._deny(scope, receive, send, "gateway required")
            return
        user = _header(scope, USER_HEADER).strip().lower().encode("utf-8")
        if not self._user or not hmac.compare_digest(user, self._user):
            await self._deny(scope, receive, send, "wrong user for this workspace")
            return
        refusal = web_refusal(scope.get("path") or "", scope.get("method") or "", _header(scope, ROLE_HEADER))
        if refusal is not None:
            await self._refuse(scope, receive, send, *refusal)
            return
        await self.app(scope, receive, send)

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send, status: int, message: str) -> None:
        from src.web.app import _secure_headers

        await _secure_headers(JSONResponse({"ok": False, "error": message}, status_code=status))(
            scope, receive, send)

    @staticmethod
    async def _deny(scope: Scope, receive: Receive, send: Send, why: str) -> None:
        from src.web.app import _secure_headers

        await _secure_headers(JSONResponse({"error": why}, status_code=403))(scope, receive, send)


def install(app: Any) -> bool:
    """Поставить охрану, если процесс запущен шлюзом. Вызывать ПОСЛЕ `local_dashboard_boundary`:
    у Starlette последняя добавленная прослойка — внешняя, и запрос без секрета получает 403 отсюда,
    а не 400 от проверки Host. Возвращает, включена ли охрана."""
    secret = os.environ.pop(SECRET_ENV, "")
    if not secret and not web_user():
        return False
    hide_sign_in_code()
    # The Web child and its browser helpers must never inherit the legacy owner credential.
    os.environ.pop("ACL_HUB_OWNER_KEY", None)
    if not secret:
        # Веб-режим без секрета — сбой запуска, а не «десктоп»: охрана ставится и закрывает всё, кроме /health.
        log.error("Web workspace started without its gateway secret; every request is refused")
    app.add_middleware(WebChildGuard, secret=secret, user=web_user())
    return True
