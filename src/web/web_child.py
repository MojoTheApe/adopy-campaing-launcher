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
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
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


def web_user() -> str:
    """Почта сотрудника этого ребёнка (нижний регистр); пусто — не веб-режим."""
    return (os.environ.get(USER_ENV) or "").strip().lower()


def is_web_child() -> bool:
    return bool(web_user())


def user_namespace(email: str | None = None) -> str:
    """Короткий отпечаток сотрудника: имена папок и ключи без самой почты."""
    value = (web_user() if email is None else str(email or "").strip().lower())
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16] if value else ""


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

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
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
        await self.app(scope, receive, send)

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
    if not secret:
        # Веб-режим без секрета — сбой запуска, а не «десктоп»: охрана ставится и закрывает всё, кроме /health.
        log.error("Web workspace started without its gateway secret; every request is refused")
    app.add_middleware(WebChildGuard, secret=secret, user=web_user())
    return True
