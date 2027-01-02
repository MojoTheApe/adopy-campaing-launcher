"""ACL-2899: аккаунты байера приходят с хаба, а не живут на машине.

Вход: токен Google (с правами на email) -> POST /v1/session -> ключ юзера.
Ключ лежит в хранилище секретов машины (token_vault), не в репозитории, не в
логах, не в телеметрии. Дальше GET /v1/my-accounts с ETag и слияние строк в
локальную карту аккаунтов.

Синхронизация только по событиям (открыли дашборд, вкладка снова видна):
ни таймеров, ни фонового цикла. Любая ошибка (нет сети, хаб лежит, нет ключа)
оставляет локальную карту как есть и отдаёт тихий статус, страница не падает.

С сервера читаем и только читаем: proxy_* и tracking_link никогда не уходят на хаб.
"""
from __future__ import annotations

import contextvars
import csv
import functools
import itertools
import json
import logging
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Iterable

from config import signed_in

log = logging.getLogger(__name__)

#: Поля строки, которые назначает сервер. Остальные колонки карты (proxy_*, tracking_link, buyer…) локальные.
SERVER_FIELDS = ("ad_account_id", "page_id", "page_name", "country", "multilogin_instance", "folder_id", "profile_id")

_KEY_FILE = signed_in.KEY_FILE
_STATE_FILE = "server_accounts.json"
_lock = threading.RLock()     # ACL-3639: `operational_auth.scope` пишет слот в карту и из-под этого замка
# ACL-3720: every read-change-write of the state file (`_STATE_FILE`), and of the removals waiting with it, is under this
# lock. Short: no network and no other of these locks is taken inside, except `_pending_lock`.
# Lock order: `_lock` (sync, also the map) -> `account_links._links_lock` -> `_state_lock` -> `_pending_lock`.
_state_lock = threading.RLock()
_changing_google = threading.Event()

#: http(method, url, headers, body_bytes|None) -> (status, headers_lowercase, parsed_json|None)
Http = Callable[[str, str, dict, "bytes | None"], tuple]


# -- адрес хаба и транспорт --------------------------------------------------

def hub_url() -> str:
    """ACL_HUB_URL, иначе тот же хаб, что у отправки журнала событий."""
    explicit = (os.environ.get("ACL_HUB_URL") or "").strip()
    if explicit:
        return explicit.rstrip("/")
    from src.acl_event_log.shipper import DEFAULT_URL

    return DEFAULT_URL.rstrip("/")


def _urllib_http(method: str, url: str, headers: dict, body: "bytes | None") -> tuple:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - адрес хаба из настроек
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp else b""
        hdrs = {k.lower(): v for k, v in (exc.headers or {}).items()}
        status = exc.code
    try:
        data = json.loads(raw.decode("utf-8")) if raw else None
    except ValueError:
        data = None
    return status, hdrs, data


# -- файлы машины ------------------------------------------------------------

def _local(name: str) -> Path:
    from config import paths

    return Path(paths.get_local_config_dir()) / name


def _own(name: str) -> Path:
    """ACL-3603: the same for a file of the signed-in person."""
    from config import paths

    return Path(paths.person_dir()) / name


