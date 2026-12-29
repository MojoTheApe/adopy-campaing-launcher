"""ACL-3040: скрытия и привязки к странам едут за юзером, а не живут на машине.

Билдер собирает список аккаунтов из листа и карты, вычёркивает скрытые
(`hidden_accounts.json`) и берёт страны из связей (`account_links.csv`). Раньше оба
файла были только на машине, поэтому дома билдер показывал другой список, чем на
работе. Теперь они сверяются с хабом (`GET/POST /v1/my-settings`).

Схема сверки трёхсторонняя, без перехвата мест записи. На машине лежит снимок
`settings_sync.json` — то состояние, о котором машина и хаб договорились в прошлый
раз. Сравнение «сейчас на машине» и «сейчас на хабе» со снимком даёт:

* что юзер поменял здесь (нужно отправить),
* что юзер поменял на другой машине (нужно применить).

Так в одном месте покрыты все способы изменить файлы: Remove, возврат, страна на
Home, Close страны. Нет сети или хаб ответил не так, как ждём: ничего не меняется
и снимок остаётся прежним, повтор при следующем событии.

На хаб уходит только ручное. Скрытия самой синхронизации (аккаунт снят админом)
выводятся из назначений на каждой машине сами и сюда не попадают. Поля `proxy_*` и
`tracking_link` в этом обмене не участвуют.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Callable, Iterable

log = logging.getLogger(__name__)

_STATE_FILE = "settings_sync.json"
#: Хаб принимает до 2000 строк за запрос; шлём пачками поменьше.
CHUNK = 500

Http = Callable[[str, str, dict, "bytes | None"], tuple]


# -- локальное состояние ------------------------------------------------------

def _link_key(name: str, kind: str, value: str) -> tuple[str, str, str]:
    return (" ".join(str(name).split()).casefold(), str(kind).strip().lower(), " ".join(str(value).split()).casefold())


def local_state(sync_hidden: Iterable[str] = ()) -> tuple[dict, dict]:
    """Ручные скрытия и привязки машины: ({ключ: имя}, {ключ-тройка: (имя, kind, value)}).

    Скрытое самой синхронизацией (`sync_hidden`) не входит: оно выводится из назначений."""
    from src.web import account_links, hidden_accounts

    ours = {hidden_accounts._key(n) for n in sync_hidden}
    hidden = {k: k for k in hidden_accounts.load() if k not in ours}
    links: dict = {}
    for row in account_links.load():
        name = (row.get("account_name") or "").strip()
        if name:  # пустое имя — заглушка пустой страны, на хаб не идёт
            links.setdefault(_link_key(name, row["kind"], row["value"]), (name, row["kind"], row["value"]))
    return hidden, links


def _state_path() -> Path:
    from config import paths

    return Path(paths.get_local_config_dir()) / _STATE_FILE


def load_snapshot(email: str) -> dict:
    """Снимок прошлой сверки для этого юзера: {'hidden': set, 'links': set, 'etag': str}. Чужой юзер — пусто."""
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict) or str(data.get("email") or "") != email:
        return {"hidden": set(), "links": set(), "etag": ""}
    hidden = {str(k) for k in data.get("hidden") or [] if isinstance(k, str)}
    links = {tuple(x) for x in data.get("links") or [] if isinstance(x, list) and len(x) == 3}
    return {"hidden": hidden, "links": links, "etag": str(data.get("etag") or "")}


def _save_snapshot(email: str, hidden: Iterable[str], links: Iterable[tuple], etag: str) -> None:
    from config.paths import _atomic_write

    body = {"email": email, "etag": etag, "hidden": sorted(hidden), "links": sorted([list(x) for x in links])}
    _atomic_write(_state_path(), json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8"))


# -- сверка -------------------------------------------------------------------

def plan(local: set, base: set, remote: set) -> dict:
    """Что отправить и что применить. Все три аргумента — множества ключей одного вида.

    push_add    — добавлено здесь, на хабе этого нет;
    push_remove — убрано здесь, на хабе ещё есть;
    pull_add    — добавлено на другой машине, здесь нет;
    pull_remove — убрано на другой машине, здесь ещё есть.
    Одно и то же изменение с двух сторон ни в одном списке не оказывается."""
    return {
        "push_add": {k for k in local if k not in base and k not in remote},
        "push_remove": {k for k in base if k not in local and k in remote},
        "pull_add": {k for k in remote if k not in base and k not in local},
        "pull_remove": {k for k in base if k not in remote and k in local},
    }


def _get(http: Http, key: str, etag: str) -> tuple:
    from src.web.user_accounts import hub_url

    headers = {"Authorization": f"Bearer {key}", "User-Agent": "acl-dashboard"}
    if etag:
        headers["If-None-Match"] = etag
    return http("GET", hub_url() + "/v1/my-settings", headers, None)


def _post(http: Http, key: str, hidden: list[dict], links: list[dict]) -> bool:
    from src.web.user_accounts import hub_url

    headers = {"Authorization": f"Bearer {key}", "User-Agent": "acl-dashboard", "Content-Type": "application/json"}
    items = [("hidden", h) for h in hidden] + [("links", l) for l in links]
    for start in range(0, len(items), CHUNK):
        part = {"hidden": [], "links": []}
        for kind, item in items[start:start + CHUNK]:
            part[kind].append(item)
        body = json.dumps(part, ensure_ascii=False).encode("utf-8")
        status, _h, _data = http("POST", hub_url() + "/v1/my-settings", headers, body)
        if status != 200:
            return False
    return True


def _local_name_in(names: list[str], known: Iterable[str] = ()):
    """ACL-3062: a pulled name is the map row it belongs to — its own, else the single row equal to it by an
    explicit name rule (`FacebookMKTOBFM901` → `KLD_BFM_901`), so the hub's other name never splits the account.

    ACL-3592: ``known`` — the names of the last sync. A removal deletes the map row, and the hub's longer or
    rule-equal name must still be recognised as the one removed. A name's own row or own entry comes first."""
    from src.meta_campaign_agent.ad_account_map import map_name_for

    own = {n.strip().casefold() for n in names}
    known = sorted(known)

    def local(name: str) -> str:
        folded = " ".join(name.split()).casefold()
        if folded in known and folded not in own:
            return name
        return map_name_for(names, name) or map_name_for(known, name) or name

    return local


