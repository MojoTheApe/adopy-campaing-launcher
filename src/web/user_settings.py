"""ACL-3040: привязки к странам едут за юзером, а не живут на машине.

Билдер берёт страны из связей (`account_links.csv`) и помнит, из каких стран человек убрал аккаунт
(`builder_hidden`). Раньше это было только на машине, поэтому дома билдер показывал другой список, чем на
работе. Теперь оно сверяется с хабом (`GET/POST /v1/my-settings`).

ACL-3601: отметок «скрыт» больше нет — аккаунт добавлен или убран (`user_accounts.remove_accounts`). `hidden`
в ответе хаба пишут только старые версии, здесь он не читается и не шлётся. Убранное из страны — снятая связь
(`removed_at`) на хабе; местный список убранных повторяет эти строки.

Схема сверки трёхсторонняя, без перехвата мест записи. На машине лежит снимок
`settings_sync.json` — то состояние, о котором машина и хаб договорились в прошлый
раз. Сравнение «сейчас на машине» и «сейчас на хабе» со снимком даёт:

* что юзер поменял здесь (нужно отправить),
* что юзер поменял на другой машине (нужно применить).

Так в одном месте покрыты все способы изменить файлы: Remove, возврат, страна на
Home, Close страны. Нет сети или хаб ответил не так, как ждём: ничего не меняется
и снимок остаётся прежним, повтор при следующем событии.

ACL-3592: удаление в веб-версии не выводится из сравнения имён. В момент нажатия, пока карта и охват на
месте, из того же файла берутся строки хаба этого аккаунта в точном написании и кладутся в очередь (`pending`).
Сверка шлёт ровно их, пока хаб не примет. Если строку с тех пор переписали на хабе (другая
метка `updated_at`), человек вернул её на другой машине: из очереди она выбрасывается.

Поля `proxy_*` и `tracking_link` в этом обмене не участвуют.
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


def local_state() -> dict:
    """Привязки машины: {ключ-тройка: (имя, kind, value)}."""
    from src.web import account_links

    links: dict = {}
    for row in account_links.load():
        name = (row.get("account_name") or "").strip()
        if name:  # пустое имя — заглушка пустой страны, на хаб не идёт
            links.setdefault(_link_key(name, row["kind"], row["value"]), (name, row["kind"], row["value"]))
    return links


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


def _number(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def load_snapshot(email: str) -> dict:
    """Снимок прошлой сверки для этого юзера: {'links': set, 'etag': str, ...}. Чужой юзер — пусто.

    ``hub`` — строки хаба в его написании: [имя, kind, value, updated_at]. ``hub`` = None у файла прежней версии.
    ``seq`` растёт с каждым удалением. ``out`` — ключи «убран из страны», None пока их не сверяли (ACL-3601)."""
    data = _read_state()
    if str(data.get("email") or "") != email:
        data = {}
    return {"links": {tuple(x) for x in data.get("links") or [] if isinstance(x, list) and len(x) == 3},
            # ACL-3660: an ETag kept by an app that did not read `returned` is dropped once: the answer is read again.
            "etag": str(data.get("etag") or "") if data.get("returned") == 1 else "",
            "hub": _rows_of(data, "hub", 4) if isinstance(data.get("hub"), list) else None,
            "pending": _rows_of(data, "pending", 4),
            "out": {str(k) for k in data["out"]} if isinstance(data.get("out"), list) else None,
            "seq": _number(data.get("seq"))}


def has_snapshot(email: str) -> bool:
    """This person's settings were synced on this computer before."""
    return bool(email) and str(_read_state().get("email") or "") == email