def _load_json(path: Path, *, strict: bool = False) -> dict:
    """Нет файла или он испорчен - пусто. Занятый перечитываем (ACL-3749); `strict` - так и не прочитался: OSError."""
    from config.paths import _read_bytes_when_free

    try:
        data = json.loads(_read_bytes_when_free(path).decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except OSError as exc:
        if strict and not isinstance(exc, FileNotFoundError):
            raise
        return {}
    except ValueError:
        return {}


def _write_json(path: Path, data: dict) -> None:
    from config.paths import _atomic_write

    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def _read_key_record() -> dict:
    try:
        from config import token_vault
        value = json.loads(token_vault.read_secret_text(_local(_KEY_FILE)))
        return value if isinstance(value, dict) else {}
    except Exception:  # noqa: BLE001 - credential vault failures never authorize a request
        return {}


def _settle_computer(email: str = "", *, google: str = "") -> None:
    from config import paths
    from src.analysis_agent import connection_settings as cs

    if _web_child():
        return
    try:                                         # the email saved with the grant; Google is not asked
        google = google or email or cs.account_email(lambda: "")
        signed_in.settle(paths.get_local_config_dir(), email, google=google)
    except Exception:  # noqa: BLE001 - never a reason to refuse a sign-in or a sign-out; the next sync repeats it
        log.warning("The state of this computer before the update could not be kept.", exc_info=True)


def _write_key_record(record: dict) -> None:
    from config import token_vault

    path = _local(_KEY_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    _settle_computer()                           # the old record still says who worked here before this version
    signed_in.forget()
    try:
        token_vault.write_secret_text(path, json.dumps(record))
    finally:
        signed_in.forget()


def load_key() -> str:
    """The Hub key of the signed-in person (or the trusted Web child's). A request or a job pinned to somebody
    else (ACL-3603) gets none: work of one person is never sent as another."""
    record = _read_key_record()
    key = str(record.get("key") or "")
    if not key or _web_child():
        return key
    binding = record.get("google_binding")
    if _changing_google.is_set() or not binding or binding != _google_binding():
        return ""
    pinned = signed_in._SCOPE.get()
    return key if pinned is None or pinned == _email_of(key) else ""


def _save_key(key: str, *, binding: str = "") -> None:
    email = _email_of(key)
    _settle_computer(google=email)
    _write_key_record({"key": key, "google_binding": binding or _google_binding(), "email": email})
    _settle_computer(email)


def save_key_for(config_dir: "str | os.PathLike", key: str) -> Path:
    """ACL-3098: ключ юзера в папку настроек ребёнка веб-режима (тот же файл, что `_save_key`).

    Пишет шлюз: перед первым запуском ребёнка и при каждом свежем ключе от хаба. Только в
    `config_dir`; общий замок токенов — в папке настроек самого шлюза (`ACL_CONFIG_DIR` шлюза).
    """
    from config import token_vault

    path = Path(config_dir) / _KEY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    token_vault.write_secret_text(path, json.dumps({"key": str(key)}))
    return path


def _web_child() -> bool:
    return bool((os.environ.get("ACL_WEB_USER") or "").strip())


def local_map_available() -> bool:
    return not _changing_google.is_set()


def _forget_key(*, blocked: bool = False) -> None:
    """Drop the key. A refused key leaves the person signed in (their own cache stays on screen, no request is
    allowed); ``blocked`` - the Google sign-in itself is changing - leaves nobody."""
    record = _read_key_record()
    email = str(record.get("email") or _email_of(str(record.get("key") or "")))
    if blocked or not email:
        _write_key_record({"blocked": blocked})
        return
    _write_key_record({"email": email, "google_binding": record.get("google_binding") or ""})


def load_state() -> dict:
    """{'names': [...], 'etag': '...'}: какие аккаунты пришли с сервера и последний ETag."""
    state = _load_json(_own(_STATE_FILE), strict=True)      # ACL-3749: занятый файл не «пустой»: его перепишут
    names = state.get("names")
    removed = state.get("removed", state.get("sync_hidden"))
    placed = state.get("placed")
    return {"names": [n for n in names if isinstance(n, str)] if isinstance(names, list) else [],
            "etag": str(state.get("etag") or ""),
            # ACL-3601: accounts the Hub says this person removed (or had removed), and removals on the way there
            "removed": [n for n in removed if isinstance(n, str)] if isinstance(removed, list) else [],
            # Предложение войти заново уже показано на этой машине (один раз, не на каждую вкладку)
            "signin_prompted": bool(state.get("signin_prompted")),
            # ACL-3720: active names exactly as the last list of the Hub spelled them (`names` are map spellings)
            "hub": [n for n in state.get("hub") or [] if isinstance(n, str)],
            # ACL-3720: removed names saved as twins: the Hub listed both spellings when they were removed
            "twins": [n for n in state.get("twins") or [] if isinstance(n, str)],
            # ACL-2950: аккаунты, которым синхронизация уже определила страну на карте Home (ключи имён)
            "placed": [n for n in placed if isinstance(n, str)] if isinstance(placed, list) else []}


def _save_state(names: list[str], etag: str, removed: list[str] | None = None,
                signin_prompted: bool | None = None,
                placed: list[str] | None = None, hub: list[str] | None = None,
                twins: set[str] | None = None) -> None:
    with _state_lock:
        _write_state(names, etag, removed, signin_prompted, placed, hub, twins)


def _write_state(names, etag, removed, signin_prompted, placed, hub, twins) -> None:
    old = load_state()
    removed = old["removed"] if removed is None else removed
    # ACL-3720: no `hub` key until a list of the Hub was read: without it the next sync asks for the whole list.
    known = hub is not None or "hub" in _load_json(_own(_STATE_FILE), strict=True)
    _write_json(_own(_STATE_FILE), {
        "names": sorted(set(names), key=str.casefold), "etag": etag,
        "removed": sorted(set(removed), key=str.casefold),
        "twins": sorted(set(old["twins"] if twins is None else twins) & {_exact(n) for n in removed}),
        "signin_prompted": old["signin_prompted"] if signin_prompted is None else signin_prompted,
        "placed": sorted(set(old["placed"] if placed is None else placed)),
        **({"hub": sorted(set(old["hub"] if hub is None else hub))} if known else {}),
    })


# -- токен Google ------------------------------------------------------------


def _google_token_info() -> dict:
    from config import paths, token_vault

    info = json.loads(token_vault.read_secret_text(paths.get_google_oauth_token_path()))
    return info if isinstance(info, dict) else {}


def _google_binding() -> str:
    # The refresh grant survives access-token renewal. Store only its fingerprint alongside the key.
    try:
        return signed_in.grant_id(_google_token_info().get("refresh_token"))
    except Exception:  # noqa: BLE001 - an incomplete Google grant cannot authorize a Hub key
        return ""

def token_status() -> str:
    """'ok' | 'old_scopes' | 'none': есть ли у сохранённого токена права на email."""
    try:
        from src.analysis_agent import gsheet_accounts as ga

        info = _google_token_info()
    except Exception:  # noqa: BLE001
        return "none"
    if not info.get("refresh_token"):
        return "none"
    return "ok" if ga.token_has_identity_scopes(info) else "old_scopes"


def _google_access_token() -> str:
    """Свежий access-токен из сохранённого входа; пусто, если не получилось. В лог не пишется."""
    try:
        import google.auth.transport.requests
        from google.oauth2.credentials import Credentials

        from src.analysis_agent import gsheet_accounts as ga

        info = _google_token_info()
        creds = Credentials.from_authorized_user_info(info, ga.saved_token_scopes(info))
        if not creds.valid:
            creds.refresh(google.auth.transport.requests.Request())
        return creds.token or ""
    except Exception:  # noqa: BLE001
        return ""


# -- сессия ------------------------------------------------------------------

def open_session(http: Http, token_provider: Callable[[], str], *, expected_email: str = "") -> str:
    """Bind the Hub key to this Google grant, without publishing an old key on failure."""
    binding = _google_binding()
    google_token = token_provider() if binding else ""
    if not google_token:
        return ""
    body = json.dumps({"google_access_token": google_token}).encode("utf-8")
    try:
        status, _h, data = http("POST", hub_url() + "/v1/session",
                                {"Content-Type": "application/json", "User-Agent": "acl-dashboard"}, body)
    except Exception:  # noqa: BLE001 - нет сети
        log.info("User session: hub is unreachable.")
        return ""
    if status != 200 or not isinstance(data, dict) or not data.get("key"):
        log.info("User session was not opened (hub status %s).", status)
        return ""
    key = str(data["key"])
    email = _email_of(key)
    if not email or (expected_email and email != expected_email) or binding != _google_binding():
        return ""
    try:
        _save_key(key, binding=binding)
    except Exception:  # noqa: BLE001
        log.info("User session key could not be saved.")
        return ""
    return key


# -- слияние -----------------------------------------------------------------

NO_HUB = "Could not reach the ACL Hub. Try again."


def hub_did_not_answer() -> bool:
    """Nobody is signed in although the Google sign-in worked: only the Hub is missing."""
    return token_status() == "ok" and not signed_in.signed_in()


def change_desktop_google_session(*, sign_in: bool) -> dict:
    """Serialize the Google transition with sync and deny Hub requests until a new binding exists."""
    from src.analysis_agent import connection_settings as cs
    from src.web import my_buyers

    if _web_child():
        raise cs.SettingsError("Use your browser's work sign-in for this web workspace.")
    with _lock:
        _changing_google.set()
        try:
            _forget_key(blocked=True)
            my_buyers.forget_role()
            if not sign_in:
                return {"account": cs.sign_out()}
            cs.clear_account_email()
            applied = cs.sign_in()
            access = _google_access_token()
            email = cs._fetch_email(access).strip().lower() if access else ""
            if not email:
                raise cs.SettingsError("Google did not confirm the email of this account. Sign in again to retry.")
            _settle_computer(google=email)
            if not open_session(_urllib_http, lambda: access, expected_email=email):
                _write_key_record({"blocked": True, "waiting": email})
                raise cs.SettingsError(NO_HUB)
            cs.remember_account_email(email)
            return {**applied, "account": {"signed_in": True, "email": email}}
        finally:
            _changing_google.clear()


def _name_key(name: str) -> str:
    return " ".join(str(name or "").split()).casefold()


def _exact(name: str) -> str:
    """One spelling of a name: letter case aside, spaces as they are (unlike `_name_key`)."""
    return str(name or "").strip().casefold()


def _twin_marks(new: Iterable[str], *lists: "list[str]") -> set[str]:
    """ACL-3720: the saved twin marks with those for the names `new`, removed just now; `lists` are Hub lists."""
    marks = set(load_state()["twins"])
    known = {_name_key(n) for n in marks}
    for names in lists:
        spellings = {_exact(n) for n in names}
        keys = [_name_key(n) for n in spellings]
        known |= {k for k in keys if keys.count(k) > 1}
    return marks | {_exact(n) for n in new if _name_key(n) in known}


def _rule_split(name: str):
    from src.analysis_agent.account_names import rule_split

    return rule_split(name)


def _ident(field: str, value) -> str:
    text = str(value or "").strip()
    return text.lower().removeprefix("act_") if field == "ad_account_id" else text


def merge_into_map(accounts: list[dict], state_names: list[str], *, map_path: Path | None = None,
                   keep: Iterable[str] = ()) -> dict:
    """Слить строки сервера в локальную карту и назвать снятые.

    Сервер выигрывает по непустым полям; локальные (proxy_*, tracking_link…) не трогаем.
    Аккаунт, которого нет в списке серверных, а на машине добавлен вручную, не меняется,
    кроме случая, когда сервер сам назначил такое же имя. Возвращает {changed, names, removed}.
    ACL-3245: `keep` — имена из очереди на хаб (добавлены здесь, хаб их ещё не принял): снятие на хабе их не убирает.
    ACL-3601: a removed row stays in the map with what only this computer knows (proxy, tracking link); `removed`
    keeps it out of every list until the person adds it again.
    """
    from config.paths import get_ad_account_map_path, write_csv_atomic

    path = map_path or Path(get_ad_account_map_path())
    rows: list[dict] = []
    columns: list[str] = []
    if path.is_file():
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
            columns = list(reader.fieldnames or [])
    for col in ("account_name", *SERVER_FIELDS):
        if col not in columns:
            columns.append(col)

    # ACL-3710: a row is its own only by `same_name_row`; rows that differ by spaces are other accounts.
    by_name: dict[str, dict] = {}
    for row in rows:
        by_name.setdefault(str(row.get("account_name") or "").strip(), row)
    own_names = list(by_name)
    spaced = {_name_key(n) for n in own_names}
    assigned = {str(a.get("account_name") or "").strip() for a in accounts if not a.get("removed_at")}
    # ACL-3062: the hub may call an account by its other name under an explicit rule (`FacebookMKTOBFM…` for
    # `KLD_BFM_…`). It is the same row, never a second one.
    from src.meta_campaign_agent.ad_account_map import map_name_for, same_name_row

    row_names = [str(r.get("account_name") or "").strip() for r in rows]

    def _resolve(name: str):
        """(row, via_rule): the row of ``name`` — its own, else the single rule-equal one."""
        own = same_name_row(own_names, name)
        if own:
            # A row the Hub list names exactly is that account's, not the one of a differently spaced name.
            return (None, False) if own != name and own in assigned else (by_name[own], False)
        if _name_key(name) in spaced:
            return None, False
        if _web_child() and not _rule_split(name):
            return None, False      # ACL-3498: in Web "Elf191 PE" may be another account than "Elf191": a row of its own
        alias = map_name_for(row_names, name)
        return (by_name.get(alias), True) if alias else (None, False)

    known = {_name_key(n) for n in state_names}
    known |= {_name_key(r.get("account_name")) for n in state_names for r in [_resolve(n)[0]] if r is not None}
    names = {_name_key(n): n for n in state_names}
    keep = list(keep)
    kept = {_name_key(n) for n in keep}
    kept |= {_name_key(r.get("account_name")) for n in keep for r in [_resolve(n)[0]] if r is not None}
    changed = False
    gone: list[str] = []
    there: list[str] = []

    for acc in accounts:
        name = str(acc.get("account_name") or "").strip()
        key = _name_key(name)
        if not key:
            continue
        removed = bool(acc.get("removed_at"))
        row, via_rule = _resolve(name)
        if removed:
            names_of_row = {key} | ({_name_key(row.get("account_name"))} if row is not None else set())
            if not names_of_row & kept:
                gone.extend([name] + ([row.get("account_name")] if row is not None else []))
            continue
        if row is None and _name_key(name) in spaced and not same_name_row(own_names, name):
            log.warning("ACL-3710: hub account %s matches more than one map row; nothing was written", name)
            continue
        if row is None and _rule_split(name) and any(_rule_split(n) == _rule_split(name) for n in row_names):
            log.warning("ACL-3062: hub account %s matches more than one map row; it was not added", name)
            continue
        if via_rule and any(
                str(acc.get(f) or "").strip() and str(row.get(f) or "").strip()
                and _ident(f, acc.get(f)) != _ident(f, row.get(f)) for f in ("ad_account_id", "profile_id")):
            log.warning("ACL-3062: hub account %s names another ad account or profile than map row %s; "
                        "the row was not changed", name, row.get("account_name"))
            continue
        if row is None:
            row = {c: "" for c in columns}
            row["account_name"] = name
            rows.append(row)
            by_name[name] = row
            own_names.append(name)
            spaced.add(key)
            changed = True
        for field in SERVER_FIELDS:
            val = str(acc.get(field) or "").strip()
            # Пустое серверное поле (в т.ч. profile_id) локальное значение не стирает
            if val and (row.get(field) or "") != val:
                row[field] = val
                changed = True
        names[key] = row.get("account_name") or name
        there.extend([name, names[key]])

    if changed:
        write_csv_atomic(path, columns, rows)
    active = {_exact(n) for n in there}             # the other name of an account that is still assigned wins
    removed = list({_exact(n): n for n in gone if n and _exact(n) not in active}.values())
    for label in removed:
        if _name_key(label) in known:
            names.setdefault(_name_key(label), label)
    return {"changed": changed, "names": list(names.values()), "removed": removed}


# -- ACL-2950: страна синхронизированного аккаунта на карте Home -----------------

MAX_COUNTRY_LEN = 60


def _clean_country(value: object) -> str:
    """Страна из карты: одиночные пробелы, без невидимых символов. '' — писать нельзя."""
    import unicodedata

    text = "".join(ch for ch in str(value or "") if unicodedata.category(ch) != "Cf")
    text = " ".join(text.split())
    if not text or len(text) > MAX_COUNTRY_LEN or text[0] in "=+-@":
        return ""
    if any(unicodedata.category(ch) == "Cc" for ch in text):
        return ""
    return text


def place_countries(names: list[str], done: "Iterable[str]" = (), *,
                    map_path: Path | None = None) -> dict:
    """Поставить синхронизированные аккаунты в их страну на карте Home (хранилище связей).

    Карта хранит страну в одной колонке, а Home группирует по связям: без записи в связи аккаунт
    лежит в «Available accounts». Каждый аккаунт ставится один раз: ключи уже обработанных (`done`,
    в файле состояния) пропускаются, иначе ручное снятие аккаунта со страны или Close на Home
    отменялось бы следующей синхронизацией. Пока список пуст (первая синхронизация после выпуска),
    подтягиваются и аккаунты, синхронизированные раньше. Правила:
    аккаунт, уже стоящий в любой стране, не трогаем (ручная расстановка главнее), связи не удаляем;
    написание страны берём из уже существующей группы (KW и Kuwait — одна группа), иначе как в карте;
    убранные не ставим. Все новые связи пишутся одним разом.
    Не бросает: сбой записи — заметка по аккаунтам, синхронизация идёт дальше (повтор в следующий раз).
    Возвращает {placed: [...], failed: {имя: заметка}, handled: [ключи]}.
    """
    out: dict = {"placed": [], "failed": {}, "handled": []}
    try:
        from config.paths import get_ad_account_map_path
        from src.web import account_links
        from src.web.buyer import get_selected_cm
        from src.web.user_assign import name_key

        path = map_path or Path(get_ad_account_map_path())
        if not names or not path.is_file():
            return out
        skip = removed_keys() | set(done)
        wanted = {name_key(n) for n in names if not is_removed(n, skip) and name_key(n) not in skip}
        if not wanted:
            return out
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        with account_links._links_lock:
            if not account_links.links_path().exists():
                # Файл создаст эта запись; без посева страны, выставленные в карте вручную, потом не посеялись бы.
                # Аккаунты хаба посев не трогает: их ставят правила ниже.
                account_links.seed_from_account_map(exclude=names)
            try:
                links = account_links.load()
            except Exception:  # noqa: BLE001 - файл связей испорчен или не читается
                out["failed"]["(links file)"] = "could not be read; countries were not placed"
                return out
            placed = {name_key(r["account_name"]) for r in links if r["kind"] == "country" and r["account_name"]}
            groups = [r["value"] for r in links if r["kind"] == "country"]
            buyer = get_selected_cm()
            seen: set[str] = set()
            todo: list[tuple[str, str, str]] = []
            for row in rows:
                name = str(row.get("account_name") or "").strip()
                key = name_key(name)
                if not key or key not in wanted or key in seen:
                    continue
                seen.add(key)
                if key in placed:
                    out["handled"].append(key)       # уже стоит в стране (в том числе поставлен вручную)
                    continue
                country = _clean_country(row.get("country"))
                if not country:
                    if str(row.get("country") or "").strip():
                        out["failed"][name] = "country is not usable"
                    continue
                value = next((g for g in sorted(groups, key=str.casefold)
                              if account_links._same_country(country, g)), country)
                if all(value.casefold() != g.casefold() for g in groups):
                    groups.append(value)
                todo.append((name, value, key))
            if todo:
                try:
                    account_links.link_many([(n, v) for n, v, _ in todo], buyer=buyer)
                except Exception:  # noqa: BLE001 - файл связей занят или только для чтения
                    for n, _, _ in todo:
                        out["failed"][n] = "could not be placed under its country"
                    return out
                out["placed"] = [n for n, _, _ in todo]
                out["handled"].extend(k for _, _, k in todo)
    except Exception:  # noqa: BLE001 - расстановка стран не должна ронять синхронизацию
        log.info("User accounts: countries were not placed.")
        out["failed"].setdefault("(links file)", "countries were not placed")
    return out


#: The one-time change of ACL-3603 is not finished.
STILL_WAITING = ("Some accounts of this computer are still waiting: the ACL Hub did not answer. "
                 "ACL tries again when you come back to this page.")


def _settings_step(http: Http, key: str, waits: bool = False) -> dict:
    """ACL-3040: сверка привязок юзера с хабом. Не бросает; нет ответа — ничего не меняется.

    `waits` - the one-time change is not finished. A first comparison now would send the countries of the older
    version as new ones, also those the person removed on another computer."""
    try:
        from src.web import user_settings

        if waits and not user_settings.has_snapshot(_email_of(key)):
            return {"changed": False, "touched": [], "status": "skipped"}
        return user_settings.sync(http, key, _email_of(key))
    except Exception:  # noqa: BLE001
        log.info("User settings step failed.")
        return {"changed": False, "touched": [], "status": "error"}


def _place_and_remember(out: dict, names: list[str], state: dict,
                        settings: "dict | None" = None, tell: "Callable[[], object] | None" = None) -> None:
    """Расстановка стран после синхронизации: результат в ответ, обработанные ключи в файл состояния.

    ACL-3651: `tell` - one more settings sync, so the Hub has the countries placed here before the person can take
    one off. A removal of a country the Hub never had is not sent, and the assignment would keep showing it to others.

    ACL-3040: аккаунты, про которые хаб уже хранит привязки (в том числе снятые), по назначению
    не ставятся: иначе страна, убранная юзером на другой машине, вернулась бы здесь."""
    before = set(state["placed"])
    if settings:
        if settings.get("changed"):
            out["changed"] = True
        from src.web.user_assign import name_key

        known = [name_key(n) for n in settings.get("touched") or []]
        state = {**state, "placed": [*state["placed"], *known]}
    placement = place_countries(names, state["placed"])
    if placement["placed"]:
        out["placed"] = len(placement["placed"])
        out["changed"] = True
    if placement["failed"]:
        out["place_notes"] = placement["failed"]
    # ACL-3651: also what the Hub named and nothing was placed for. The next sync gets "not modified" without the names,
    # and a country the person took off on another computer would be placed here again.
    placed = [*state["placed"], *placement["handled"]]
    if set(placed) - before:
        with _state_lock:       # ACL-3720: a removal made meanwhile keeps its empty etag and its names
            current = load_state()
            _save_state(current["names"], current["etag"], placed=[*current["placed"], *placed])
    if placement["placed"] and tell and settings and settings.get("status") in ("updated", "not_modified"):
        tell()


# -- главный вход ------------------------------------------------------------

def sync(http: Http | None = None, token_provider: Callable[[], str] | None = None, *, retry: bool = False) -> dict:
    """Одна синхронизация. Не бросает: всегда словарь со status.
    `retry` - the person asked to finish the sign-in the Hub did not answer.

    status: 'updated' | 'not_modified' | 'signin_required' | 'not_signed_in' | 'offline' | 'no_session' | 'not_kept'
    """
    http = http or _urllib_http
    token_provider = token_provider or _google_access_token
    if not _lock.acquire(blocking=False):
        return {"ok": True, "status": "busy", "changed": False}
    try:
        with signed_in.person_scope(None):       # ACL-3603: a sync is always about whoever is signed in now
            return {**_sync_locked(http, token_provider, retry), **page_person()}
    except signed_in.NotKept as exc:             # ACL-3603: nothing is changed before the copy is made
        log.warning("The state of this computer before the update could not be kept: %s", exc)
        return {"ok": True, "status": "not_kept", "changed": False,
                "message": f"Your accounts were not updated: {exc} ACL tries again when you come back to this page."}
    except Exception:  # noqa: BLE001 - в страницу ничего не пробрасываем
        log.info("User accounts sync failed.")
        return {"ok": True, "status": "offline", "changed": False}
    finally:
        _lock.release()


def page_person() -> dict:
    """ACL-3603: whose files the answer is about; a page built for somebody else reloads. Nothing in Web."""
    return {} if _web_child() else {"person": signed_in.tag()}


def sync_soon() -> None:
    """ACL-3603: a change made by a person goes to the Hub right away, not when the page is opened again."""
    if not signed_in.signed_in():
        return

    def work() -> None:
        with _lock:                              # wait for a running sync: it may have read the files before the change
            pass
        sync()

    threading.Thread(target=work, name="acl-hub-save", daemon=True).start()


def _sync_locked(http: Http, token_provider: Callable[[], str], retry: bool = False) -> dict:
    if _web_child():
        # ACL-3098 B2: в веб-режиме Google на этом ПК нет — ключ кладёт шлюз после проверки Access.
        return _sync_with_key(http, load_key(), web=True, token_provider=token_provider)
    scope = token_status()
    if scope == "old_scopes":
        # Ревью ACL-2899: предложение войти заново — ровно один раз на машину, флаг в server_accounts.json
        with _state_lock:
            state = load_state()
            prompt = not state["signin_prompted"]
            if prompt:
                _save_state(state["names"], state["etag"], signin_prompted=True)
        return {"ok": True, "status": "signin_required", "changed": False, "prompt": prompt,
                "message": "Sign in with Google again to get your accounts."}
    if scope == "none":
        return {"ok": True, "status": "not_signed_in", "changed": False}

    record = _read_key_record()
    waiting = str(record.get("waiting") or "") if retry else ""
    if record.get("blocked") and not waiting:
        return {"ok": True, "status": "signin_required", "changed": False}
    key = load_key() or open_session(http, token_provider, expected_email=waiting)
    return _sync_with_key(http, key, web=False, token_provider=token_provider)


def _sync_with_key(http: Http, key: str, *, web: bool, token_provider: Callable[[], str]) -> dict:
    if not key:
        return {"ok": True, "status": "web_key_expired" if web else "no_session", "changed": False}

    from src.web import hub_fill

    mark = next(_order)                          # removals made from here on are newer than anything read below
    state = load_state()
    # ACL-3720: after an update the Hub spellings are not known yet; "not modified" would keep it so.
    unread = "hub" not in _load_json(_own(_STATE_FILE))
    etag = "" if unread or (not web and hub_fill.map_changed()) else state["etag"]
    for attempt in (0, 1):
        try:
            status, hdrs, data = _get_my_accounts(http, key, etag)
        except Exception:  # noqa: BLE001
            log.info("User accounts: hub is unreachable.")
            return {"ok": True, "status": "offline", "changed": False}
        if status == 401 and web:
            # Ключ просрочен: новый выдаст шлюз на следующем проверенном запросе. Google тут не открываем.
            return {"ok": True, "status": "web_key_expired", "changed": False}
        if status == 401 and attempt == 0:
            _forget_key()  # ключ просрочен или юзер отключён: один новый вход и повтор
            key = open_session(http, token_provider)
            if not key:
                return {"ok": True, "status": "no_session", "changed": False}
            continue
        break
    if status in (200, 304) and not web:
        from src.web import account_move

        told = account_move.leave_signed_out(_email_of(key), data)
        moved = account_move.run(http, key, told)      # ACL-3603: one time per computer, for the accounts it already had
        if moved:
            state = load_state()
            status, hdrs, data = _get_my_accounts(http, key, "")
    waits = not web and account_move.waits(_email_of(key))
    if status in (200, 304):
        _ensure_library(http, key)  # ACL-2915: вход в Google подключает и общую библиотеку
        # A Web workspace may have retained Desktop self-add proposals. Keep them
        # on disk; only the reviewed named Hub assignment workflow may import them.
        # ACL-3601: removals first, so the list read below already has them.
        if flush_removals(http, key)["sent"] and status == 200:
            again = _get_my_accounts(http, key, "")
            status, hdrs, data = again if again[0] == 200 else (status, {}, data)
        if web:
            pending = [r["account_name"] for r in load_pending(_email_of(key))]
            flushed = {"queued": pending, "sent": 0, "left": pending, "taken": [], "refused": 0}
        else:
            flushed = _flush_step(http, key)
            if status == 200 and flushed["sent"]:
                # The list was read before these rows were sent: read it again, or it would undo them here.
                again = _get_my_accounts(http, key, "")
                status, hdrs, data = again if again[0] == 200 else (status, {}, data)
    if status == 304:
        # ACL-2950: страны ставим и когда список не менялся: так подтягиваются аккаунты, синхронизированные раньше
        out = {"ok": True, "status": "not_modified", "changed": False, **_flush_out(flushed)}
        if waits:
            out["message"] = STILL_WAITING
        settings = _settings_step(http, key, waits)
        _place_and_remember(out, state["names"], state, settings,
                            lambda: _settings_step(http, key, waits))
        return out
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        log.info("User accounts: hub answered %s.", status)
        return {"ok": True, "status": "offline" if status >= 500 or status == 0 else "no_session", "changed": False}

    completed = web or account_move.complete_offered(http, key, data["accounts"])
    filled = True if web else hub_fill.run(http, key, data["accounts"], report=moved)
    if not filled or not completed:
        hdrs = {}                                # read the whole list next time: some fields still have to be sent
    result = merge_into_map(_with_unsent(data["accounts"], key, web, mark), state["names"], keep=flushed["queued"])
    if not web:
        hub_fill.remember_map()
    # A removal stays until the person adds the account again: also one the Hub never had a row for (statistics
    # only, another spelling). What is assigned on the Hub now (re-added on another computer) is listed again.
    listed = [str(a.get("account_name") or "").strip() for a in data["accounts"]
              if isinstance(a, dict) and not a.get("removed_at")]
    with _state_lock:       # ACL-3720: nobody removes or restores between this read and the write
        now = load_state()["removed"]                # the person may have removed or added while the list was read
        waiting = pending_removals(_email_of(key)) + [n for n in now if _gone_for_list(me(), n, mark)]
        before = {_exact(n) for n in now}
        marks = _twin_marks([n for n in result["removed"] + waiting if _exact(n) not in before], state["hub"], listed)

        def among(names: "list[str]"):  # ACL-3720: a saved twin is its exact spelling; any other name ignores spaces
            exact, keys = {_exact(n) for n in names}, {_name_key(n) for n in names}
            return lambda n: _exact(n) in exact if _exact(n) in marks else _name_key(n) in keys

        active, leaving = among(listed), among(waiting)
        kept = [n for n in now if not active(n)]
        removed = list({_exact(n): n for n in kept + result["removed"] + waiting if not active(n) or leaving(n)}.values())
        changed = result["changed"] or {_exact(n) for n in removed} != {_exact(n) for n in state["removed"]}
        _save_state(result["names"], str(hdrs.get("etag") or ""), removed=removed, hub=listed, twins=marks)
    out = {"ok": True, "status": "updated", "changed": changed, "removed": len(removed), **_flush_out(flushed)}
    if waits or not completed:
        out["message"] = STILL_WAITING
    settings = _settings_step(http, key, waits)
    _place_and_remember(out, result["names"], state, settings,
                        lambda: _settings_step(http, key, waits))
    return out


def _with_unsent(accounts: list, key: str, web: bool, mark: int) -> list[dict]:
    """The Hub list with this person's changes that are still waiting: they win until the Hub has them."""
    accounts = [a for a in accounts if isinstance(a, dict)]
    names = [str(a.get("account_name") or "").strip() for a in accounts]
    # ACL-3720: a waiting change belongs only to the account it would be sent to (`listed_as`), never to a twin.
    active = [n for n, a in zip(names, accounts) if not a.get("removed_at")]
    waiting: dict = {}
    for r in [] if web else load_pending(_email_of(key)):
        if target := listed_as(active, r["account_name"].strip()):
            changed = {f: v for f, v in r.items() if f in SERVER_FIELDS}
            own = _exact(target) == _exact(r["account_name"])           # the exact spelling wins
            waiting[_exact(target)] = ({**waiting.get(_exact(target), {}), **changed} if own
                                       else {**changed, **waiting.get(_exact(target), {})})
    leaving = pending_removals(_email_of(key)) + [n for n in load_state()["removed"] if _gone_for_list(me(), n, mark)]
    left = meant(names, leaving)
    return [{**a, **waiting.get(_exact(name), {}), **({"removed_at": "pending"} if name in left else {})}
            for name, a in zip(names, accounts)]


def _flush_step(http: Http, key: str) -> dict:
    """ACL-3245: очередь Add на хаб — до слияния, чтобы снятие на хабе не спрятало только что добавленное."""
    try:
        return flush_pending(http, key)
    except PendingSaveError:
        raise                   # ACL-3749: очередь не прочиталась - без неё список не сливаем
    except Exception:  # noqa: BLE001 - очередь остаётся в файле, следующая синхронизация повторит
        log.warning("Hub add: sending queued accounts failed.", exc_info=True)
        try:
            left = [r["account_name"] for r in load_pending(_email_of(key))]
        except Exception:  # noqa: BLE001
            left = []
        return {"queued": left, "sent": 0, "left": left, "taken": [], "refused": 0}


def _flush_out(flushed: dict) -> dict:
    out = {}
    if flushed.get("sent"):
        out["pending_sent"] = flushed["sent"]
    if flushed.get("left"):
        out["pending_left"] = len(flushed["left"])
    if flushed.get("taken"):
        out["pending_taken"] = flushed["taken"]
    if flushed.get("refused"):
        out["pending_refused"] = flushed["refused"]
    return out


def _ensure_library(http: Http, key: str) -> None:
    """ACL-2915: если на машине нет токена общей библиотеки, взять его у хаба и подключить.

    Тот же путь, что у кнопки Connect (проверка одним чтением, сохранение в настройки машины,
    добавление недостающего с этой машины: ничего не перезаписывается и не удаляется), плюс
    шаблоны форм. Уже стоящий токен не заменяется. Тихо: любой сбой повторится при следующей
    синхронизации. Токен не пишется ни в лог, ни в ответ страницы: наружу только факт подключения."""
    if _web_child():
        return
    if (os.environ.get("ACL_LIBRARY_TOKEN") or "").strip():
        # Токен уже есть. Если прошлое подключение донесло не всё, добираем недостающее (ревью ACL-2915).
        try:
            from src.analysis_agent import team_library_connect as tlc

            if tlc.retry_pending():
                log.info("Team library: items left over from the first connect were added.")
        except Exception:  # noqa: BLE001
            log.info("Team library: retrying the left-over items did not finish; it will be tried again.")
        return
    try:
        status, _h, data = http("GET", hub_url() + "/v1/library-access",
                                {"Authorization": f"Bearer {key}", "User-Agent": "acl-dashboard"}, None)
    except Exception:  # noqa: BLE001 - нет сети
        return
    if status != 200 or not isinstance(data, dict):
        log.info("Team library auto-connect: hub answered %s.", status)
        return
    token, repo = data.get("token"), data.get("repo")
    if not isinstance(token, str) or not isinstance(repo, str) or not token.strip() or not repo.strip():
        return
    try:
        from src.analysis_agent import team_library_connect as tlc

        tlc.connect(token, repo=repo, kinds=tlc.AUTO_CONNECT_KINDS)
        log.info("Team library connected from the hub.")
    except Exception:  # noqa: BLE001 - ConnectError и прочее: без текста ошибки, он мог бы нести значение
        log.info("Team library auto-connect did not finish; it will be retried.")


def _get_my_accounts(http: Http, key: str, etag: str) -> tuple:
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "acl-dashboard"}
    if etag:
        headers["If-None-Match"] = etag
    return http("GET", hub_url() + "/v1/my-accounts", headers, None)


def _email_of(key: str) -> str:
    """Email из ключа юзера <email>.<exp>.<hmac>; пусто, если ключ не такого вида."""
    return signed_in.email_of(key)


# -- ACL-3245: «Add accounts to my map» пишет и в хаб -----------------------
#
# Файл hub_pending_adds.json в папке настроек машины:
#   by_email:  {почта: [строки]} — добавлены здесь, хаб их ещё не принял ("" — добавлены до входа в хаб);
#   attention: {почта: [{account_name, by_name?, reason}]} — досылка дала окончательный ответ, который юзер
#              ещё не видел (аккаунт у другого байера, хаб отказал). Блок Add показывает их один раз.

#: Поля строки, которые принимает хаб (ACL-3603: и подключение). proxy_*, tracking_link и прочие локальные колонки не уходят.
ADD_FIELDS = ("account_name", *SERVER_FIELDS)
#: Метка строки очереди: человек изменил аккаунт, который на хабе уже есть. На хаб не уходит.
EDIT = "edit"
_PENDING_FILE = "hub_pending_adds.json"
#: The Hub takes this many removals in one request.
REMOVE_PART = 500
_pending_lock = threading.RLock()     # ACL-3749: испорченный файл откладывается под ним, читатели бывают и внутри
#: Ответы хаба, после которых строку стоит слать снова: сеть, перегрузка, ключ просрочен (синхронизация его
#: обновит), адреса ещё нет на хабе (хаб не обновлён).
_RETRY_STATUSES = (0, 401, 404, 405, 408, 429)
#: Rows added while nobody was signed in: they are nobody's and are never sent (ACL-3603).
UNSIGNED = ""
#: Notes about accounts left on this computer: they stay until the person adds or dismisses them.
OFFERED = ("signed_out", "unlisted")
#: The same rows after a signed-in person was told about them, until they leave the list they were written into.
_TOLD = signed_in.SIGNED_OUT


class PendingSaveError(Exception):
    """Очередь на хаб не записалась на диск."""


def _add_row(row: dict) -> dict:
    out = {"account_name": " ".join(str(row.get("account_name") or "").split())}
    for field in ADD_FIELDS[1:]:
        val = str(row.get(field) or "").strip()
        if val:
            out[field] = val
    return out


def hub_name(names: Iterable[str], name: str) -> str:
    """How the Hub list spells this account: its own name, or its other name under an explicit rule (ACL-3062)."""
    from src.meta_campaign_agent.ad_account_map import map_name_for

    found = map_name_for(list(names), name)
    if not found or _name_key(found) == _name_key(name):
        return found
    return found if _rule_split(found) and _rule_split(found) == _rule_split(name) else ""


def _parse_pending(path: Path) -> dict:
    """Нет файла - пусто; ValueError - содержимое испорчено; OSError - не прочитался и после повторов."""
    from config.paths import _read_bytes_when_free

    try:
        data = json.loads(_read_bytes_when_free(path).decode("utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("bad shape")
    return data


def _read_pending_file() -> dict:
    """Содержимое файла очереди. Битый файл не затирается молча: он сохраняется рядом как .bad.

    ACL-3749: занятый файл не битый и не пустой. Не прочитался (или битый не отложился) - PendingSaveError:
    по такой «пустой» очереди никто ничего не отправит и не перепишет."""
    path = _local(_PENDING_FILE)
    try:
        try:
            return _parse_pending(path)
        except ValueError:
            pass
        with _pending_lock:
            try:
                return _parse_pending(path)     # другой поток мог только что записать целый
            except ValueError:
                path.replace(path.with_suffix(".bad"))
                log.warning("Hub add: the queue file was broken; it was kept as %s.", path.with_suffix(".bad").name)
                return {}
    except OSError as exc:
        log.warning("Hub add: the queue file is busy or cannot be read (%s).", type(exc).__name__)
        raise PendingSaveError(str(exc)) from exc


def _rows_by_owner(data: dict, field: str) -> dict:
    block = data.get(field)
    if not isinstance(block, dict):
        return {}
    return {str(e): [r for r in rows if isinstance(r, dict) and str(r.get("account_name") or "").strip()]
            for e, rows in block.items() if isinstance(rows, list)}


def _write_pending_file(by_email: dict, attention: dict, removes: "dict | None" = None) -> None:
    if removes is None:
        removes = _read_pending_file().get("removes")
    try:
        _write_json(_local(_PENDING_FILE), {"by_email": {e: r for e, r in by_email.items() if r},
                                            "attention": {e: r for e, r in attention.items() if r},
                                            "removes": {e: r for e, r in (removes or {}).items() if r}})
    except OSError as exc:
        raise PendingSaveError(str(exc)) from exc


def load_pending(email: str) -> list[dict]:
    """Строки этого юзера, которых хаб ещё не принял. В Web папка одного человека: там и строки без почты его."""
    everything = _rows_by_owner(_read_pending_file(), "by_email")
    owners = ([UNSIGNED] if _web_child() else []) + ([email.lower()] if email else [])
    return list({_exact(r["account_name"]): r for owner in owners for r in everything.get(owner, [])}.values())


def added_signed_out() -> tuple[list[str], set[str]]:
    """Rows added while nobody was signed in: names nobody was told about yet, and the keys of all of them."""
    everything = _rows_by_owner(_read_pending_file(), "by_email")
    new = [r["account_name"] for r in everything.get(UNSIGNED, [])]
    return new, {_name_key(n) for n in new} | {_name_key(r["account_name"]) for r in everything.get(_TOLD, [])}


def settle_signed_out(*, gone: bool, me: str = "") -> None:
    """The person `me` was told about them; `gone` - they also left the list, so nothing has to be remembered."""
    with _pending_lock:
        data = _read_pending_file()
        by_email = _rows_by_owner(data, "by_email")
        rows = by_email.pop(_TOLD, []) + by_email.pop(UNSIGNED, [])
        told: dict = {}                          # everybody is told once, whatever they answer
        for r in rows:
            told.setdefault(_name_key(r["account_name"]), {me}).update(r.get("told") or [])
        if not gone:
            by_email[_TOLD] = [{**r, "told": sorted(told[k])}
                               for k, r in {_name_key(r["account_name"]): r for r in rows}.items()]
        _write_pending_file(by_email, _rows_by_owner(data, "attention"))


#: ACL-3733: the order taken before the rows of the running job were read; `add_to_hub` judges them by it.
_read_at: "contextvars.ContextVar[int | None]" = contextvars.ContextVar("acl_read_at", default=None)


def read_at(mark: int, job: Callable, *args, **kwargs):
    """Run `job` as one whose rows were read at order `mark`."""
    token = _read_at.set(mark)
    try:
        return job(*args, **kwargs)
    finally:
        _read_at.reset(token)


def reads_rows(job: Callable) -> Callable:
    """A job that reads rows and adds them to the Hub later: a change queued after it started is newer than them."""
    @functools.wraps(job)
    def run(*args, **kwargs):
        return read_at(next(_order), job, *args, **kwargs)
    return run


def queue_pending(email: str, rows: list[dict], *, edit: bool = False, mark: "int | None" = None) -> None:
    """Добавить строки в очередь юзера (пустая почта — до входа); одно имя (без учёта регистра) — одна строка.

    `mark` (ACL-3733) - the order of the save that failed: a field saved or queued by a later one is left out.
    Бросает PendingSaveError, если файл не записался: тогда строку нельзя называть отложенной."""
    email = (email or "").lower()
    with _state_lock:       # ACL-3744: no removal comes between the check, the restore and the write
        read = mark if mark is not None else _read_at.get()        # ACL-3744: removed since the rows were read
        if late := [r for r in rows if _removed_after(email or me(), r.get("account_name") or "", read)]:
            repeat_removal(email or me(), [str(r.get("account_name") or "").strip() for r in late], read)
            rows = [r for r in rows if r not in late]
        if not rows:
            return
        if not edit:
            restore((r.get("account_name") or "" for r in rows), since=read)
        with _pending_lock:
            data = _read_pending_file()
            by_email, attention = _rows_by_owner(data, "by_email"), _rows_by_owner(data, "attention")
            # ACL-3720: a queued name keeps its spelling, an edit has to reach exactly that account of the Hub.
            mine = {_exact(r["account_name"]): r for r in by_email.get(email, [])}
            order = next(_order) if mark is None else mark      # ACL-3733: how old the values are
            arrival = next(_order)                              # ACL-3735: when they entered the queue
            for row in rows:
                clean = {**_add_row(row), "account_name": str(row.get("account_name") or "").strip()}
                if mark is not None:
                    names = {_exact(clean["account_name"])}
                    if not edit:                    # an add goes out with single spaces, for an edit that is the twin
                        names.add(_exact(_add_row(row)["account_name"]))
                    late = [f for f in clean if f != "account_name" and any(
                        max(_saved.get((email, n, f), 0), _queued.get((email, n, f), 0)) > mark for n in names)]
                    for field in late:
                        del clean[field]
                    if late and not any(f in clean for f in ADD_FIELDS[1:]):
                        continue                    # nothing of this older save is still to be sent
                key = _exact(clean["account_name"])
                if key not in mine and not edit:
                    # Два ещё не отправленных add уходят с одним пробелом: это один аккаунт. Edit - всегда свой.
                    key = next((k for k, r in mine.items() if not r.get(EDIT) and _name_key(k) == _name_key(key)), key)
                if key:
                    old = mine.get(key, {})
                    if not old:
                        _arrived[(email, _exact(clean["account_name"]), "new")] = arrival   # ACL-3735
                    mine[key] = {**old, **clean, "account_name": (old or clean)["account_name"]}
                    mine[key].pop(EDIT, None)
                    if edit and (not old or old.get(EDIT)):
                        mine[key][EDIT] = True       # an edit of an account that itself still waits stays an add
                    for field in ("", *(f for f in clean if f != "account_name")):     # "" - the row itself
                        at = (email, _exact(mine[key]["account_name"]), field)
                        _queued[at], _arrived[at] = order, arrival
            by_email[email] = list(mine.values())
            _write_pending_file(by_email, attention)


def add_notes(email: str, notes: list[dict]) -> None:
    """Final answers this person has to see once (the Add block shows them)."""
    if notes:
        _settle(email, [], notes)


def waiting_for_others(email: str) -> set[str]:
    """Names of the accounts other people of this computer added and the Hub does not have yet."""
    everything = _rows_by_owner(_read_pending_file(), "by_email")
    return {r["account_name"] for owner, rows in everything.items()
            if owner not in (UNSIGNED, _TOLD, (email or "").lower()) for r in rows if not r.get(EDIT)}


#: ACL-3733: when each waiting value was put into the queue in this process: (owner, exact name, field) -> order.
#: A value without an order was queued before the process started, so it is older than any save made now.
_queued: dict = {}
#: The order of the last save of each field the Hub confirmed: (owner, exact name, field) -> order.
_saved: dict = {}
#: ACL-3735: when each waiting value entered the queue. `_queued` is how old it is: a save that fails late enters
#: after a send has read the queue with values older than the send.
_arrived: dict = {}


def superseded(email: str, name: str, fields: Iterable[str], mark: int, listed: "list[str] | None" = None,
               asked: str = "", ages: "dict | None" = None) -> None:
    """ACL-3733: the Hub has just saved `fields` of account `name`: the older waiting values of them are never sent.

    `mark` - the order taken before the request: what was queued after it is newer and stays. `listed` - the names of
    the Hub list, when known: another spacing of the name is the same account if the list says so; `asked` - the
    spelling the caller used. `ages` - for values taken from the queue: how old each of them is, used instead of
    `mark`, so that sending a waiting value never counts as a newer save. A waiting add of
    this account turns into an edit, the Hub has the account now."""
    email, fields = (email or "").lower(), set(fields)
    owners = ([UNSIGNED] if _web_child() else []) + ([email] if email else [])

    def age(field: str) -> int:
        return mark if ages is None else ages.get(field, 0)

    def same(row: dict) -> bool:
        queued = str(row["account_name"]).strip()
        if _exact(queued) == _exact(name):
            return True
        if listed is not None:
            return listed_as(listed, queued) == name
        return not row.get(EDIT) and _name_key(queued) == _name_key(name)     # an add goes out with single spaces

    try:
        with _pending_lock:
            for at in ((o, _exact(n), f) for o in owners for n in (name, asked or name) for f in fields):
                _saved[at] = max(_saved.get(at, 0), age(at[2]))
            data = _read_pending_file()
            by_email = _rows_by_owner(data, "by_email")
            changed = False
            for owner in owners:
                kept = []
                for row in by_email.get(owner, []):
                    if not same(row):
                        kept.append(row)
                        continue
                    at = (owner, _exact(row["account_name"]))
                    if _arrived.get((*at, "new"), 0) > mark and _queued.get((*at, ""), 0) > mark:
                        kept.append(row)        # ACL-3744: queued anew after the save began: all of it is newer
                        continue
                    left = {k: v for k, v in row.items() if k not in fields or _queued.get((*at, k), 0) > age(k)}
                    waits = any(f in left for f in ADD_FIELDS[1:]) or _queued.get((*at, ""), 0) > mark
                    new = {**left, EDIT: True} if waits else None
                    changed = changed or new != row
                    if new:
                        kept.append(new)
                by_email[owner] = kept
            if changed:
                _write_pending_file(by_email, _rows_by_owner(data, "attention"))
    except PendingSaveError:
        log.warning("Hub edit: could not drop the older waiting values of a saved account.")


# -- ACL-3601: an account is added or removed ---------------------------------

def me() -> str:
    """Whose list this is: the signed-in person, in Web the person of the workspace. Empty: nobody is known."""
    if _web_child():
        return _email_of(load_key()) or (os.environ.get("ACL_WEB_USER") or "").strip().lower()
    return signed_in.current() or _email_of(load_key())


class SignInNeeded(Exception):
    """A removal belongs to a person; with nobody known it would count for whoever signs in later."""

    def __init__(self) -> None:
        super().__init__("Sign in with Google to remove an account. Nothing was changed.")


#: The person's latest action on an account in this process: a sync that was already talking to the Hub must not
#: undo it. (email, name key) -> (order, "add" | "remove").
_actions: dict = {}
_order = itertools.count(1)


def _act(email: str, keys: Iterable[str], kind: str) -> None:
    for key in keys:
        _actions[(email, key)] = (next(_order), kind)


def pending_removals(email: str) -> list[str]:
    """Accounts this person removed here that the Hub has not heard about yet."""
    email = (email or "").lower()
    block = _read_pending_file().get("removes")
    if not email or not isinstance(block, dict):
        return []
    return [n for n in block.get(email) or [] if isinstance(n, str) and n.strip()]


#: ACL-3720: marks a removed name in `removed_keys` that hides its exact spelling only.
EXACT = "\x00"


def removed_keys() -> set[str]:
    """Name keys of the accounts this person removed (or had removed): no list of accounts shows them. Of a saved
    twin only the exact spelling is hidden (`EXACT` + name)."""
    state = load_state()
    return {EXACT + _exact(n) if _exact(n) in state["twins"] else _name_key(n)
            for n in state["removed"] + pending_removals(me())}


def is_removed(label: str, removed: "set[str] | None" = None) -> bool:
    removed = removed_keys() if removed is None else removed
    return _name_key(label) in removed or EXACT + _exact(label) in removed


def _edit_queue(email: str, *, drop: set[str], add: list[str] = [], drop_adds: set[str] = set()) -> None:  # noqa: B006
    with _pending_lock:
        data = _read_pending_file()
        block = data.get("removes") if isinstance(data.get("removes"), dict) else {}
        email = (email or "").lower()
        block[email] = [n for n in block.get(email) or [] if _name_key(n) not in drop] + add
        by_email = _rows_by_owner(data, "by_email")
        # ACL-3720: an add goes out with single spaces, so any spacing of it is the removed account; an edit is sent to
        # its exact name, so only that one goes.
        adds = {_name_key(n) for n in drop_adds}
        by_email[email] = [r for r in by_email.get(email, []) if _exact(r["account_name"]) not in drop_adds
                           and (r.get(EDIT) or _name_key(r["account_name"]) not in adds)]
        _write_pending_file(by_email, _rows_by_owner(data, "attention"), block)


#: ACL-3744: when this person last removed or added an account in this process: (email, exact name) -> order. By the
#: exact name: a twin is never removed by the removal of the other.
_removed: dict = {}
_added: dict = {}
#: ACL-3744: when a removal was queued once more by `repeat_removal`: a send running then must keep it.
_repeated: dict = {}
#: ACL-3744: when the Hub confirmed a removal: a list read before that still shows the account.
_confirmed: dict = {}


def _removed_after(email: str, name: str, mark: "int | None") -> bool:
    return mark is not None and _removed.get((email, _exact(name)), 0) > mark


def _still_removed(email: str, name: str, mark: int) -> bool:
    """Removed after `mark` and not added again since: by the exact name, a twin's add says nothing about it."""
    return _removed_after(email, name, mark) and _added.get((email, _exact(name)), 0) < _removed[(email, _exact(name))]


def _gone_for_list(email: str, name: str, mark: int) -> bool:
    """A Hub list read after `mark` may still show this account although it is removed: removed since, or confirmed
    by the Hub since, and not added again."""
    at = (email, _exact(name))
    return _still_removed(email, name, mark) or (_confirmed.get(at, 0) > mark and _added.get(at, 0) < _removed.get(at, 0))


def repeat_removal(email: str, names: Iterable[str], mark: int) -> None:
    """ACL-3744: a save that began at `mark` has come back. An account removed since, and not added again, may have
    reached the Hub after its removal: the removal is sent once more (the Hub ignores one it does not list)."""
    email = (email or "").lower()
    with _state_lock:
        pending = {_exact(n) for n in pending_removals(email)}
        gone = [n for n in dict.fromkeys(names) if _still_removed(email, n, mark) and _exact(n) not in pending]
        if gone:
            _act(email, {_name_key(n) for n in gone}, "remove")
            order = next(_order)
            _repeated.update({(email, _exact(n)): order for n in gone})
            _edit_queue(email, drop=set(), add=gone)


def restore(names: Iterable[str], *, since: "int | None" = None) -> None:
    """The person added these accounts again: a removal still waiting is dropped and they are listed.

    `since` (ACL-3744) - the order of the save that asks: what was removed after it began stays removed."""
    with _state_lock:
        email = me()
        names = [n for n in names if not _removed_after(email, n, since)]
        if not names:
            return
        keys, spelled = {_name_key(n) for n in names}, {_exact(n) for n in names}
        _act(email, keys, "add")
        order = next(_order)
        hidden = removed_keys()

        def back(n: str) -> bool:                   # a removed twin comes back only under its exact name
            return _exact(n) in spelled or (_name_key(n) in keys and EXACT + _exact(n) not in hidden)

        # ACL-3744: by the exact name, also of the other spellings that come back with these (not twins).
        came = [n for n in pending_removals(email) + load_state()["removed"] if back(n)]
        _added.update({(email, n): order for n in spelled | {_exact(n) for n in came}})

        if any(back(n) for n in pending_removals(email)):
            _edit_queue(email, drop=keys, add=[n for n in pending_removals(email) if _name_key(n) in keys and not back(n)])
        state = load_state()
        if any(back(n) for n in state["removed"]):
            _save_state(state["names"], "", removed=[n for n in state["removed"] if not back(n)])


def remove_accounts(names: Iterable[str], http: Http | None = None, *, rows: "Iterable[str]" = ()) -> list[str]:
    """Remove the person's accounts: gone from the lists at once, then told to the Hub.

    `rows`: the map names as they were before the caller took the removed rows out (ACL-3720: to see twins).
    Returns the names still waiting for the Hub; they are sent with a later sync and never dropped before it
    accepted them."""
    names = list({_exact(n): str(n).strip() for n in names if str(n or "").strip()}.values())
    if not names:
        return []
    email, keys = me(), {_name_key(n) for n in names}
    if not email:
        raise SignInNeeded()
    spelled = {_exact(n) for n in names}
    with _state_lock:       # the saved mark and the queue entry together: a sync never sees one without the other
        _act(email, keys, "remove")
        order = next(_order)
        _removed.update({(email, n): order for n in spelled})
        # A removal still waiting for a name that differs only in spaces stays.
        waiting = [n for n in pending_removals(email) if _name_key(n) in keys and _exact(n) not in spelled]
        state = load_state()
        # ACL-3720: the twin marks are saved before the queue: a sync running meanwhile must not see one without the other.
        _save_state(state["names"], "", removed=[n for n in state["removed"] if _exact(n) not in spelled] + names,
                    twins=_twin_marks(names, state["hub"], [*rows] or [*_map_countries()]))
        _edit_queue(email, drop=keys, add=waiting + names, drop_adds=spelled)
    key = load_key()
    if key:
        flush_removals(http or _urllib_http, key)
    return [n for n in pending_removals(email) if _name_key(n) in keys]


def listed_as(names: "list[str]", name: str) -> "str | None":
    """ACL-3720: the one rule for everything sent to the Hub - which account of its list `name` is.

    Its exact spelling; else the single one differing in spaces - unless the name is a known twin (two spellings in the
    map, or a removed name saved as a twin). `name` itself when nothing like it is listed. None: nothing may be sent."""
    key = _name_key(name)
    near = [n for n in names if _name_key(n) == key]
    if own := [n for n in near if _exact(n) == _exact(name)]:
        return own[0]
    if not near:
        return hub_name(names, name) or name           # another name of the account by an explicit rule
    rows = {_exact(n) for n in _map_countries() if _name_key(n) == key}
    if len(near) > 1 or len(rows) > 1 or any(_name_key(n) == key for n in load_state()["twins"]):
        return None
    return near[0]


def meant(names: "list[str]", queued: "list[str]") -> dict:
    """ACL-3720: {account of the Hub list: the queued name that stands for it}; a twin of it is not one of them."""
    out = {}
    for n in names:
        if q := hub_name(queued, n):
            own = listed_as(names, q)
            if own is not None and (_name_key(n) != _name_key(q) or _exact(own) == _exact(n)):
                out[n] = q
    return out


def flush_removals(http: Http, key: str) -> dict:
    """Send the waiting removals (POST /v1/my-accounts/remove), spelled as the Hub spells them. Never raises.

    No answer, or a Hub that does not know the route yet: they stay in the queue. An account the person added
    again while the removal was on its way is added again after it."""
    email, mark = _email_of(key), next(_order)
    queued = pending_removals(email)
    out = {"sent": 0, "left": queued}
    if not queued:
        return out
    try:
        status, _h, data = _get_my_accounts(http, key, "")
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
            return out
        active = [str(a.get("account_name") or "").strip() for a in data["accounts"]
                  if isinstance(a, dict) and not a.get("removed_at")]
        # ACL-3720: only the account the name stands for; a second one differing in spaces stays.
        with _state_lock:
            read = bool(_load_json(_own(_STATE_FILE)))
            named = meant(active, queued)
            # ACL-3744: a name the Hub lists as removed is done, whatever twin of it is still listed (a lost answer).
            there = {_exact(a.get("account_name")) for a in data["accounts"] if isinstance(a, dict) and a.get("removed_at")}
            unclear = [q for q in queued if listed_as(active, q) is None and _exact(q) not in there]
            read = read and bool(_load_json(_own(_STATE_FILE)))
        # Another spelling than the Hub's is sent only when the twin marks could be read; else it waits for a sync.
        held = {q for n, q in named.items() if not read and _exact(n) != _exact(q)}
        theirs = [n for n, q in named.items() if q not in held]
        add_notes(email, [{"account_name": q, "reason": "not_removed"} for q in unclear])
        for start in range(0, len(theirs), REMOVE_PART):
            status, _h, _data = http("POST", hub_url() + "/v1/my-accounts/remove",
                                     {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                      "User-Agent": "acl-dashboard"},
                                     json.dumps({"account_names": theirs[start:start + REMOVE_PART]}).encode("utf-8"))
            if status != 200:
                log.info("Hub remove: hub answered %s.", status)
                return out
        with _state_lock:      # ACL-3744: by the exact name, a twin's add or removal says nothing about this one
            sent = {_exact(q) for q in queued} - {_exact(q) for q in held}
            keys = {_name_key(q) for q in queued}
            order = next(_order)
            _confirmed.update({(email, n): order for n in sent})
            _edit_queue(email, drop=keys, add=[
                p for p in pending_removals(email) if _name_key(p) in keys and (
                    _exact(p) not in sent or _removed_after(email, p, mark)
                    or _repeated.get((email, _exact(p)), 0) > mark)])
            again = [{"account_name": n} for n, q in named.items() if q not in held
                     and _added.get((email, _exact(q)), 0) > max(mark, _removed.get((email, _exact(q)), 0))]
        if again and add_to_hub(again, http, since=mark)["status"] != "ok":
            queue_pending(email, again)
    except Exception:  # noqa: BLE001 - no network: the queue keeps them
        log.info("Hub remove: the hub did not answer.")
        return out
    return {"sent": len(theirs), "left": [q for q in queued if q in held]}


def is_on_hub(name: str) -> bool:
    """The last list from the Hub has this account for the signed-in person."""
    state, email = load_state(), me()
    with _pending_lock:
        waiting = load_pending(email)
    if any(not r.get(EDIT) and _exact(r["account_name"]) == _exact(name) for r in waiting):
        return False        # ACL-3744: its add still waits (removed and added again): a save goes as an add
    return _name_key(name) in {_name_key(n) for n in state["names"]} and not is_removed(name)


def unsaved_names() -> set[str]:
    """Name keys of the accounts of the signed-in person with a change the Hub does not have yet."""
    from src.web import user_settings

    email = signed_in.current()
    if not email:
        return set()
    names = {_name_key(r["account_name"]) for r in load_pending(email)}
    snap = user_settings.load_snapshot(email)
    links = user_settings.local_state()
    # A country that came with the assignment itself is already the Hub's.
    given = {(_name_key(n), " ".join(c.split()).casefold()) for n, c in _map_countries().items()}
    return names | {k[0] for k in set(links) ^ snap["links"] if k in snap["links"] or (k[0], k[2]) not in given}


def _map_countries() -> dict[str, str]:
    import csv

    from config.paths import get_ad_account_map_path

    try:
        with open(get_ad_account_map_path(), encoding="utf-8-sig", newline="") as f:
            return {(r.get("account_name") or "").strip(): (r.get("country") or "").strip() for r in csv.DictReader(f)}
    except OSError:
        return {}


def remember_for_hub(answer: dict, rows: list[dict], *, edit: bool = False, mark: "int | None" = None) -> None:
    """Отложить строки, которые хаб не принял сейчас (нет ключа или хаб не ответил), до следующей синхронизации."""
    queue_pending(signed_in.current() if answer.get("status") == "no_key" else answer.get("email", UNSIGNED), rows, edit=edit, mark=mark)


def _unsent(email: str, row: dict, mark: int, refused: bool) -> "dict | None":
    """ACL-3735: what of a sent row still waits: only what entered the queue after `mark`, when the send read it."""
    name = _exact(row["account_name"])
    if _arrived.get((email, name, "new"), 0) > mark:    # queued anew meanwhile (removed and added again): not sent
        return row
    left = {k: v for k, v in row.items() if k in ("account_name", EDIT) or _arrived.get((email, name, k), 0) > mark}
    if not any(f in left for f in ADD_FIELDS[1:]):
        return None
    return left if refused else {**left, EDIT: True}    # the Hub has the account now


def _settle(email: str, names: Iterable[str], notes: list[dict], mark: "int | None" = None) -> None:
    """Убрать строки юзера из очереди и записать окончательные ответы, которые он должен увидеть.

    `mark` - the order taken when the sent rows were read: a change queued after it stays (ACL-3735)."""
    drop = {_exact(n) for n in names}
    with _pending_lock:
        data = _read_pending_file()
        by_email, attention = _rows_by_owner(data, "by_email"), _rows_by_owner(data, "attention")
        refused = {_exact(n["account_name"]) for n in notes}
        kept = []
        for r in by_email.get(email, []):
            if _exact(r["account_name"]) not in drop:
                kept.append(r)
            elif mark is not None and (left := _unsent(email, r, mark, _exact(r["account_name"]) in refused)):
                kept.append(left)
        by_email[email] = kept
        if notes:
            seen = {_name_key(n["account_name"]) for n in notes}
            attention[email] = [n for n in attention.get(email, []) if _name_key(n["account_name"]) not in seen] + notes
        _write_pending_file(by_email, attention)


def offered(email: str) -> list[str]:
    """Accounts left on this computer that the person has not answered about yet."""
    notes = _rows_by_owner(_read_pending_file(), "attention").get((email or "").lower(), [])
    return [n["account_name"] for n in notes if n.get("reason") in OFFERED]


def drop_offered(email: str, names: Iterable[str]) -> None:
    drop = {_name_key(n) for n in names}
    with _pending_lock:
        data = _read_pending_file()
        attention = _rows_by_owner(data, "attention")
        attention[email] = [n for n in attention.get(email, [])
                            if n.get("reason") not in OFFERED or _name_key(n["account_name"]) not in drop]
        _write_pending_file(_rows_by_owner(data, "by_email"), attention)


def take_attention(email: str) -> list[dict]:
    """Окончательные ответы досылки для этого юзера, ещё не показанные; после чтения список пуст. Не бросает.
    Accounts the person can still add (`offered`) are not among them."""
    email = (email or "").lower()
    if not email:
        return []
    with _pending_lock:
        try:
            data = _read_pending_file()
        except PendingSaveError:
            return []                           # покажутся в следующий раз
        attention = _rows_by_owner(data, "attention")
        everything = attention.pop(email, [])
        notes = [n for n in everything if n.get("reason") not in OFFERED]
        if notes:
            attention[email] = [n for n in everything if n.get("reason") in OFFERED]
            try:
                _write_pending_file(_rows_by_owner(data, "by_email"), attention)
            except PendingSaveError:
                log.warning("Hub add: could not clear the shown notes; they will be shown again.")
        return notes


def add_to_hub(rows: list[dict], http: Http | None = None, *, since: int | None = None) -> dict:
    """POST /v1/my-accounts/add {rows} ключом юзера. Не бросает.

    {'status': 'no_key'} — ключа нет (или он не нашего вида), хаб не вызывался.
    {'status': 'ok', 'email', 'results': {ключ имени: {'status', 'by_name'?}}} — хаб ответил по строкам.
    {'status': 'offline', 'email', 'error'} — хаб не ответил или ответил временной ошибкой: строки стоит отложить.
    {'status': 'refused', 'email', 'error'} — хаб отказал по существу (4xx): откладывать бесполезно."""
    key = load_key()
    email = _email_of(key) if key else ""
    if not email:
        return {"status": "no_key"}
    http = http or _urllib_http
    own = since is None
    if since is None:           # the person's own Add, not the sending of something queued earlier
        since = next(_order)
    mark = _read_at.get() or since          # ACL-3744: a removal made after this is newer than `rows`
    names = [str(r.get("account_name") or "").strip() for r in rows]
    kept = [n for n in names if not _removed_after(me(), n, mark)]
    if own:
        _act(me(), {_name_key(n) for n in kept}, "add")
        order = next(_order)
        _added.update({(me(), _exact(n)): order for n in kept})
    # ACL-3498: in Web an account may be with several people; two Desktop computers have no common profile guard.
    body = json.dumps({"rows": [_add_row(r) for r in rows], **({"share": True} if _web_child() else {})}).encode("utf-8")
    try:
        status, _h, data = http("POST", hub_url() + "/v1/my-accounts/add",
                                {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                 "User-Agent": "acl-dashboard"}, body)
    except Exception as exc:  # noqa: BLE001 - нет сети и всё прочее: строки ждут следующей синхронизации
        log.info("Hub add: hub is unreachable (%s).", type(exc).__name__)
        repeat_removal(me(), names, mark)       # the Hub may have taken it all the same
        return {"status": "offline", "email": email, "error": "the hub did not answer"}
    results = data.get("results") if status == 200 and isinstance(data, dict) else None
    if status == 200 and isinstance(results, list):
        out = {}
        for item in results:
            if isinstance(item, dict) and isinstance(item.get("account_name"), str):
                out[_name_key(item["account_name"])] = {"status": str(item.get("status") or ""),
                                                        "by_name": item.get("by_name"),
                                                        **({"shared": True} if item.get("shared") is True else {}),
                                                        **({"similar_to": str(item["similar_to"])}
                                                           if item.get("similar_to") else {})}
        if own:         # ACL-3733: only "added" saves the values; for "already_mine" the Hub keeps its own
            for r in rows:
                sent = _add_row(r)
                if (out.get(_name_key(sent["account_name"])) or {}).get("status") == "added":
                    superseded(email, sent.pop("account_name"), sent, _read_at.get() or since,
                               asked=str(r.get("account_name") or ""))
        # ACL-3601: added again after a removal; one removed while this add was on its way stays removed.
        restore(n for n in names if not _removed_after(me(), n, mark)       # the row's own spelling, not a twin's
                and (out.get(_name_key(n)) or {}).get("status") in ("added", "already_mine"))
        repeat_removal(me(), names, mark)
        return {"status": "ok", "email": email, "results": out}
    if status >= 500 or status in _RETRY_STATUSES or status == 200:
        log.info("Hub add: hub answered %s.", status)
        repeat_removal(me(), names, mark)
        return {"status": "offline", "email": email,
                "error": f"the hub answered HTTP {status}" if status else "the hub did not answer"}
    error = str(data.get("error") or "") if isinstance(data, dict) else ""
    log.info("Hub add: hub refused (%s).", status)
    return {"status": "refused", "email": email, "error": error or f"HTTP {status}"}


def similar_refusal(existing: str) -> str:
    return (f"an account named {existing} already exists, and a new name cannot differ from it only by spaces or "
            "letter case")


def edit_in_hub(row: dict, http: Http | None = None, *, waiting: bool = False, mark: "int | None" = None) -> dict:
    """ACL-3603: POST /v1/my-accounts/binding - changed fields of an account the Hub already lists for this person.

    The same answers as `add_to_hub`; the one result is `already_mine` (the Hub has the change). `waiting` - `row`
    comes from the queue: what is sent is what still waits there right before the request. `mark` - the order taken
    when `row` was read, for a caller that read it earlier: a change queued after it is newer and stays."""
    key = load_key()
    email = _email_of(key) if key else ""
    if not email:
        return {"status": "no_key"}
    http = http or _urllib_http
    name = str(row.get("account_name") or "").strip()
    fields = {k: v for k, v in _add_row(row).items() if k != "account_name"}
    done = {"status": "ok", "email": email, "results": {_name_key(name): {"status": "already_mine"}}}
    if not fields:
        return done
    mark, ages = next(_order) if mark is None else mark, None
    try:
        # ACL-3720: the Hub finds the account by its exact name, so the name is taken from its list as it is there.
        status, _h, data = _get_my_accounts(http, key, "")
        rows = data.get("accounts") if status == 200 and isinstance(data, dict) else None
        if not isinstance(rows, list):
            return {"status": "offline", "email": email, "error": f"the hub answered HTTP {status}"}
        listed = [str(a.get("account_name") or "").strip() for a in rows
                  if isinstance(a, dict) and not a.get("removed_at")]
        spelled = listed_as(listed, name)
        if spelled is None:
            return {"status": "refused", "email": email, "error":
                    "another account's name differs from it only in spaces, so the change was not sent"}
        if waiting:             # ACL-3733: a newer save made meanwhile has taken its fields out of the queue
            with _pending_lock:
                now = next((r for r in load_pending(email) if _exact(r["account_name"]) == _exact(name)), None)
                ages = {f: _queued.get((email, _exact(name), f), 0) for f in ADD_FIELDS[1:]}
            fields = {k: v for k, v in _add_row(now or {}).items() if k != "account_name"}
            if not fields:
                return done
        with _pending_lock:     # ACL-3744: a field a newer save has already confirmed is not sent over it
            fields = {k: v for k, v in fields.items() if _saved.get((email, _exact(name), k), 0)
                      <= (mark if ages is None else ages.get(k, 0))}
        if not fields:
            return done
        status, _h, data = http("POST", hub_url() + "/v1/my-accounts/binding",
                                {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                 "User-Agent": "acl-dashboard"},
                                json.dumps({"account_name": spelled, "fields": fields}).encode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - нет сети: изменение ждёт следующей синхронизации
        log.info("Hub edit: hub is unreachable (%s).", type(exc).__name__)
        return {"status": "offline", "email": email, "error": "the hub did not answer"}
    if status == 200:
        superseded(email, spelled, fields, mark, listed, asked=name, ages=ages)
        return done
    code = str(data.get("code") or "") if isinstance(data, dict) else ""
    if status >= 500 or status in _RETRY_STATUSES or code == "stale":
        return {"status": "offline", "email": email, "error": f"the hub answered HTTP {status}"}
    from src.web.web_bindings import _REFUSED

    error = _REFUSED.get(code) or (str(data.get("error") or "") if isinstance(data, dict) else "") or f"HTTP {status}"
    log.info("Hub edit: hub refused (%s).", status)
    return {"status": "refused", "email": email, "error": error.rstrip(".")}


def save_in_hub(row: dict, changed: dict, *, edit: bool, mark: "int | None" = None) -> dict:
    """One saved account: an add, or the changed fields when the Hub already has it for this person."""
    mark = next(_order) if mark is None else mark      # ACL-3733: the values are this old, also for the second call
    if edit:
        return edit_in_hub({**changed, "account_name": row["account_name"]}, mark=mark)
    answer = read_at(mark, add_to_hub, [row])
    result = (answer.get("results") or {}).get(_name_key(row["account_name"])) or {}
    if result.get("status") == "already_mine" and changed:       # the Hub kept its own values
        return edit_in_hub({**changed, "account_name": row["account_name"]}, mark=mark)
    return answer


def flush_pending(http: Http, key: str) -> dict:
    """Дослать очередь юзера одним вызовом. Не бросает.

    added / already_mine — из очереди. taken и отказ хаба — из очереди в список «внимание» (юзер увидит).
    retry, строки нет в ответе, хаб не ответил — остаются в очереди.
    {'queued': имена в очереди до отправки, 'sent', 'left': имена, 'taken': [...], 'refused': n}."""
    email = _email_of(key)
    empty = {"queued": [], "sent": 0, "left": [], "taken": [], "refused": 0}
    if not email:
        return empty
    with _pending_lock:     # ACL-3735: what is queued after `mark` is not among these rows
        mark = next(_order)
        rows = load_pending(email)
    if not rows:
        return empty
    queued = [r["account_name"] for r in rows]
    adds = [r for r in rows if not r.get(EDIT)]
    answer = add_to_hub(adds, http, since=mark) if adds else {"status": "ok", "email": email, "results": {}}
    if answer["status"] in ("no_key", "offline"):
        return {**empty, "queued": queued, "left": queued}
    done, notes, left, taken = [], [], [], []
    for r in rows:
        if r.get(EDIT) or (answer["status"] == "ok" and any(r.get(f) for f in SERVER_FIELDS if f != "country")
                           and (answer["results"].get(_name_key(r["account_name"])) or {}).get("status") == "already_mine"):
            # the Hub has the account and keeps its values: send the change itself
            sent = edit_in_hub(r, http, waiting=True)
            if sent["status"] == "ok":
                done.append(r["account_name"])
            elif sent["status"] == "refused":
                done.append(r["account_name"])
                if _removed_after(me(), r["account_name"], mark):
                    continue                # ACL-3744: refused because the person removed it meanwhile
                notes.append({"account_name": r["account_name"], "reason": "refused", "error": sent["error"]})
            else:
                left.append(r["account_name"])
            continue
        name = r["account_name"]
        res = {"status": "refused"} if answer["status"] == "refused" else (
            answer["results"].get(_name_key(name)) or {"status": "retry"})
        status = res.get("status")
        if status in ("added", "already_mine"):
            done.append(name)
        elif status == "taken":
            done.append(name)
            item = {"account_name": name, "by_name": res.get("by_name")}
            taken.append(item)
            notes.append({"account_name": name, "reason": "refused", "error": similar_refusal(res["similar_to"])}
                         if res.get("similar_to") else {**item, "reason": "taken"})
        elif status == "retry":
            left.append(name)
        else:
            done.append(name)
            notes.append({"account_name": name, "reason": "refused",
                          "error": answer.get("error") or f"the hub answered {status!r}"})
    _settle(email, done, notes, mark)
    if notes:
        log.info("Hub add: %s queued accounts got a final answer the buyer will see.", len(notes))
    return {"queued": queued, "sent": len(done) - len(notes), "left": left, "taken": taken,
            "refused": sum(1 for n in notes if n["reason"] == "refused")}
