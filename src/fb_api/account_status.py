"""Состояние рекламного кабинета Meta: одна таблица `account_status` и один вердикт (ACL-3043).

Чистый модуль: без чтений, без импортов приложения. Им пользуются
* Publish all (`src/web/publish_preflight.classify`) — по сохранённому слову статуса;
* Check plan и задание публикации (`src/fb_api/creator.preflight_account`) — по ответу Graph;
* чтение спенда/кампаний и страница аккаунтов (`account_spend_api` реэкспортирует старые имена).

Решение владельца 2026-11-16 (ACL-2668 №19) и 2026-12-06: блокирует только закрытый
или отключённый кабинет (2, 100, 101, 202); ограничение и проверка (3, 7, 8, 9) —
предупреждение, Meta сама откажет, если не может; неизвестный статус — не блок.
"""
from __future__ import annotations

from typing import Any

#: `account_status` кабинета → (слово колонки состояния, слово Meta, фраза человеку).
#: Слова — те же, что у RPA (`clear|disabled|restricted|review|unknown`).
STATUS_MAP: dict[int, tuple[str, str, str]] = {
    1: ("clear", "ACTIVE", "Ad account is active"),
    2: ("disabled", "DISABLED", "Ad account is disabled"),
    3: ("restricted", "UNSETTLED", "Ad account is restricted: payment is unsettled"),
    7: ("review", "PENDING_RISK_REVIEW", "Ad account is under review"),
    8: ("review", "PENDING_SETTLEMENT", "Ad account is under review: settlement is pending"),
    9: ("restricted", "IN_GRACE_PERIOD", "Ad account is restricted: in a payment grace period"),
    100: ("disabled", "PENDING_CLOSURE", "Ad account is disabled: closure is pending"),
    101: ("disabled", "CLOSED", "Ad account is disabled: closed"),
    202: ("disabled", "ANY_CLOSED", "Ad account is disabled: closed"),
}

DISABLE_REASONS = {
    1: "ADS_INTEGRITY_POLICY", 2: "ADS_IP_REVIEW", 3: "RISK_PAYMENT", 4: "GRAY_ACCOUNT_SHUT_DOWN",
    5: "ADS_AFC_REVIEW", 6: "BUSINESS_INTEGRITY_RAR", 7: "PERMANENT_CLOSE",
    8: "UNUSED_RESELLER_ACCOUNT", 9: "UNUSED_ACCOUNT", 10: "UMBRELLA_AD_ACCOUNT",
    11: "BUSINESS_MANAGER_INTEGRITY_POLICY", 12: "MISREPRESENTED_AD_ACCOUNT",
    13: "AOAB_DESHARE_LEGAL_ENTITY", 14: "CTX_THREAD_REVIEW", 15: "COMPROMISED_AD_ACCOUNT",
}

#: Класс вердикта. Блокирует только BLOCK.
OK, NOTE, UNKNOWN, BLOCK = "ok", "note", "unknown", "block"

_VERDICTS = {"clear": OK, "restricted": NOTE, "review": NOTE, "disabled": BLOCK}


def as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def map_status(account_status: Any, disable_reason: Any = None) -> tuple[str, str]:
    """`/act_X` `account_status` + `disable_reason` → `(status, status_text)`.

    Неизвестный код — `unknown` со словами Meta, а не `clear`: незнание не
    выдаём за проверку (правило `_read_status`).
    """
    code = as_int(account_status)
    if code is None:
        return "unknown", ""
    row = STATUS_MAP.get(code)
    if row is None:
        return "unknown", f"Meta API returned an unrecognised account_status {code}"
    status, word, text = row
    reason = as_int(disable_reason)
    tail = f" (Meta API: {word}"
    if status != "clear" and reason:
        tail += f", reason {DISABLE_REASONS.get(reason, reason)}"
    return status, text + tail + ")"


def status_from_account(acc: dict) -> tuple[str, str, int | None, str]:
    """Ответ `/act_X` → `(status, text, account_status, disable_reason_name)` (ACL-2419).

    Тонкая обёртка над `map_status`: чтение списка кампаний кладёт то же слово,
    что и чтение спенда. Нет `account_status` в ответе — статус пуст, а не `clear`.
    """
    acc = acc or {}
    code = as_int(acc.get("account_status"))
    if code is None:
        return "", "", None, ""
    status, text = map_status(code, acc.get("disable_reason"))
    reason = as_int(acc.get("disable_reason")) if status != "clear" else None
    return status, text, code, (DISABLE_REASONS.get(reason, "") if reason else "")


def verdict(kind: str) -> str:
    """Слово статуса → класс: `clear`→OK, `restricted`/`review`→NOTE, `disabled`→BLOCK, прочее→UNKNOWN.

    Единственное место, где решено, какие состояния кабинета блокируют публикацию.
    """
    return _VERDICTS.get((kind or "").strip().lower(), UNKNOWN)
