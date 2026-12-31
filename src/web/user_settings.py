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

ACL-3592: удаление и Unhide в веб-версии не выводятся из сравнения имён. В момент нажатия, пока карта и охват на
месте, из того же файла берутся строки хаба этого аккаунта в точном написании и кладутся в очередь (`pending`,
`pending_hidden`). Сверка шлёт ровно их, пока хаб не примет. Если строку с тех пор переписали на хабе (другая
метка `updated_at`), человек вернул её на другой машине: из очереди она выбрасывается.

На хаб уходит только ручное. Скрытия самой синхронизации (аккаунт снят админом)
выводятся из назначений на каждой машине сами и сюда не попадают. Поля `proxy_*` и
`tracking_link` в этом обмене не участвуют.
"""
from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterable

log = logging.getLogger(__name__)

_STATE_FILE = "settings_sync.json"
#: Хаб принимает до 2000 строк за запрос; шлём пачками поменьше.
CHUNK = 500

Http = Callable[[str, str, dict, "bytes | None"], tuple]
Same = Callable[[str], bool]
_lock = threading.RLock()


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

    return Path(paths.person_dir()) / _STATE_FILE


def _read_state() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _rows_of(data: dict, field: str, size: int) -> list[list[str]]:
    return [[str(x) for x in r] for r in data.get(field) or [] if isinstance(r, list) and len(r) == size]


def load_snapshot(email: str) -> dict:
    """Снимок прошлой сверки для этого юзера: {'hidden': set, 'links': set, 'etag': str, ...}. Чужой юзер — пусто.

    ``hub`` — строки хаба в его написании: [имя, kind, value, updated_at]; ``hub_hidden`` — [имя, updated_at].
    ``hub`` = None у файла прежней версии. ``seq`` растёт с каждым удалением и Unhide."""
    data = _read_state()
    if str(data.get("email") or "") != email:
        data = {}
    return {"hidden": {str(k) for k in data.get("hidden") or [] if isinstance(k, str)},
            "links": {tuple(x) for x in data.get("links") or [] if isinstance(x, list) and len(x) == 3},
            "etag": str(data.get("etag") or ""),
            "hub": _rows_of(data, "hub", 4) if isinstance(data.get("hub"), list) else None,
            "hub_hidden": _rows_of(data, "hub_hidden", 2),
            "pending": _rows_of(data, "pending", 4),
            "pending_hidden": _rows_of(data, "pending_hidden", 2),
            "seq": int(data.get("seq") or 0)}


def has_snapshot(email: str) -> bool:
    """This person's settings were synced on this computer before."""
    return bool(email) and str(_read_state().get("email") or "") == email


