"""ACL-3615: предел неверных паролей на один логин Multilogin, чтобы Multilogin не заблокировал его.

Счёт общий для всех людей сервера: на Web он лежит рядом с общим файлом настроек, на компьютере — в локальной
папке. В файле только хеш почты и время попыток: ни почты, ни пароля, ни токена. Попытка записывается до
запроса (параллельные не обходят предел) и снимается, если ответ — не «неверный пароль».
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from pathlib import Path

from config.paths import _atomic_write, get_local_config_dir, is_web_child, machine_file_lock

log = logging.getLogger(__name__)

LIMIT = 5
WINDOW_S = 900
FILE_NAME = "mlx_signin_limit.json"
_LOCK = threading.Lock()


def _path() -> Path:
    shared = (os.environ.get("ACL_SHARED_ENV") or "").strip() if is_web_child() else ""
    return (Path(shared).parent if shared else Path(get_local_config_dir())) / FILE_NAME


def _change(email: str, edit):
    """`edit(stamps) -> (stamps, result)` над свежими попытками этого логина, под замком между процессами."""
    key = hashlib.sha256((email or "").strip().casefold().encode("utf-8")).hexdigest()
    path = _path()
    with _LOCK, machine_file_lock(path.with_name(path.name + ".lock")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        oldest = time.time() - WINDOW_S
        data = {k: kept for k, v in (data if isinstance(data, dict) else {}).items()
                if isinstance(v, list) and (kept := [t for t in v if isinstance(t, (int, float)) and t > oldest])}
        stamps, result = edit(data.pop(key, []))
        if stamps:
            data[key] = stamps
        _atomic_write(path, json.dumps(data).encode("utf-8"))
    return result


def _message(seconds: float) -> str:
    minutes = max(1, math.ceil(seconds / 60))
    return ("Too many wrong passwords for this Multilogin login. "
            f"Try again in {minutes} {'minute' if minutes == 1 else 'minutes'}.")


def guarded(email: str, sign_in):
    """Вызвать `sign_in() -> SignIn`, если предел не исчерпан; иначе отказ без запроса к Multilogin."""
    from src.web.multilogin_auth import SignIn

    stamp = time.time()

    def reserve(stamps):
        if len(stamps) >= LIMIT:
            return stamps, sorted(stamps)[-LIMIT] + WINDOW_S - stamp
        return [*stamps, stamp], 0

    def settle(signed):
        def edit(stamps):
            if signed is not None and signed.ok:
                return [], None                     # верный пароль обнуляет счёт
            if signed is None or not signed.wrong_password:
                stamps = [t for t in stamps if t != stamp]     # сеть, сбой сервера — не пароль
            return stamps, None
        try:
            _change(email, edit)
        except OSError as exc:
            log.warning("Multilogin sign-in counter not updated: %s", type(exc).__name__)

    try:
        wait = _change(email, reserve)
    except OSError as exc:                          # счётчик недоступен — вход не запираем
        log.warning("Multilogin sign-in counter unavailable: %s", type(exc).__name__)
        return sign_in()
    if wait > 0:
        return SignIn(error=_message(wait))
    signed = None
    try:
        signed = sign_in()
    finally:
        settle(signed)
    return signed
