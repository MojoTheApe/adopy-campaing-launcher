"""ACL-3031: аккаунт, добавленный списком («Add accounts to my map»), сам готовится к запуску кампаний.

После Add у каждого нового аккаунта по очереди (один запрос на аккаунт, без таймеров и опроса):
1. профиль Multilogin с тем же названием ищется в каталоге (поиск по API Multilogin, профиль не открывается);
   один — profile_id/folder_id/слот пишутся в карту; ни одного или несколько — это видно только на его строке;
2. с профилем и без номера кабинета профиль открывается один раз (тот же open + Read, что у одиночного
   добавления, ACL-142) и кабинеты читаются изнутри профиля (/me/adaccounts через его же сессию и прокси);
   один кабинет — номер пишется сам; несколько (или список не прочитался) — выбор на строке, без записи;
3. строка показывает готовность: Profile, Ad account, Page.

Внешние шаги приходят параметрами (`Steps`) — тесты подменяют их подделками, сервер даёт настоящие.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from src.analysis_agent.account_names import rule_prefixes, rule_split, rule_variants
from src.web.rule_twins import twins
from src.web.user_assign import name_key

PAGE_NOTE = "not set — needed only for active campaigns"


@dataclass
class Steps:
    #: name → (профили каталога с этим названием [{profile_id, folder_id, instance, name}], ошибка или "")
    search: Callable[[str], "tuple[list[dict], str]"]
    #: (account_name, поля) → (ok, ошибка); поля пишутся в карту этой машины
    patch: Callable[[str, dict], Awaitable["tuple[bool, str]"]]
    #: (profile_id, folder_id, instance, label) → (ok, сообщение)
    open_profile: Callable[[str, str, str, str], "tuple[bool, str]"]
    #: (profile_id, folder_id, instance) → {"ok", "act", "account_name", "error"} — кабинет по умолчанию из Ads Manager
    read_default: Callable[[str, str, str], dict]
    #: (account_name, act_hint) → [{"act", "name"}] — кабинеты, которые видит профиль (изнутри профиля)
    list_accounts: Callable[[str, str], "list[dict]"]
    #: ACL-3062: свести строку с её близнецом по правилу имён; отдаёт имя оставшейся строки ("" — близнеца нет)
    twin: "Callable[[str], str] | None" = None


def _same_account(name: str, profile_name: str) -> bool:
    """Название профиля — это аккаунт: то же имя (регистр и пробелы не в счёт) или, ACL-3052, то же имя под другим
    префиксом явного правила (`FacebookMKTOBFLJ33` = `KLD_BFL_J33`, config/account_name_rules.json)."""
    if name_key(profile_name) == name_key(name):
        return True
    hit = rule_split(name)
    return bool(hit) and rule_split(profile_name) == hit


def search_names(name: str) -> list[str]:
    """Что искать в каталоге Multilogin: само название и (ACL-3052) его варианты под префиксами правила."""
    return [name] + [v for v in rule_variants(name) if name_key(v) != name_key(name)]


def exact_profiles(name: str, found: list[dict]) -> list[dict]:
    """Профили каталога, чьё название совпадает с аккаунтом (регистр, пробелы и префикс правила имён не в счёт),
    без повторов."""
    out: list[dict] = []
    for p in found or []:
        pid = str(p.get("profile_id") or "").strip()
        if not pid or not _same_account(name, str(p.get("name") or "")):
            continue
        if any(o["profile_id"] == pid for o in out):
            continue
        out.append({"profile_id": pid, "folder_id": str(p.get("folder_id") or "").strip(),
                    "instance": str(p.get("instance") or "A").strip() or "A", "name": str(p.get("name") or "")})
    return out


def readiness(row: Mapping[str, Any] | None) -> dict:
    row = row or {}
    profile = bool(str(row.get("profile_id") or "").strip())
    act = str(row.get("ad_account_id") or "").strip()
    page = bool(str(row.get("page_id") or "").strip())
    return {"profile": profile, "ad_account": bool(act), "act": act, "page": page,
            "ready": profile and bool(act)}


async def prepare(name: str, row_for: Callable[[str], "dict | None"], steps: Steps,
                  choice: "Mapping[str, Any] | None" = None) -> dict:
    """Один аккаунт: связать профиль, прочитать кабинет, вернуть готовность для его строки.

    `choice` — выбор человека с его строки: {"profile_id": …} (из нескольких профилей) или {"act": …}
    (из нескольких кабинетов). Ничего не бросает: любая беда — на этой строке, остальные идут дальше."""
    out: dict = {"account_name": name, "profile": {}, "ad_account": {}}
    try:
        name = await _join_twin(name, steps, out)
        await _prepare(name, row_for, steps, choice or {}, out)
    except Exception as exc:  # noqa: BLE001 — сбой одного аккаунта остаётся на его строке
        step = "ad_account" if out["profile"].get("state") == "ok" else "profile"
        out[step] = {"state": "error", "error": f"{type(exc).__name__}: {exc}"[:300]}
    out["readiness"] = readiness(row_for(name))
    out["page_note"] = "" if out["readiness"]["page"] else PAGE_NOTE
    return out


async def _join_twin(name: str, steps: Steps, out: dict) -> str:
    """ACL-3062: `FacebookMKTOBFL021` рядом с `KLD_BFL_021` в карте — одна строка, а не вторая с тем же кабинетом.
    Дальше готовится оставшаяся строка; её имя — в `same_as`, если это не `name`."""
    if steps.twin is None:
        return name
    keeper = (await asyncio.to_thread(steps.twin, name) or "").strip()
    if keeper and keeper.casefold() != name.casefold():
        out["same_as"] = keeper
        return keeper
    return name


async def _prepare(name: str, row_for, steps: Steps, choice: Mapping[str, Any], out: dict) -> None:
    row = row_for(name)
    if row is None:
        out["profile"] = {"state": "error", "error": "This account is not in the map on this computer."}
        return
    if not str(row.get("profile_id") or "").strip():
        if not await _link_profile(name, steps, str(choice.get("profile_id") or "").strip(), out):
            return
        row = row_for(name) or {}
    else:
        out["profile"] = {"state": "ok", "profile_id": row.get("profile_id")}
    if str(row.get("ad_account_id") or "").strip():
        out["ad_account"] = {"state": "ok", "act": row.get("ad_account_id")}
        return
    picked = str(choice.get("act") or "").strip()
    if picked:
        ok, error = await steps.patch(name, {"ad_account_id": picked})
        out["ad_account"] = {"state": "ok", "act": picked} if ok else {"state": "error", "error": error}
        return
    await _read_ad_account(name, row, steps, out)


async def _link_profile(name: str, steps: Steps, picked: str, out: dict) -> bool:
    found, error = await _search_all_names(name, steps)
    matches = exact_profiles(name, found)
    if picked:
        matches = [m for m in matches if m["profile_id"] == picked]
        if not matches:
            out["profile"] = {"state": "error", "error": "That profile is no longer in Multilogin under this name."}
            return False
    if not matches:
        out["profile"] = ({"state": "error", "error": f"Multilogin profile search failed: {error}"} if error else
                          {"state": "none", "error": f'No Multilogin profile is named exactly "{_names_said(name)}". '
                                                     "Rename the profile or connect the account from its country."})
        return False
    if error and not picked:
        # ACL-3052 (ревью): каталог прочитан не весь — «единственный» профиль может оказаться одним из двух;
        # сами не привязываем, человек выбирает из найденного или повторяет позже
        out["profile"] = {"state": "several", "candidates": matches,
                          "error": f"Multilogin search did not finish ({error}). Pick the profile only if you are "
                                   "sure it is the right one, or try again later."}
        return False
    if len(matches) > 1:
        out["profile"] = {"state": "several", "candidates": matches,
                          "error": "Several Multilogin profiles have this name. Pick one."}
        return False
    m = matches[0]
    ok, perr = await steps.patch(name, {"profile_id": m["profile_id"], "folder_id": m["folder_id"],
                                        "multilogin_instance": m["instance"]})
    if not ok:
        out["profile"] = {"state": "error", "error": perr or "Could not save the profile to the map."}
        return False
    out["profile"] = {"state": "ok", "profile_id": m["profile_id"], "name": m["name"], "instance": m["instance"]}
    return True


async def _search_all_names(name: str, steps: Steps) -> "tuple[list[dict], str]":
    """Каталог по названию и по его вариантам правила имён; ошибки всех поисков вместе."""
    found: list[dict] = []
    errors: list[str] = []
    for text in search_names(name):
        hits, error = await asyncio.to_thread(steps.search, text)
        found += hits or []
        if error:
            errors.append(error)
    return found, "; ".join(dict.fromkeys(errors))


def _names_said(name: str) -> str:
    return '" or "'.join(search_names(name))


async def _read_ad_account(name: str, row: Mapping[str, Any], steps: Steps, out: dict) -> None:
    pid = str(row.get("profile_id") or "").strip()
    folder = str(row.get("folder_id") or "").strip()
    inst = str(row.get("multilogin_instance") or "A").strip() or "A"
    opened, message = await asyncio.to_thread(steps.open_profile, pid, folder, inst, name)
    if not opened:
        out["ad_account"] = {"state": "error", "error": message or "The profile did not open with automation."}
        return
    default = await asyncio.to_thread(steps.read_default, pid, folder, inst) or {}
    hint = str(default.get("act") or "").strip() if default.get("ok") else ""
    listed: list[dict] = []
    list_error = ""
    if hint:
        try:
            listed = await asyncio.to_thread(steps.list_accounts, name, hint)
        except Exception as exc:  # noqa: BLE001 — список не прочитался: остаётся кабинет, который назвал Ads Manager
            list_error = str(exc)[:200] or type(exc).__name__
    if len(listed) == 1:
        act = listed[0]["act"]
        ok, error = await steps.patch(name, {"ad_account_id": act})
        out["ad_account"] = ({"state": "ok", "act": act, "name": listed[0].get("name", "")} if ok
                             else {"state": "error", "error": error})
        return
    if listed:
        out["ad_account"] = {"state": "choose", "choices": _default_first(listed, hint),
                             "error": "This profile sees several ad accounts. Pick the one for this account."}
        return
    if hint:
        out["ad_account"] = {"state": "choose",
                             "choices": [{"act": hint, "name": str(default.get("account_name") or "")}],
                             "error": "Ads Manager opened this ad account, but the full list could not be read"
                                      + (f" ({list_error})" if list_error else "")
                                      + ". Confirm it if it is the right one."}
        return
    out["ad_account"] = {"state": "error",
                         "error": str(default.get("error") or "Ads Manager did not name an ad account.")}


def _default_first(listed: list[dict], hint: str) -> list[dict]:
    first = [a for a in listed if a["act"] == hint]
    return first + [a for a in listed if a["act"] != hint]


async def heal_rule_profiles(rows: list[Mapping[str, Any]], steps: Steps) -> dict[str, str]:
    """ACL-3052: строки карты без профиля, чьё название подпадает под правило имён (добавленные списком под книжным
    именем `FacebookMKTOBFL…`, а профиль в Multilogin — `KLD_BFL_…`), один раз получают свой профиль из каталога.

    Только поиск по каталогу Multilogin: профиль не открывается, Meta не читается. Не трогаем строки с профилем,
    строки вне правил, названия с несколькими подходящими профилями и профили, уже привязанные к другой строке.
    Возвращает {название: profile_id} того, что привязано."""
    pending = [str(r.get("account_name") or "").strip() for r in rows
               if not str(r.get("profile_id") or "").strip() and rule_split(str(r.get("account_name") or ""))]
    # ACL-3062: у строки есть близнец по правилу — профиль ей не нужен, её сводят с близнецом (rule_twins)
    twinned = {n.casefold() for g in twins(rows) for n in g}
    pending = [n for n in pending if n and n.casefold() not in twinned]
    if not pending:
        return {}
    taken = {str(r.get("profile_id") or "").strip() for r in rows} - {""}
    found: list[dict] = []
    failed: set[str] = set()
    # один поиск на префикс правила, а не на аккаунт: каталог отвечает всем списком сразу
    for prefix in dict.fromkeys(p for n in pending for p in rule_prefixes(n)):
        hits, error = await asyncio.to_thread(steps.search, prefix)
        found += hits or []
        if error:
            # каталог прочитан не весь (страница или второй слот не ответили): второй профиль с этим именем может
            # лежать в непрочитанном — по этому префиксу ничего не привязываем, следующий старт попробует снова
            failed.add(prefix.casefold())
    linked: dict[str, str] = {}
    for name in pending:
        if any(p.casefold() in failed for p in rule_prefixes(name)):
            continue
        matches = exact_profiles(name, found)
        if len(matches) != 1 or matches[0]["profile_id"] in taken:
            continue
        m = matches[0]
        ok, _perr = await steps.patch(name, {"profile_id": m["profile_id"], "folder_id": m["folder_id"],
                                             "multilogin_instance": m["instance"]})
        if ok:
            taken.add(m["profile_id"])
            linked[name] = m["profile_id"]
    return linked
