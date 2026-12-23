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

import csv
import hashlib
import json
import logging
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Iterable

log = logging.getLogger(__name__)

#: Поля строки, которые назначает сервер. Остальные колонки карты (proxy_*, tracking_link, buyer…) локальные.
SERVER_FIELDS = ("ad_account_id", "page_id", "page_name", "country", "multilogin_instance", "folder_id", "profile_id")

_KEY_FILE = "user_session.json"
_STATE_FILE = "server_accounts.json"
_lock = threading.Lock()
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


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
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


def _write_key_record(record: dict) -> None:
    from config import token_vault

    path = _local(_KEY_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    token_vault.write_secret_text(path, json.dumps(record))


def _workspace_email(record: dict) -> str:
    return str(record.get("workspace_email") or _email_of(str(record.get("key") or "")))


def load_key() -> str:
    """Return only a key bound to the current desktop Google grant or trusted web child."""
    record = _read_key_record()
    key = str(record.get("key") or "")
    if not key or _web_child():
        return key
    binding = record.get("google_binding")
    if _changing_google.is_set() or not binding or binding != _google_binding():
        return ""
    return key


def _save_key(key: str, *, binding: str = "") -> None:
    record = _read_key_record()
    _write_key_record({"key": key, "google_binding": binding or _google_binding(),
                       "workspace_email": _workspace_email(record) or _email_of(key)})


def _uses_other_desktop_workspace(key: str) -> bool:
    email = _email_of(key)
    if _web_child() or not email:
        return False
    owner = _workspace_email(_read_key_record())
    return bool(owner and owner != email)


def local_map_available() -> bool:
    return not _changing_google.is_set() and not _uses_other_desktop_workspace(load_key())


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


def _forget_key(*, blocked: bool = False) -> None:
    owner = _workspace_email(_read_key_record())
    _write_key_record({"workspace_email": owner, "blocked": blocked})


def load_state() -> dict:
    """{'names': [...], 'etag': '...'}: какие аккаунты пришли с сервера и последний ETag."""
    state = _load_json(_local(_STATE_FILE))
    names = state.get("names")
    hidden = state.get("sync_hidden")
    seeded = state.get("seeded_for")
    placed = state.get("placed")
    return {"names": [n for n in names if isinstance(n, str)] if isinstance(names, list) else [],
            "etag": str(state.get("etag") or ""),
            # Скрытые самой синхронизацией: вернуть можно только их, ручные скрытия юзера не трогаем
            "sync_hidden": [n for n in hidden if isinstance(n, str)] if isinstance(hidden, list) else [],
            # Предложение войти заново уже показано на этой машине (один раз, не на каждую вкладку)
            "signin_prompted": bool(state.get("signin_prompted")),
            # ACL-2901: для каких юзеров карта машины уже перенесена на хаб (один раз на юзера)
            "seeded_for": [n for n in seeded if isinstance(n, str)] if isinstance(seeded, list) else [],
            # ACL-2950: аккаунты, которым синхронизация уже определила страну на карте Home (ключи имён)
            "placed": [n for n in placed if isinstance(n, str)] if isinstance(placed, list) else []}


def _save_state(names: list[str], etag: str, sync_hidden: list[str] | None = None,
                signin_prompted: bool | None = None, seeded_for: list[str] | None = None,
                placed: list[str] | None = None) -> None:
    old = load_state()
    _write_json(_local(_STATE_FILE), {
        "names": sorted(set(names), key=str.casefold), "etag": etag,
        "sync_hidden": sorted(set(old["sync_hidden"] if sync_hidden is None else sync_hidden), key=str.casefold),
        "signin_prompted": old["signin_prompted"] if signin_prompted is None else signin_prompted,
        "seeded_for": sorted(set(old["seeded_for"] if seeded_for is None else seeded_for)),
        "placed": sorted(set(old["placed"] if placed is None else placed)),
    })


# -- токен Google ------------------------------------------------------------


def _google_token_info() -> dict:
    from config import paths, token_vault

    info = json.loads(token_vault.read_secret_text(paths.get_google_oauth_token_path()))
    return info if isinstance(info, dict) else {}


def _google_binding() -> str:
    # The refresh grant survives access-token renewal. Store only its fingerprint alongside the key.
    try:
        grant = _google_token_info().get("refresh_token")
        return hashlib.sha256(grant.encode("utf-8")).hexdigest() if isinstance(grant, str) and grant else ""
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
            if not email or not open_session(_urllib_http, lambda: access, expected_email=email):
                raise cs.SettingsError("The Hub could not verify the Google account. Sign in again to retry.")
            cs.remember_account_email(email)
            return {**applied, "account": {"signed_in": True, "email": email}}
        finally:
            _changing_google.clear()


def _name_key(name: str) -> str:
    return " ".join(str(name or "").split()).casefold()


def _rule_split(name: str):
    from src.analysis_agent.account_names import rule_split

    return rule_split(name)


def _ident(field: str, value) -> str:
    text = str(value or "").strip()
    return text.lower().removeprefix("act_") if field == "ad_account_id" else text


def merge_into_map(accounts: list[dict], state_names: list[str], *, map_path: Path | None = None,
                   sync_hidden: list[str] | None = None, keep: Iterable[str] = ()) -> dict:
    """Слить строки сервера в локальную карту и скрыть/вернуть снятые.

    Сервер выигрывает по непустым полям; локальные (proxy_*, tracking_link…) не трогаем.
    Аккаунт, которого нет в списке серверных, а на машине добавлен вручную, не меняется,
    кроме случая, когда сервер сам назначил такое же имя. Возвращает {changed, names, hidden, shown}.
    ACL-3245: `keep` — имена из очереди на хаб (добавлены здесь, хаб их ещё не принял): снятие на хабе их не прячет.
    """
    from config.paths import get_ad_account_map_path, write_csv_atomic
    from src.web import hidden_accounts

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

    by_name = {}
    for row in rows:
        by_name.setdefault(_name_key(row.get("account_name")), row)
    # ACL-3062: the hub may call an account by its other name under an explicit rule (`FacebookMKTOBFM…` for
    # `KLD_BFM_…`). It is the same row, never a second one.
    from src.meta_campaign_agent.ad_account_map import map_name_for

    row_names = [str(r.get("account_name") or "").strip() for r in rows]

    def _resolve(name: str):
        """(row, via_rule): the row of ``name`` — its own, else the single rule-equal one."""
        own = by_name.get(_name_key(name))
        if own is not None:
            return own, False
        if _web_child() and not _rule_split(name):
            return None, False      # ACL-3498: in Web "Elf191 PE" may be another account than "Elf191": a row of its own
        alias = map_name_for(row_names, name)
        return (by_name.get(_name_key(alias)), True) if alias else (None, False)

    known = {_name_key(n) for n in state_names}
    known |= {_name_key(r.get("account_name")) for n in state_names for r in [_resolve(n)[0]] if r is not None}
    names = {_name_key(n): n for n in state_names}
    keep = list(keep)
    kept = {_name_key(n) for n in keep}
    kept |= {_name_key(r.get("account_name")) for n in keep for r in [_resolve(n)[0]] if r is not None}
    changed = False
    to_hide: list[str] = []
    to_show: list[str] = []

    for acc in accounts:
        name = str(acc.get("account_name") or "").strip()
        key = _name_key(name)
        if not key:
            continue
        removed = bool(acc.get("removed_at"))
        row, via_rule = _resolve(name)
        if removed:
            # Скрываем только то, что пришло с сервера: ручной аккаунт с тем же именем не наш
            names_of_row = {key, _name_key(row.get("account_name"))} if row is not None else set()
            if row is not None and names_of_row & known and not names_of_row & kept:
                to_hide.append(row.get("account_name") or name)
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
            by_name[key] = row
            changed = True
        for field in SERVER_FIELDS:
            val = str(acc.get(field) or "").strip()
            # Пустое серверное поле (в т.ч. profile_id) локальное значение не стирает
            if val and (row.get(field) or "") != val:
                row[field] = val
                changed = True
        names[key] = row.get("account_name") or name
        to_show.append(names[key])

    if changed:
        write_csv_atomic(path, columns, rows)
    hidden_now = hidden_accounts.load()
    # Ревью ACL-2899: возвращаем только то, что скрыла сама синхронизация. Аккаунт, который
    # юзер скрыл руками, остаётся скрытым, даже если он назначен на сервере.
    ours = {_name_key(n): n for n in (sync_hidden or [])}
    hidden_done = []
    for label in to_hide:
        if hidden_accounts._key(label) not in hidden_now:
            hidden_accounts.set_hidden(label, True)
            hidden_done.append(label)
            ours[_name_key(label)] = label
    shown_done = []
    for label in to_show:
        if _name_key(label) in ours:
            if hidden_accounts._key(label) in hidden_now:
                hidden_accounts.set_hidden(label, False)
                shown_done.append(label)
            ours.pop(_name_key(label), None)
    for label in to_hide:
        names.setdefault(_name_key(label), label)
    return {"changed": changed or bool(hidden_done) or bool(shown_done), "names": list(names.values()),
            "hidden": hidden_done, "shown": shown_done, "sync_hidden": list(ours.values())}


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


def place_countries(names: list[str], sync_hidden: list[str] | None = None, done: "Iterable[str]" = (), *,
                    map_path: Path | None = None) -> dict:
    """Поставить синхронизированные аккаунты в их страну на карте Home (хранилище связей).

    Карта хранит страну в одной колонке, а Home группирует по связям: без записи в связи аккаунт
    лежит в «Available accounts». Каждый аккаунт ставится один раз: ключи уже обработанных (`done`,
    в файле состояния) пропускаются, иначе ручное снятие аккаунта со страны или Close на Home
    отменялось бы следующей синхронизацией. Пока список пуст (первая синхронизация после выпуска),
    подтягиваются и аккаунты, синхронизированные раньше. Правила:
    аккаунт, уже стоящий в любой стране, не трогаем (ручная расстановка главнее), связи не удаляем;
    написание страны берём из уже существующей группы (KW и Kuwait — одна группа), иначе как в карте;
    снятые с хаба и убранные из Available accounts не ставим. Все новые связи пишутся одним разом.
    Не бросает: сбой записи — заметка по аккаунтам, синхронизация идёт дальше (повтор в следующий раз).
    Возвращает {placed: [...], failed: {имя: заметка}, handled: [ключи]}.
    """
    out: dict = {"placed": [], "failed": {}, "handled": []}
    try:
        from config.paths import get_ad_account_map_path
        from src.web import account_links, hidden_accounts
        from src.web.buyer import get_selected_cm
        from src.web.user_assign import name_key

        path = map_path or Path(get_ad_account_map_path())
        if not names or not path.is_file():
            return out
        skip = ({_name_key(n) for n in (sync_hidden or [])} | hidden_accounts.load()
                | account_links.hidden_keys() | set(done))
        wanted = {name_key(n) for n in names if name_key(n) not in skip and _name_key(n) not in skip}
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


def _settings_step(http: Http, key: str, sync_hidden: list[str]) -> dict:
    """ACL-3040: сверка скрытий и привязок юзера с хабом. Не бросает; нет ответа — ничего не меняется."""
    try:
        from src.web import user_settings

        return user_settings.sync(http, key, _email_of(key), sync_hidden)
    except Exception:  # noqa: BLE001
        log.info("User settings step failed.")
        return {"changed": False, "touched": [], "status": "error"}


def _place_and_remember(out: dict, names: list[str], sync_hidden: list[str], state: dict, etag: str,
                        settings: "dict | None" = None) -> None:
    """Расстановка стран после синхронизации: результат в ответ, обработанные ключи в файл состояния.

    ACL-3040: аккаунты, про которые хаб уже хранит привязки (в том числе снятые), по назначению
    не ставятся: иначе страна, убранная юзером на другой машине, вернулась бы здесь."""
    if settings:
        if settings.get("changed"):
            out["changed"] = True
        from src.web.user_assign import name_key

        known = [name_key(n) for n in settings.get("touched") or []]
        state = {**state, "placed": [*state["placed"], *known]}
    placement = place_countries(names, sync_hidden, state["placed"])
    if placement["placed"]:
        out["placed"] = len(placement["placed"])
        out["changed"] = True
    if placement["failed"]:
        out["place_notes"] = placement["failed"]
    if placement["handled"]:
        _save_state(names, etag, placed=[*state["placed"], *placement["handled"]])


# -- главный вход ------------------------------------------------------------

def sync(http: Http | None = None, token_provider: Callable[[], str] | None = None) -> dict:
    """Одна синхронизация. Не бросает: всегда словарь со status.

    status: 'updated' | 'not_modified' | 'signin_required' | 'not_signed_in' | 'offline' | 'no_session'
    """
    http = http or _urllib_http
    token_provider = token_provider or _google_access_token
    if not _lock.acquire(blocking=False):
        return {"ok": True, "status": "busy", "changed": False}
    try:
        return _sync_locked(http, token_provider)
    except Exception:  # noqa: BLE001 - в страницу ничего не пробрасываем
        log.info("User accounts sync failed.")
        return {"ok": True, "status": "offline", "changed": False}
    finally:
        _lock.release()


def _sync_locked(http: Http, token_provider: Callable[[], str]) -> dict:
    if _web_child():
        # ACL-3098 B2: в веб-режиме Google на этом ПК нет — ключ кладёт шлюз после проверки Access.
        return _sync_with_key(http, load_key(), web=True, token_provider=token_provider)
    scope = token_status()
    if scope == "old_scopes":
        # Ревью ACL-2899: предложение войти заново — ровно один раз на машину, флаг в server_accounts.json
        state = load_state()
        prompt = not state["signin_prompted"]
        if prompt:
            _save_state(state["names"], state["etag"], signin_prompted=True)
        return {"ok": True, "status": "signin_required", "changed": False, "prompt": prompt,
                "message": "Sign in with Google again to get your accounts."}
    if scope == "none":
        return {"ok": True, "status": "not_signed_in", "changed": False}

    if _read_key_record().get("blocked"):
        return {"ok": True, "status": "signin_required", "changed": False}
    key = load_key() or open_session(http, token_provider)
    if _uses_other_desktop_workspace(key):
        return {"ok": True, "status": "other_workspace", "changed": False}
    return _sync_with_key(http, key, web=False, token_provider=token_provider)


def _sync_with_key(http: Http, key: str, *, web: bool, token_provider: Callable[[], str]) -> dict:
    if not key:
        return {"ok": True, "status": "web_key_expired" if web else "no_session", "changed": False}

    state = load_state()
    for attempt in (0, 1):
        try:
            status, hdrs, data = _get_my_accounts(http, key, state["etag"])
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
            if _uses_other_desktop_workspace(key):
                return {"ok": True, "status": "other_workspace", "changed": False}
            continue
        break
    if status in (200, 304):
        _ensure_library(http, key)  # ACL-2915: вход в Google подключает и общую библиотеку
        # A Web workspace may have retained Desktop self-add proposals. Keep them
        # on disk; only the reviewed named Hub assignment workflow may import them.
        if web:
            pending = [r["account_name"] for r in load_pending(_email_of(key))]
            flushed = {"queued": pending, "sent": 0, "left": pending, "taken": [], "refused": 0}
        else:
            flushed = _flush_step(http, key)
    if status == 304:
        # ACL-2950: страны ставим и когда список не менялся: так подтягиваются аккаунты, синхронизированные раньше
        out = {"ok": True, "status": "not_modified", "changed": False, **_flush_out(flushed)}
        settings = _settings_step(http, key, state["sync_hidden"])
        _place_and_remember(out, state["names"], state["sync_hidden"], state, state["etag"], settings)
        return out
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        log.info("User accounts: hub answered %s.", status)
        return {"ok": True, "status": "offline" if status >= 500 or status == 0 else "no_session", "changed": False}

    seeded = 0
    email = _email_of(key)
    if not web and not data["accounts"] and email and email not in state["seeded_for"]:
        # ACL-2901: у юзера на хабе пусто — один раз переносим текущую карту машины.
        outcome = _seed(http, key)
        if outcome is None:
            hdrs = {}  # перенос не удался: без ETag следующая синхронизация не упрётся в 304 и повторит его
        else:
            seeded = outcome
            _save_state(state["names"], state["etag"], seeded_for=[*state["seeded_for"], email])
            try:
                status, hdrs, fresh = _get_my_accounts(http, key, "")
            except Exception:  # noqa: BLE001
                status = 0
            if status == 200 and isinstance(fresh, dict) and isinstance(fresh.get("accounts"), list):
                data = fresh
            else:
                hdrs = {}  # без ETag: следующая синхронизация заберёт свежий список

    result = merge_into_map([a for a in data["accounts"] if isinstance(a, dict)], state["names"],
                            sync_hidden=state["sync_hidden"], keep=flushed["queued"])
    _save_state(result["names"], str(hdrs.get("etag") or ""), sync_hidden=result["sync_hidden"])
    out = {"ok": True, "status": "updated", "changed": result["changed"],
           "hidden": len(result["hidden"]), "shown": len(result["shown"]), **_flush_out(flushed)}
    settings = _settings_step(http, key, result["sync_hidden"])
    _place_and_remember(out, result["names"], result["sync_hidden"], state, str(hdrs.get("etag") or ""), settings)
    if seeded:
        out["seeded"] = seeded
    return out


def _flush_step(http: Http, key: str) -> dict:
    """ACL-3245: очередь Add на хаб — до слияния, чтобы снятие на хабе не спрятало только что добавленное."""
    try:
        return flush_pending(http, key)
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
    parts = key.rsplit(".", 2)
    return parts[0].lower() if len(parts) == 3 and "@" in parts[0] else ""


# -- первый перенос карты (ACL-2901) ----------------------------------------

#: Поля строки сида: ровно то, что принимает хаб. proxy_*, tracking_link и прочие локальные колонки не уходят.
SEED_FIELDS = ("account_name", *SERVER_FIELDS)
SEED_MAX_ROWS = 2000


def seed_rows(map_path: Path | None = None) -> list[dict]:
    """Строки локальной карты для сида: без скрытых на этой машине, без дублей имён, только SEED_FIELDS."""
    from config.paths import get_ad_account_map_path
    from src.web import hidden_accounts

    path = map_path or Path(get_ad_account_map_path())
    if not path.is_file():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    hidden = hidden_accounts.load()
    out, seen = [], set()
    for row in rows:
        name = " ".join(str(row.get("account_name") or "").split())
        key = _name_key(name)
        if not key or key in seen or hidden_accounts._key(name) in hidden:
            continue
        seen.add(key)
        item = {"account_name": name}
        for field in SERVER_FIELDS:
            val = str(row.get(field) or "").strip()
            if val:
                item[field] = val
        out.append(item)
    return out[:SEED_MAX_ROWS]


def _seed(http: Http, key: str) -> "int | None":
    """POST /v1/my-accounts/seed. Число перенесённых строк, если перенос состоялся или больше не нужен
    (0 — пустая карта или хаб отказал 409: у юзера уже есть назначения). None — не вышло, повторим позже."""
    rows = seed_rows()
    if not rows:
        return 0
    body = json.dumps({"rows": rows}).encode("utf-8")
    try:
        status, _h, data = http("POST", hub_url() + "/v1/my-accounts/seed",
                                {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                 "User-Agent": "acl-dashboard"}, body)
    except Exception:  # noqa: BLE001
        log.info("User accounts seed: hub is unreachable.")
        return None
    if status == 200:
        n = int((data or {}).get("seeded") or 0) if isinstance(data, dict) else 0
        log.info("User accounts seed: %s accounts moved to the hub.", n)
        return n
    if status == 409:
        return 0
    log.info("User accounts seed: hub answered %s.", status)
    return None


# -- ACL-3245: «Add accounts to my map» пишет и в хаб -----------------------
#
# Файл hub_pending_adds.json в папке настроек машины:
#   by_email:  {почта: [строки]} — добавлены здесь, хаб их ещё не принял ("" — добавлены до входа в хаб);
#   attention: {почта: [{account_name, by_name?, reason}]} — досылка дала окончательный ответ, который юзер
#              ещё не видел (аккаунт у другого байера, хаб отказал). Блок Add показывает их один раз.

#: Поля, которые знает локальный Add и принимает хаб. proxy_*, tracking_link и прочие локальные колонки не уходят.
ADD_FIELDS = ("account_name", "ad_account_id", "country")
_PENDING_FILE = "hub_pending_adds.json"
_pending_lock = threading.Lock()
#: Ответы хаба, после которых строку стоит слать снова: сеть, перегрузка, ключ просрочен (синхронизация его
#: обновит), адреса ещё нет на хабе (хаб не обновлён).
_RETRY_STATUSES = (0, 401, 404, 405, 408, 429)
#: Очередь строк, добавленных, пока на машине не было ключа юзера: её шлёт первый вошедший юзер.
UNSIGNED = ""


class PendingSaveError(Exception):
    """Очередь на хаб не записалась на диск."""


def _add_row(row: dict) -> dict:
    out = {"account_name": " ".join(str(row.get("account_name") or "").split())}
    for field in ADD_FIELDS[1:]:
        val = str(row.get(field) or "").strip()
        if val:
            out[field] = val
    return out


def _read_pending_file() -> dict:
    """Содержимое файла очереди. Битый файл не затирается молча: он сохраняется рядом как .bad."""
    path = _local(_PENDING_FILE)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    try:
        path.replace(path.with_suffix(".bad"))
        log.warning("Hub add: the queue file was unreadable; it was kept as %s.", path.with_suffix(".bad").name)
    except OSError:
        log.warning("Hub add: the queue file is unreadable and could not be set aside.")
    return {}


def _rows_by_owner(data: dict, field: str) -> dict:
    block = data.get(field)
    if not isinstance(block, dict):
        return {}
    return {str(e): [r for r in rows if isinstance(r, dict) and str(r.get("account_name") or "").strip()]
            for e, rows in block.items() if isinstance(rows, list)}


def _write_pending_file(by_email: dict, attention: dict) -> None:
    try:
        _write_json(_local(_PENDING_FILE), {"by_email": {e: r for e, r in by_email.items() if r},
                                            "attention": {e: r for e, r in attention.items() if r}})
    except OSError as exc:
        raise PendingSaveError(str(exc)) from exc


def load_pending(email: str) -> list[dict]:
    """Строки, которых хаб ещё не принял: добавленные этим юзером и добавленные до входа (UNSIGNED)."""
    everything = _rows_by_owner(_read_pending_file(), "by_email")
    email = (email or "").lower()
    rows = {_name_key(r["account_name"]): r for r in everything.get(UNSIGNED, [])}
    if email:
        rows.update({_name_key(r["account_name"]): r for r in everything.get(email, [])})
    return list(rows.values())


def queue_pending(email: str, rows: list[dict]) -> None:
    """Добавить строки в очередь юзера (пустая почта — до входа); одно имя (без учёта регистра) — одна строка.

    Бросает PendingSaveError, если файл не записался: тогда строку нельзя называть отложенной."""
    email = (email or "").lower()
    if not rows:
        return
    with _pending_lock:
        data = _read_pending_file()
        by_email, attention = _rows_by_owner(data, "by_email"), _rows_by_owner(data, "attention")
        mine = {_name_key(r["account_name"]): r for r in by_email.get(email, [])}
        for row in rows:
            clean = _add_row(row)
            key = _name_key(clean["account_name"])
            if key:
                mine[key] = {**mine.get(key, {}), **clean, "account_name": mine.get(key, clean)["account_name"]}
        by_email[email] = list(mine.values())
        _write_pending_file(by_email, attention)


def remember_for_hub(answer: dict, rows: list[dict]) -> None:
    """Отложить строки, которые хаб не принял сейчас (нет ключа или хаб не ответил), до следующей синхронизации."""
    queue_pending(UNSIGNED if answer.get("status") == "no_key" else answer.get("email", UNSIGNED), rows)


def _settle(email: str, names: Iterable[str], notes: list[dict]) -> None:
    """Убрать строки из очереди (свои и «до входа») и записать окончательные ответы, которые юзер должен увидеть."""
    drop = {_name_key(n) for n in names}
    with _pending_lock:
        data = _read_pending_file()
        by_email, attention = _rows_by_owner(data, "by_email"), _rows_by_owner(data, "attention")
        for owner in {email, UNSIGNED}:
            by_email[owner] = [r for r in by_email.get(owner, []) if _name_key(r["account_name"]) not in drop]
        if notes:
            seen = {_name_key(n["account_name"]) for n in notes}
            attention[email] = [n for n in attention.get(email, []) if _name_key(n["account_name"]) not in seen] + notes
        _write_pending_file(by_email, attention)


def take_attention(email: str) -> list[dict]:
    """Окончательные ответы досылки для этого юзера, ещё не показанные; после чтения список пуст. Не бросает."""
    email = (email or "").lower()
    if not email:
        return []
    with _pending_lock:
        data = _read_pending_file()
        attention = _rows_by_owner(data, "attention")
        notes = attention.pop(email, [])
        if notes:
            try:
                _write_pending_file(_rows_by_owner(data, "by_email"), attention)
            except PendingSaveError:
                log.warning("Hub add: could not clear the shown notes; they will be shown again.")
        return notes


def add_to_hub(rows: list[dict], http: Http | None = None) -> dict:
    """POST /v1/my-accounts/add {rows} ключом юзера. Не бросает.

    {'status': 'no_key'} — ключа нет (или он не нашего вида), хаб не вызывался.
    {'status': 'ok', 'email', 'results': {ключ имени: {'status', 'by_name'?}}} — хаб ответил по строкам.
    {'status': 'offline', 'email', 'error'} — хаб не ответил или ответил временной ошибкой: строки стоит отложить.
    {'status': 'refused', 'email', 'error'} — хаб отказал по существу (4xx): откладывать бесполезно."""
    key = load_key()
    email = _email_of(key) if key else ""
    if not email:
        return {"status": "no_key"}
    if _uses_other_desktop_workspace(key):
        return {"status": "refused", "email": email, "error": "This account map belongs to another workspace."}
    http = http or _urllib_http
    # ACL-3498: in Web an account may be with several people; two Desktop computers have no common profile guard.
    body = json.dumps({"rows": [_add_row(r) for r in rows], **({"share": True} if _web_child() else {})}).encode("utf-8")
    try:
        status, _h, data = http("POST", hub_url() + "/v1/my-accounts/add",
                                {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                 "User-Agent": "acl-dashboard"}, body)
    except Exception as exc:  # noqa: BLE001 - нет сети и всё прочее: строки ждут следующей синхронизации
        log.info("Hub add: hub is unreachable (%s).", type(exc).__name__)
        return {"status": "offline", "email": email, "error": "the hub did not answer"}
    results = data.get("results") if status == 200 and isinstance(data, dict) else None
    if status == 200 and isinstance(results, list):
        out = {}
        for item in results:
            if isinstance(item, dict) and isinstance(item.get("account_name"), str):
                out[_name_key(item["account_name"])] = {"status": str(item.get("status") or ""),
                                                        "by_name": item.get("by_name"),
                                                        **({"shared": True} if item.get("shared") is True else {})}
        return {"status": "ok", "email": email, "results": out}
    if status >= 500 or status in _RETRY_STATUSES or status == 200:
        log.info("Hub add: hub answered %s.", status)
        return {"status": "offline", "email": email,
                "error": f"the hub answered HTTP {status}" if status else "the hub did not answer"}
    error = str(data.get("error") or "") if isinstance(data, dict) else ""
    log.info("Hub add: hub refused (%s).", status)
    return {"status": "refused", "email": email, "error": error or f"HTTP {status}"}


def flush_pending(http: Http, key: str) -> dict:
    """Дослать очередь юзера одним вызовом. Не бросает.

    added / already_mine — из очереди. taken и отказ хаба — из очереди в список «внимание» (юзер увидит).
    retry, строки нет в ответе, хаб не ответил — остаются в очереди.
    {'queued': имена в очереди до отправки, 'sent', 'left': имена, 'taken': [...], 'refused': n}."""
    email = _email_of(key)
    empty = {"queued": [], "sent": 0, "left": [], "taken": [], "refused": 0}
    if not email:
        return empty
    rows = load_pending(email)
    if not rows:
        return empty
    queued = [r["account_name"] for r in rows]
    answer = add_to_hub(rows, http)
    if answer["status"] == "no_key":
        return {**empty, "queued": queued, "left": queued}
    if answer["status"] == "offline":
        return {**empty, "queued": queued, "left": queued}
    done, notes, left, taken = [], [], [], []
    for r in rows:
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
            notes.append({**item, "reason": "taken"})
        elif status == "retry":
            left.append(name)
        else:
            done.append(name)
            notes.append({"account_name": name, "reason": "refused",
                          "error": answer.get("error") or f"the hub answered {status!r}"})
    _settle(email, done, notes)
    if notes:
        log.info("Hub add: %s queued accounts got a final answer the buyer will see.", len(notes))
    return {"queued": queued, "sent": len(done) - len(notes), "left": left, "taken": taken,
            "refused": sum(1 for n in notes if n["reason"] == "refused")}