def _map_names() -> list[str]:
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map

    try:
        return list(load_ad_account_map(get_ad_account_map_path()).keys())
    except Exception:  # noqa: BLE001 - an unreadable map keeps the hub's names as they are
        log.warning("ACL-3062: account map not read; settings from the hub keep their own account names",
                    exc_info=True)
        return []


def _local_name(name: str) -> str:
    return _local_name_in(_map_names())(name)


def _parse_remote(data: object, known: Iterable[str] = ()) -> "tuple[dict, dict, list[str], dict] | None":
    """Ответ хаба -> (скрытые {ключ: имя}, привязки {ключ: тройка}, имена всех строк хаба, {ключ: все тройки хаба}).
    None — ответ не тот."""
    from src.web import hidden_accounts

    if not isinstance(data, dict) or not isinstance(data.get("hidden"), list) or not isinstance(data.get("links"), list):
        return None
    hidden: dict = {}
    links: dict = {}
    names: list[str] = []
    spellings: dict = {}
    local = _local_name_in(_map_names(), known)
    for r in data["hidden"]:
        name = r.get("account_name") if isinstance(r, dict) else None
        if not isinstance(name, str) or not name.strip():
            continue
        names.append(name)
        # ACL-3062: compared under the local row's name; the value keeps the hub's spelling for pushes
        if r.get("hidden"):
            hidden[hidden_accounts._key(local(name))] = name
    for r in data["links"]:
        if not isinstance(r, dict):
            continue
        name, kind, value = r.get("account_name"), r.get("kind"), r.get("value")
        if not all(isinstance(x, str) and x.strip() for x in (name, kind, value)):
            continue
        names.append(name)
        if not r.get("removed_at"):
            key = _link_key(local(name), kind, value)
            links[key] = (name.strip(), kind.strip().lower(), value.strip())
            spellings.setdefault(key, []).append(links[key])
    return hidden, links, names, spellings