def _write_state(body: dict) -> None:
    from config.paths import _atomic_write

    _atomic_write(_state_path(), json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8"))


def _save_snapshot(email: str, links: Iterable[tuple], etag: str, **rows) -> None:
    _write_state({"email": email, "etag": etag, "returned": 1, "links": sorted([list(x) for x in links]), **rows})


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
            _write_state({**state, "etag": "", "seq": _number(state.get("seq")) + 1})
        yield


def _hub_key(name: str, kind: str, value: str) -> tuple[str, str, str]:
    """The Hub ignores letter case and keeps the first spelling, so the queue is compared the same way."""
    return _link_key(name, kind, value)


def _without_pending(data: object, pending: list):
    """Ответ хаба таким, каким он станет после нашей очереди, и то, что из неё ещё надо отправить.

    Строка, которую хаб уже снял или которую переписали после нашего удаления, из очереди выпадает."""
    if not isinstance(data, dict) or not isinstance(data.get("links"), list):
        return data, [], []
    links, send, rows = [], [], []
    queued = {_hub_key(*p[:3]): p[3] for p in pending}

    def ours(stamp: str, now: str) -> bool:
        return not stamp or not now or stamp == now

    for r in data["links"]:
        if isinstance(r, dict) and not r.get("removed_at") \
                and all(isinstance(r.get(f), str) for f in ("account_name", "kind", "value")):
            row = (r["account_name"].strip(), r["kind"].strip().lower(), r["value"].strip())
            stamp = str(r.get("updated_at") or "")
            if _hub_key(*row) in queued and ours(queued[_hub_key(*row)], stamp):
                send.append(row)
                r = {**r, "removed_at": "pending"}
            else:
                rows.append([*row, stamp])
        links.append(r)
    return {**data, "links": links}, send, rows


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


def _post(http: Http, key: str, links: list[dict]) -> bool:
    from src.web.user_accounts import hub_url

    headers = {"Authorization": f"Bearer {key}", "User-Agent": "acl-dashboard", "Content-Type": "application/json"}
    for start in range(0, len(links), CHUNK):
        body = json.dumps({"links": links[start:start + CHUNK]}, ensure_ascii=False).encode("utf-8")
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
    """Ответ хаба -> (привязки {ключ: тройка}, убранное из стран {ключ: (имя, страна)}, имена всех строк хаба).
    None — ответ не тот."""
    from src.web import builder_hidden

    if not isinstance(data, dict) or not isinstance(data.get("links"), list):
        return None
    links: dict = {}
    out: dict = {}
    names: list[str] = []
    local = _local_name_in(_map_names())
    for r in data["links"]:
        if not isinstance(r, dict):
            continue
        name, kind, value = r.get("account_name"), r.get("kind"), r.get("value")
        if not all(isinstance(x, str) and x.strip() for x in (name, kind, value)):
            continue
        # ACL-3660: only a country row names the account; an asset row must not stop a country added later
        if kind.strip().lower() == "country":
            names.append(name)
        # ACL-3062: compared under the local row's name; the value keeps the hub's spelling for pushes
        if not r.get("removed_at"):
            links[_link_key(local(name), kind, value)] = (name.strip(), kind.strip().lower(), value.strip())
        elif kind.strip().lower() == "country":
            out[builder_hidden.key(value, local(name))] = (local(name), value.strip())
    # "Peru" and "PE" are one country in the Builder: an active link of either spelling means the account stands there.
    for name, kind, value in links.values():
        if kind == "country":
            out.pop(builder_hidden.key(value, local(name)), None)
    return links, out, names


def _returned(data: dict) -> dict:
    """ACL-3660: countries a later assignment brought back after a removal, as the Hub says:
    {key: (account, country)}."""
    from src.web import builder_hidden

    local = _local_name_in(_map_names())
    out = {}
    for r in data.get("returned") or []:
        if isinstance(r, dict) and all(isinstance(r.get(f), str) and r[f].strip() for f in ("account_name", "value")):
            name, country = local(r["account_name"]), r["value"].strip()
            out[builder_hidden.key(country, name)] = (name, country)
    return out


def _gone_here(email: str, snap: dict, before: dict, now: dict) -> set:
    """Countries taken off on this computer that the Hub may not know yet (ACL-3660): links gone since the last sync
    or since this one started, queued removals, and marks the last sync did not have."""
    from src.web import builder_hidden

    rows = [*((snap["links"] | set(before)) - set(now)),
            *(p[:3] for p in snap["pending"] + load_snapshot(email)["pending"])]
    return ({builder_hidden.key(value, name) for name, kind, value in rows if kind == "country"}
            | (set(_local_out()) - (snap.get("out") or set())))


def _bring_back(back: dict, remote: dict, now: dict, gone: set) -> dict:
    """ACL-3660: {link key: (account, "country", value)} - what `returned` names and the Hub has no active row for.
    A link that stands here is kept as it is; one taken off here, or of an account removed here, is left out."""
    from src.web import account_links, builder_hidden, user_accounts

    def countries(links: dict) -> dict:
        return {builder_hidden.key(value, name): (name, kind, value)
                for name, kind, value in links.values() if kind == "country"}

    local = _local_name_in(_map_names())
    on_hub = countries({k: (local(n), kind, v) for k, (n, kind, v) in remote.items()})
    standing = countries(now)
    removed = user_accounts.load_state()["removed"]
    groups = sorted((r["value"] for r in account_links.load() if r["kind"] == "country"), key=str.casefold)
    out = {}
    for key, (name, country) in back.items():
        if key in on_hub:
            continue
        row = standing.get(key)
        if row is None:
            if key in gone or user_accounts.hub_name(removed, name):
                continue
            # The spelling the country already has here, as `account_links.place` keeps one group.
            row = (name, "country", next((g for g in groups if account_links._same_country(country, g)), country))
        out[_link_key(*row)] = row
    return out


def _local_out() -> dict:
    """What this computer keeps as taken out of a country: {key: (account, country)}."""
    from src.web import builder_hidden

    items = builder_hidden._read_all().get(builder_hidden._buyer_key(_buyer()), {})  # noqa: SLF001
    out = {}
    for k, label in items.items():
        country = k.partition("|")[0]
        out[k] = (label, country.upper() if len(country) == 2 else country)
    return out


def _first_out(out: dict, links: dict, remote: dict) -> dict:
    """The first comparison of this list (ACL-3601). An entry an older version kept for an account that still stands
    in that country (here or on another computer) is dropped: taking it to the Hub would take the account off Home."""
    from src.web import builder_hidden

    standing = {builder_hidden.key(value, name) for name, kind, value in [*links.values(), *remote.values()]
                if kind == "country"}
    for k in [k for k in out if k in standing]:
        name, country = out.pop(k)
        builder_hidden.unhide(_buyer(), country, [name])
    return out


def sync(http: Http, key: str, email: str) -> dict:
    """Одна сверка. Не бросает. Возвращает {'changed': bool, 'touched': [имена строк хаба], 'status': str}.

    `touched` нужен расстановке стран по назначениям: аккаунт, про который хаб уже что-то знает
    (в том числе «снято с этой страны»), по назначению второй раз не ставится."""
    out = {"changed": False, "touched": [], "status": "skipped"}
    try:
        return _sync(http, key, email, out)
    except Exception:  # noqa: BLE001 - сверка не должна ронять синхронизацию аккаунтов
        log.info("User settings sync failed; local files were left as they were.")
        out["status"] = "error"
        return out


def _sync(http: Http, key: str, email: str, out: dict) -> dict:
    from src.web import account_links, builder_hidden

    if not email:
        return out
    with _state_lock():     # снимок и файлы машины — из одного момента
        snap = load_snapshot(email)
        links = local_state()
        taken = _local_out()
    pending = snap.get("pending") or []
    base_out = snap.get("out")
    unchanged_here = (set(links) == snap["links"] and base_out is not None and set(taken) == base_out
                      and not pending and snap.get("hub", []) is not None)
    status, hdrs, data = _get(http, key, snap["etag"] if unchanged_here else "")
    if status == 304 and unchanged_here:
        out["status"] = "not_modified"
        return out
    if status != 200:
        out["status"] = "unavailable"  # 404 (хаб ещё без миграции), 401, 5xx, нет ответа: молча пропускаем
        return out
    data, send, hub_rows = _without_pending(data, pending)
    parsed = _parse_remote(data)
    if parsed is None:
        out["status"] = "unavailable"
        return out
    r_links, r_out, names = parsed
    out["touched"] = names
    back = _returned(data)

    # ACL-3660: `returned` is a state, looked at on every full answer, not a change to apply once.
    bring: dict = {}
    if back:
        with _state_lock():
            here = local_state()
            bring = _bring_back(back, r_links, here, _gone_here(email, snap, links, here))

    pl = plan(set(links), snap["links"], set(r_links))
    if base_out is None:
        taken, base_out = _first_out(taken, links, r_links), set()
    po = plan(set(taken), base_out, set(r_out))
    # Очередь идёт первой: то, что человек с тех пор добавил обратно тем же написанием, ляжет поверх.
    push_links = ([{"account_name": n, "kind": kind, "value": value, "removed": True} for n, kind, value in send]
                  + [{"account_name": links[k][0], "kind": links[k][1], "value": links[k][2]}
                     for k in sorted(pl["push_add"])]
                  # Told in the same sync: a country closed here right after is then an ordinary removal.
                  + [{"account_name": bring[k][0], "kind": "country", "value": bring[k][2]}
                     for k in sorted(set(bring) - pl["push_add"])]
                  + [{"account_name": r_links[k][0], "kind": r_links[k][1], "value": r_links[k][2], "removed": True}
                     for k in sorted(pl["push_remove"])])
    gone = {_hub_key(x["account_name"], x["kind"], x["value"]) for x in push_links if x.get("removed")}
    # Out of a country the Hub never had a link for (the account was there by its statistics only).
    covered = {builder_hidden.key(x["value"], x["account_name"]) for x in push_links
               if x.get("removed") and x["kind"] == "country"}
    push_links += [{"account_name": name, "kind": "country", "value": country, "removed": True}
                   for k, (name, country) in sorted(taken.items()) if k in po["push_add"] and k not in covered]
    if push_links and not _post(http, key, push_links):
        out["status"] = "unavailable"  # не отправилось: снимок не трогаем, повтор в следующий раз
        return out

    hub_rows = ([r for r in hub_rows if _hub_key(*r[:3]) not in gone]
                + [[x["account_name"], x["kind"], x["value"], ""] for x in push_links if not x.get("removed")])
    pushed = bool(push_links)

    with _state_lock():
        now = load_snapshot(email)
        sent = [list(p) for p in pending]
        left = []
        for p in now.get("pending") or []:       # one queued row is forgotten per row that was sent
            sent.remove(p) if p in sent else left.append(p)
        if now.get("seq", 0) != snap.get("seq", 0):
            # Пока шёл запрос, человек что-то убрал: прочитанное устарело. Отправленное забываем, остальное —
            # следующей сверкой. Отправленная новая связь запоминается как согласованная: иначе убранная во время
            # запроса вернулась бы с хаба.
            state = _read_state()
            added = [list(k) for k in pl["push_add"] | set(bring) if list(k) not in (state.get("links") or [])]
            _write_state({**state, "email": email, "links": (state.get("links") or []) + added,
                          "pending": left, "etag": ""})
            out["status"] = "updated" if pushed else "not_modified"
            return out
        changed = False
        failed = False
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
            if k in bring:
                continue  # ACL-3660: still assigned
            if kind == "country":
                from src.web import builder_access

                builder_access.left_home([name], value)
            account_links.unlink(name, kind, value)
            new_links.discard(k)
            changed = True
        new_out = set(taken)
        for k in po["pull_add"]:
            name, country = r_out[k]
            builder_hidden.hide(buyer, country, [name])
            new_out.add(k)
            changed = True
        for k in po["pull_remove"]:
            name, country = taken[k]
            builder_hidden.unhide(buyer, country, [name])
            new_out.discard(k)
            changed = True
        if bring:  # ACL-3660: agreed even if taken off during the request, so that the next sync removes it on the Hub
            current = local_state()
            gone = _gone_here(email, snap, links, current)
            for k, (name, _kind, value) in bring.items():
                new_links.add(k)
                key = builder_hidden.key(value, name)
                if k not in current and key not in gone:
                    account_links.link(name, "country", value, buyer=buyer)
                    builder_hidden.unhide(buyer, value, [name])
                    new_out.discard(key)
                    changed = True

        # После своей отправки ETag устарел: следующая сверка возьмёт полный ответ.
        # Put back here with no link to send: the Hub keeps its removed row, and the key stays agreed so that the
        # next comparison does not take the account out again.
        new_out |= po["push_remove"] & set(r_out)

        _save_snapshot(email, new_links, "" if (pushed or failed) else str(hdrs.get("etag") or ""),
                       hub=hub_rows, out=sorted(new_out), seq=now.get("seq", 0), pending=left)
    out["changed"] = changed
    out["status"] = "updated" if (changed or pushed) else "not_modified"
    return out


def _buyer() -> str:
    try:
        from src.web.buyer import get_selected_cm

        return get_selected_cm()
    except Exception:  # noqa: BLE001
        return ""