def _write_state(body: dict) -> None:
    from config.paths import _atomic_write

    _atomic_write(_state_path(), json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8"))


def _save_snapshot(email: str, hidden: Iterable[str], links: Iterable[tuple], etag: str, **rows) -> None:
    _write_state({"email": email, "etag": etag, "hidden": sorted(hidden),
                  "links": sorted([list(x) for x in links]), **rows})


# -- очередь удалений (ACL-3592) ----------------------------------------------

@contextmanager
def _state_lock():
    from config.paths import machine_file_lock

    with _lock, machine_file_lock(_state_path().with_suffix(".lock")):
        yield


def _same_value(kind: str, one: str, other: str) -> bool:
    from src.web import account_links

    if kind == "country":
        return account_links._same_country(one, other)
    return one.strip().casefold() == other.strip().casefold()


@contextmanager
def removing(mine: "Same | None", kind: str = "", value: str = ""):
    """Человек убирает аккаунт из страны (``kind``, ``value``) или отовсюду; местные файлы меняются внутри блока.

    ``mine(name)`` — этот ли аккаунт под таким именем. None — хабу сообщать нечего (Desktop)."""
    if mine is None:
        yield
        return

    def goes(name: str, k: str, v: str) -> bool:
        return (not kind or k == kind) and (not value or _same_value(k, v, value)) and mine(name)

    with _state_lock():
        state = _read_state()
        if isinstance(state.get("hub"), list):
            hub = _rows_of(state, "hub", 4)
            state["pending"] = _rows_of(state, "pending", 4) + [r for r in hub if goes(*r[:3])]
            state["hub"] = [r for r in hub if not goes(*r[:3])]
            # Из снимка тоже: иначе сверка сама вывела бы «убрано» по ключу и задела соседнее имя.
            state["links"] = [r for r in _rows_of(state, "links", 3) if not goes(*r)]
            _write_state({**state, "etag": "", "seq": int(state.get("seq") or 0) + 1})
        yield


@contextmanager
def unhiding(mine: "Same | None"):
    """То же для Unhide: снимаем на хабе каждое написание этого аккаунта."""
    if mine is None:
        yield
        return
    with _state_lock():
        state = _read_state()
        if isinstance(state.get("hub"), list):
            marks = _rows_of(state, "hub_hidden", 2)
            state["pending_hidden"] = _rows_of(state, "pending_hidden", 2) + [r for r in marks if mine(r[0])]
            state["hub_hidden"] = [r for r in marks if not mine(r[0])]
            state["hidden"] = [k for k in state.get("hidden") or [] if not mine(k)]
            _write_state({**state, "etag": "", "seq": int(state.get("seq") or 0) + 1})
        yield


def _without_pending(data: object, pending: list, pending_hidden: list):
    """Ответ хаба таким, каким он станет после нашей очереди, и то, что из неё ещё надо отправить.

    Строка, которую хаб уже снял или которую переписали после нашего удаления, из очереди выпадает."""
    if not isinstance(data, dict) or not isinstance(data.get("hidden"), list) or not isinstance(data.get("links"), list):
        return data, [], [], [], []
    links, hidden, send, send_hidden, rows, marks = [], [], [], [], [], []
    queued = {tuple(p[:3]): p[3] for p in pending}
    queued_hidden = {p[0]: p[1] for p in pending_hidden}

    def ours(stamp: str, now: str) -> bool:
        return not stamp or not now or stamp == now

    for r in data["links"]:
        if isinstance(r, dict) and not r.get("removed_at") \
                and all(isinstance(r.get(f), str) for f in ("account_name", "kind", "value")):
            row = (r["account_name"].strip(), r["kind"].strip().lower(), r["value"].strip())
            stamp = str(r.get("updated_at") or "")
            if row in queued and ours(queued[row], stamp):
                send.append(row)
                r = {**r, "removed_at": "pending"}
            else:
                rows.append([*row, stamp])
        links.append(r)
    for r in data["hidden"]:
        if isinstance(r, dict) and r.get("hidden") and isinstance(r.get("account_name"), str):
            name, stamp = r["account_name"], str(r.get("updated_at") or "")
            if name in queued_hidden and ours(queued_hidden[name], stamp):
                send_hidden.append(name)
                r = {**r, "hidden": False}
            else:
                marks.append([name, stamp])
        hidden.append(r)
    return {**data, "links": links, "hidden": hidden}, send, send_hidden, rows, marks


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


def removed_links(http: Http, key: str) -> "list[tuple[str, str, str]] | None":
    """ACL-3603: (account, kind, value) the person removed on any computer. None: the Hub did not answer."""
    try:
        status, _hdrs, data = _get(http, key, "")
    except Exception:  # noqa: BLE001 - a timeout or a lost connection is no answer
        return None
    if status == 404:                            # a Hub without this list keeps no removals
        return []
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("links"), list):
        return None
    return [(r["account_name"], r["kind"].strip().lower(), r["value"]) for r in data["links"]
            if isinstance(r, dict) and r.get("removed_at")
            and all(isinstance(r.get(f), str) for f in ("account_name", "kind", "value"))]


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


def _local_name_in(names: list[str]):
    """ACL-3062: a pulled name is the map row it belongs to — its own, else the single row equal to it by an
    explicit name rule (`FacebookMKTOBFM901` → `KLD_BFM_901`), so the hub's other name never splits the account."""
    from src.meta_campaign_agent.ad_account_map import map_name_for

    return lambda name: (map_name_for(names, name.strip()) if names else "") or name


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