def sync(http: Http, key: str, email: str, sync_hidden: Iterable[str] = ()) -> dict:
    """Одна сверка. Не бросает. Возвращает {'changed': bool, 'touched': [имена строк хаба], 'status': str}.

    `touched` нужен расстановке стран по назначениям: аккаунт, про который хаб уже что-то знает
    (в том числе «снято с этой страны»), по назначению второй раз не ставится."""
    out = {"changed": False, "touched": [], "status": "skipped"}
    try:
        return _sync(http, key, email, list(sync_hidden), out)
    except Exception:  # noqa: BLE001 - сверка не должна ронять синхронизацию аккаунтов
        log.info("User settings sync failed; local files were left as they were.")
        out["status"] = "error"
        return out


def _sync(http: Http, key: str, email: str, sync_hidden: list[str], out: dict) -> dict:
    from src.web import account_links, hidden_accounts

    if not email:
        return out
    snap = load_snapshot(email)
    hidden, links = local_state(sync_hidden)
    unchanged_here = set(hidden) == snap["hidden"] and set(links) == snap["links"]
    status, hdrs, data = _get(http, key, snap["etag"] if unchanged_here else "")
    if status == 304 and unchanged_here:
        out["status"] = "not_modified"
        return out
    if status != 200:
        out["status"] = "unavailable"  # 404 (хаб ещё без миграции), 401, 5xx, нет ответа: молча пропускаем
        return out
    parsed = _parse_remote(data, {k[0] for k in snap["links"]} | snap["hidden"])
    if parsed is None:
        out["status"] = "unavailable"
        return out
    r_hidden, r_links, names, spellings = parsed
    out["touched"] = names

    ph = plan(set(hidden), snap["hidden"], set(r_hidden))
    pl = plan(set(links), snap["links"], set(r_links))
    push_hidden = ([{"account_name": hidden[k], "hidden": True} for k in sorted(ph["push_add"])]
                   + [{"account_name": r_hidden[k], "hidden": False} for k in sorted(ph["push_remove"])])
    push_links = ([{"account_name": links[k][0], "kind": links[k][1], "value": links[k][2]}
                   for k in sorted(pl["push_add"])]
                  # ACL-3592: every spelling the hub keeps of a removed placement, or it returns under another one.
                  + [{"account_name": n, "kind": kind, "value": value, "removed": True}
                     for k in sorted(pl["push_remove"]) for n, kind, value in spellings[k]])
    if (push_hidden or push_links) and not _post(http, key, push_hidden, push_links):
        out["status"] = "unavailable"  # не отправилось: снимок не трогаем, повтор в следующий раз
        return out

    # Применяем чужие изменения. Возврат аккаунта, скрытого самой синхронизацией, не трогаем.
    ours = {hidden_accounts._key(n) for n in sync_hidden}
    new_hidden = set(hidden)
    changed = False
    failed = False
    for k in ph["pull_add"]:
        if k in ours:
            continue  # уже скрыт самой синхронизацией; в снимок не кладём, иначе следующая сверка вернёт его на хабе
        hidden_accounts.set_hidden(k, True)  # the key is the local row's name (ACL-3062)
        new_hidden.add(k)
        changed = True
    for k in ph["pull_remove"]:
        if k in ours:
            continue
        hidden_accounts.set_hidden(k, False)
        new_hidden.discard(k)
        changed = True
    new_links = set(links)
    buyer = _buyer()
    for k in pl["pull_add"]:
        name, kind, value = r_links[k]
        try:
            account_links.link(_local_name(name), kind, value, buyer=buyer)
        except ValueError:
            failed = True  # не применилось: ETag не сохраняем, повтор при следующей сверке
            continue
        new_links.add(k)
        changed = True
    for k in pl["pull_remove"]:
        name, kind, value = links[k]
        if kind == "country":
            from src.web import builder_access

            builder_access.left_home([name], value)
        account_links.unlink(name, kind, value)
        new_links.discard(k)
        changed = True

    pushed = bool(push_hidden or push_links)
    # После своей отправки ETag устарел: следующая сверка возьмёт полный ответ.
    _save_snapshot(email, new_hidden, new_links, "" if (pushed or failed) else str(hdrs.get("etag") or ""))
    out["changed"] = changed
    out["status"] = "updated" if (changed or pushed) else "not_modified"
    return out


def _buyer() -> str:
    try:
        from src.web.buyer import get_selected_cm

        return get_selected_cm()
    except Exception:  # noqa: BLE001
        return ""
