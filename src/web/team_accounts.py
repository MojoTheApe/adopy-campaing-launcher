"""ACL-3634: тонкий клиент ребёнка веб-режима к данным команды в шлюзе (`web_gateway/team_data.py`).

Адрес и токен — те же, что у мест профилей (`RemoteSlots`), ключ — того, кто вошёл.
Только веб-версия: на Desktop у каждого своя машина, чужих папок там нет.
"""
from __future__ import annotations

import logging

from src.web import operational_auth, web_child

log = logging.getLogger(__name__)

DESKTOP_MESSAGE = "Team data is available on the website."
UNAVAILABLE_MESSAGE = "Team accounts could not be loaded. Try again."
KEY_HEADER = "x-acl-user-key"
NOTE_UNKNOWN_MESSAGE = "It is not known whether the note was saved. Refresh the page before you write it again."
#: Шлюз сам ждёт Hub до 10 секунд и файл заметок до 5.
TIMEOUT_S = 20.0


def _remote():
    from src.web import publish_jobs

    return publish_jobs._slots._remote  # noqa: SLF001 - один клиент координатора на процесс


def call(path: str, body: dict) -> tuple[int, dict]:
    """`(HTTP-код, ответ)` для маршрута дашборда. Блокирующий: звать вне цикла событий."""
    if not web_child.is_web_child():
        return 409, {"ok": False, "error": DESKTOP_MESSAGE}
    try:
        _, key = operational_auth._named_key()  # noqa: SLF001
    except operational_auth.Denied as exc:
        return exc.status, {"ok": False, "error": str(exc)}
    try:
        remote = _remote()
        status, data = remote._http_post(path, body, headers={KEY_HEADER: key},  # noqa: SLF001
                                         timeout=TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - шлюз недоступен или клиента нет
        log.warning("Team data: the gateway did not answer (%s)", type(exc).__name__)
        return 503, {"ok": False, "error": NOTE_UNKNOWN_MESSAGE if path == "/team/note" else UNAVAILABLE_MESSAGE}
    # Ответ самих маршрутов несёт `ok`; отказ охраны входа (старый токен) — нет.
    if not isinstance(data, dict) or "ok" not in data:
        return 503, {"ok": False, "error": UNAVAILABLE_MESSAGE}
    return status, data