def _parse_remote(data: object) -> "tuple[dict, dict, list[str]] | None":
    """Ответ хаба -> (скрытые {ключ: имя}, привязки {ключ: тройка}, имена всех строк хаба). None — ответ не тот."""
    from src.web import hidden_accounts

    if not isinstance(data, dict) or not isinstance(data.get("hidden"), list) or not isinstance(data.get("links"), list):
        return None
    hidden: dict = {}
    links: dict = {}
    names: list[str] = []
    local = _local_name_in(_map_names())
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
            links[_link_key(local(name), kind, value)] = (name.strip(), kind.strip().lower(), value.strip())
    return hidden, links, names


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
    with _state_lock():     # снимок и файлы машины — из одного момента
        snap = load_snapshot(email)
        hidden, links = local_state(sync_hidden)
    pending, pending_hidden = snap.get("pending") or [], snap.get("pending_hidden") or []
    unchanged_here = (set(hidden) == snap["hidden"] and set(links) == snap["links"]
                      and not pending and not pending_hidden and snap.get("hub", []) is not None)
    status, hdrs, data = _get(http, key, snap["etag"] if unchanged_here else "")
    if status == 304 and unchanged_here:
        out["status"] = "not_modified"
        return out
    if status != 200:
        out["status"] = "unavailable"  # 404 (хаб ещё без миграции), 401, 5xx, нет ответа: молча пропускаем
        return out
    data, send, send_hidden, hub_rows, hub_marks = _without_pending(data, pending, pending_hidden)
    parsed = _parse_remote(data)
    if parsed is None:
        out["status"] = "unavailable"
        return out
    r_hidden, r_links, names = parsed
    out["touched"] = names

    ph = plan(set(hidden), snap["hidden"], set(r_hidden))
    pl = plan(set(links), snap["links"], set(r_links))
    # Очередь идёт первой: то, что человек с тех пор добавил обратно тем же написанием, ляжет поверх.
    push_hidden = ([{"account_name": n, "hidden": False} for n in send_hidden]
                   + [{"account_name": hidden[k], "hidden": True} for k in sorted(ph["push_add"])]
                   + [{"account_name": r_hidden[k], "hidden": False} for k in sorted(ph["push_remove"])])
    push_links = ([{"account_name": n, "kind": kind, "value": value, "removed": True} for n, kind, value in send]
                  + [{"account_name": links[k][0], "kind": links[k][1], "value": links[k][2]}
                     for k in sorted(pl["push_add"])]
                  + [{"account_name": r_links[k][0], "kind": r_links[k][1], "value": r_links[k][2], "removed": True}
                     for k in sorted(pl["push_remove"])])
    if (push_hidden or push_links) and not _post(http, key, push_hidden, push_links):
        out["status"] = "unavailable"  # не отправилось: снимок не трогаем, повтор в следующий раз
        return out

    gone_links = {(x["account_name"], x["kind"], x["value"]) for x in push_links if x.get("removed")}
    gone_hidden = {x["account_name"] for x in push_hidden if not x["hidden"]}
    hub_rows = ([r for r in hub_rows if tuple(r[:3]) not in gone_links]
                + [[x["account_name"], x["kind"], x["value"], ""] for x in push_links if not x.get("removed")])
    hub_marks = ([r for r in hub_marks if r[0] not in gone_hidden]
                 + [[x["account_name"], ""] for x in push_hidden if x["hidden"]])
    pushed = bool(push_hidden or push_links)

    with _state_lock():
        now = load_snapshot(email)
        left = {"pending": [p for p in now.get("pending") or [] if p not in pending],
                "pending_hidden": [p for p in now.get("pending_hidden") or [] if p not in pending_hidden]}
        if now.get("seq", 0) != snap.get("seq", 0):
            # Пока шёл запрос, человек что-то убрал: прочитанное устарело. Отправленное забываем, остальное —
            # следующей сверкой.
            _write_state({**_read_state(), **left, "etag": ""})
            out["status"] = "updated" if pushed else "not_modified"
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

        # После своей отправки ETag устарел: следующая сверка возьмёт полный ответ.
        _save_snapshot(email, new_hidden, new_links, "" if (pushed or failed) else str(hdrs.get("etag") or ""),
                       hub=hub_rows, hub_hidden=hub_marks, seq=now.get("seq", 0), **left)
    out["changed"] = changed
    out["status"] = "updated" if (changed or pushed) else "not_modified"
    return out


def _buyer() -> str:
    try:
        from src.web.buyer import get_selected_cm

        return get_selected_cm()
    except Exception:  # noqa: BLE001
        return ""
