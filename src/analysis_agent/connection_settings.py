"""Team connection settings from one private Google Sheet (ACL-2306).

The library token and the BI credentials live in ONE private Google Sheet that
the team lead shares with named people (or the adopy.com domain). Nobody
forwards a key. A buyer signs in with their own Google account (the same user
OAuth and the same read-only token file the accounts sheet already uses), the
dashboard reads the sheet and stores the values in the machine settings
(`%LOCALAPPDATA%\\ACL\\.env`, through `config.paths.update_machine_env`).

Why a Sheet and not a Drive file found by name: the existing read-only token
already has the `spreadsheets.readonly` scope, so no new consent is needed;
`drive.readonly` (a restricted scope) would be required to search Drive. The
sheet id is configured (`ACL_CONNECTION_SHEET_ID` or `config/connection_file.json`);
it is not a secret, sharing controls access.

Revoke = unshare the sheet: the next read fails with "no access". Rotate = edit
the sheet: machines re-read it at every dashboard start (`refresh_on_start`) and
keep the last values in the machine settings for offline work.

Values never go to logs, telemetry, URLs or page responses. Errors are fixed
texts; status answers carry only booleans and counters.

ACL-3162: rows ``BI_CM_<code> | <name>`` carry the BI manager map. They never go
to ``.env``: they are written to the machine map file (``paths.get_bi_cm_map_path()``).
A sheet without such rows leaves the local map as it is, and the lead's publish
keeps the sheet's rows when the lead's own map is empty, so neither can wipe it.
"""
from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Callable

from config import paths

log = logging.getLogger(__name__)

LIBRARY_KEYS = ("ACL_LIBRARY_TOKEN", "ACL_LIBRARY_REPO")
BI_KEYS = ("BI_MYSQL_HOST", "BI_MYSQL_PORT", "BI_MYSQL_USER", "BI_MYSQL_PASSWORD",
           "BI_MYSQL_DATABASE", "BI_MYSQL_TABLE")
BI_OPTIONAL_KEYS = ("BI_STATS_ALL_CMS", "BI_TIMEZONE", "BI_DAY_BOUNDARY", "BI_CURRENCY")
ALLOWED_KEYS = LIBRARY_KEYS + BI_KEYS + BI_OPTIONAL_KEYS

_TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_\-]{20,255}")
_REPO_SHAPE = re.compile(r"[A-Za-z0-9_\-][A-Za-z0-9_.\-]*/[A-Za-z0-9_\-][A-Za-z0-9_.\-]*")
_HOST_SHAPE = re.compile(r"[A-Za-z0-9.\-]{1,253}")
_NAME_SHAPE = re.compile(r"[A-Za-z0-9_.\-]{1,64}")
_SIMPLE = re.compile(r"[A-Za-z0-9_.:+\- /]{1,64}")


class SettingsError(Exception):
    """Plain-language reason; never contains a setting value."""


# -- ACL-3162: BI manager map rows (BI_CM_<code> | name) ---------------------

_CM_KEY = re.compile(r"BI_CM_(\d{1,8})")
# Names go to a JSON file, never to .env: any script, marks, digits and punctuation are fine.
# Refused: empty, over 64 chars, not starting with a letter, control/format/line-separator
# characters and markup characters.
_CM_NAME_MAX = 64
_CM_NAME_REFUSED = set('<>"`{}\\')


def _cm_name_ok(name: str) -> bool:
    if not name or len(name) > _CM_NAME_MAX or not name[0].isalpha():
        return False
    return not any(ch in _CM_NAME_REFUSED or unicodedata.category(ch)[0] == "C"
                   or unicodedata.category(ch) in ("Zl", "Zp") for ch in name)
CM_MAP_COMMENT = "From the team connection file (ACL-3162)"


def _split_map_rows(values: dict) -> tuple[dict, dict]:
    """(other rows, valid map rows code -> name). Malformed map rows are dropped silently."""
    rest: dict = {}
    codes: dict = {}
    for key, value in values.items():
        match = _CM_KEY.fullmatch(str(key).strip().upper())
        if not match:
            rest[key] = value
            continue
        name = " ".join(str(value or "").split()) if len(str(value or "").splitlines()) <= 1 else ""
        if _cm_name_ok(name):
            codes[match.group(1)] = name
    return rest, codes


class RemoteValues(dict):
    """Validated connection values (the dict) plus the sheet's map rows (``cm_map``)."""

    def __init__(self, values: dict, cm_map: dict | None = None):
        super().__init__(values)
        self.cm_map = dict(cm_map or {})


def _local_cm_map() -> dict:
    try:
        from src.analysis_agent import cm_map

        return cm_map.load_cm_map()
    except Exception:
        return {}


def _write_cm_map(codes: dict) -> int:
    """Save the sheet's map to the machine file when it differs. Returns the codes saved (0 = not saved)."""
    if not codes:
        return 0
    try:
        target = paths.get_bi_cm_map_path()
        from src.analysis_agent import cm_map

        before = cm_map.read_bi_cm_map_file(target) or {}
        if before == codes:
            return len(codes)
        # The sheet is the team's source of truth and replaces the local map; say so when it shrinks.
        if len(codes) < len(before):
            log.warning("The team connection file has %d manager codes; this computer had %d. "
                        "The file's list replaces the local one.", len(codes), len(before))
        body = {"_comment": CM_MAP_COMMENT, "codes": dict(sorted(codes.items()))}
        paths._atomic_write(target, (json.dumps(body, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    except Exception:
        log.info("The BI manager map from the team connection file could not be saved on this computer.")
        return 0
    return len(codes)


# -- where the file is -------------------------------------------------------

def _config_file() -> dict:
    try:
        path = Path(__file__).resolve().parents[2] / "config" / "connection_file.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def sheet_id() -> str:
    explicit = (os.environ.get("ACL_CONNECTION_SHEET_ID") or "").strip()
    return explicit or str(_config_file().get("sheet_id") or "").strip()


def tab_name() -> str:
    return (os.environ.get("ACL_CONNECTION_SHEET_TAB") or "").strip() or str(_config_file().get("tab") or "connection")


# -- validation (before anything is saved) -----------------------------------

def _validate_one(key: str, value: str) -> str:
    value = (value or "").strip()
    # Printable ASCII only: line separators such as U+2028/U+0085 would split a .env line.
    if not value or any(not 0x20 <= ord(ch) <= 0x7E for ch in value):
        raise SettingsError(f"The team connection file has an empty or malformed {key}.")
    ok = True
    if key == "ACL_LIBRARY_TOKEN":
        ok = bool(_TOKEN_SHAPE.fullmatch(value))
    elif key == "ACL_LIBRARY_REPO":
        ok = bool(_REPO_SHAPE.fullmatch(value)) and ".." not in value
    elif key == "BI_MYSQL_HOST":
        ok = bool(_HOST_SHAPE.fullmatch(value))
    elif key == "BI_MYSQL_PORT":
        ok = value.isdigit() and 0 < int(value) < 65536
    elif key == "BI_MYSQL_DATABASE":
        ok = bool(_NAME_SHAPE.fullmatch(value))
    elif key in ("BI_MYSQL_TABLE", "BI_TIMEZONE", "BI_DAY_BOUNDARY", "BI_CURRENCY", "BI_STATS_ALL_CMS"):
        ok = bool(_SIMPLE.fullmatch(value))
    elif key == "BI_MYSQL_USER":
        ok = len(value) <= 128
    elif key == "BI_MYSQL_PASSWORD":
        ok = len(value) <= 512
    if not ok:
        raise SettingsError(f"The team connection file has a malformed {key}. Ask your team lead to fix it.")
    return value


def validate(values: dict, *, allow_empty: bool = False) -> dict:
    """Allowed keys only, every value well-formed, each connection complete."""
    clean: dict = {}
    for key, value in values.items():
        key = str(key).strip().upper()
        if key not in ALLOWED_KEYS:
            continue  # unknown rows are ignored, never applied
        if value is None or not str(value).strip():
            continue
        clean[key] = _validate_one(key, str(value))
    bi_core = [k for k in ("BI_MYSQL_HOST", "BI_MYSQL_USER", "BI_MYSQL_PASSWORD") if k in clean]
    if bi_core and len(bi_core) != 3:
        raise SettingsError("The team connection file has incomplete BI settings. Ask your team lead to fix it.")
    if not clean and not allow_empty:
        raise SettingsError("The team connection file has no connection settings yet. Ask your team lead to fill it.")
    return clean


# -- reading the sheet -------------------------------------------------------

SIGN_IN_TIMEOUT_SECONDS = 180
_READONLY = ["https://www.googleapis.com/auth/spreadsheets.readonly", "openid",
             "https://www.googleapis.com/auth/userinfo.email"]  # ACL-2899: + email для входа в хаб


def _token_path() -> Path:
    return Path(paths.get_google_oauth_token_path())


def has_google_token() -> bool:
    try:
        from config import token_vault

        data = json.loads(token_vault.read_secret_text(_token_path()))
        return bool(data.get("refresh_token"))
    except Exception:
        return False


# -- ACL-3011: какой Google-аккаунт вошёл, и выход ----------------------------

USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"


def _email_cache_path() -> Path:
    """Рядом с токеном: email не секрет, но живёт и умирает вместе со входом."""
    t = _token_path()
    return t.with_name(t.stem + "_email.json")


def _signed_out_marker() -> Path:
    t = _token_path()
    return t.with_name(t.stem + "_signed_out.flag")


def _signed_out() -> bool:
    # Метка работает только пока токена нет: другой вход (тот же файл токена) снимает «вышел».
    try:
        return _signed_out_marker().is_file() and not has_google_token()
    except OSError:
        return False


def _fetch_email(access: str | None = None) -> str:
    """Один запрос userinfo с access-токеном сохранённого входа. Токен наружу не идёт."""
    try:
        import urllib.request

        from src.web import user_accounts

        access = user_accounts._google_access_token() if access is None else access
        if not access:
            return ""
        req = urllib.request.Request(USERINFO_URL, headers={"Authorization": "Bearer " + access})
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - фиксированный https-адрес Google
            data = json.loads(resp.read().decode("utf-8"))
        email = str((data or {}).get("email") or "").strip()
        return email if "@" in email and (data or {}).get("email_verified") is True else ""
    except Exception:
        return ""


def account_email(fetch: Callable[[], str] | None = None) -> str:
    """Email вошедшего аккаунта; пусто, если не вошли. Кэш рядом с токеном, запрос в Google
    только когда email ещё не сохранён."""
    if not has_google_token():
        return ""
    cache = _email_cache_path()
    try:
        saved = str(json.loads(cache.read_text(encoding="utf-8")).get("email") or "").strip()
        if saved:
            return saved
    except Exception:
        pass
    email = (fetch or _fetch_email)()
    if email:
        remember_account_email(email)
    return email


def remember_account_email(email: str) -> None:
    try:
        paths._atomic_write(_email_cache_path(), json.dumps({"email": email}).encode("utf-8"))
    except OSError:
        pass


def clear_account_email() -> None:
    _email_cache_path().unlink(missing_ok=True)


def account_state(fetch: Callable[[], str] | None = None) -> dict:
    signed = has_google_token()
    return {"signed_in": signed, "email": account_email(fetch) if signed else ""}


def sign_out() -> dict:
    """Удаляет только токен Google этого дашборда и кэш email. Черновики, карта аккаунтов,
    кэш библиотеки, ключ хаба и .env не трогаются; на других компьютерах ничего не отзывается."""
    for path in (_token_path(), _email_cache_path()):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    try:
        _signed_out_marker().write_text("1", encoding="utf-8")
    except OSError:
        pass
    return {"signed_in": False, "email": ""}


def _service(interactive: bool):
    """Sheets service as the employee's own Google account; None when not signed in."""
    token = _token_path()
    if not interactive:
        if not has_google_token():
            return None
        try:
            import google.auth.transport.requests
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build

            from config import token_vault

            from src.analysis_agent import gsheet_accounts as _ga

            saved = json.loads(token_vault.read_secret_text(token))
            # ACL-2899: старый токен читает таблицу под своими правами, пока не будет нового входа
            creds = Credentials.from_authorized_user_info(saved, _ga.saved_token_scopes(saved))
            if not creds.valid:
                creds.refresh(google.auth.transport.requests.Request())
            return build("sheets", "v4", credentials=creds, cache_discovery=False)
        except Exception:
            return None
    from src.analysis_agent import gsheet_accounts as ga

    client = Path(paths.get_google_oauth_client_path())
    if not paths.is_valid_google_oauth_client(client):
        raise SettingsError("Google sign-in is not set up on this computer (oauth_client.json is missing or "
                            "empty). Ask your team lead for it, or update ACL to the latest version.")
    try:
        service = ga._build_sheets_service_oauth(str(client), str(token), timeout_seconds=SIGN_IN_TIMEOUT_SECONDS,
                                               require_identity=True, force_login=True)
    except Exception:
        service = None
    if service is None:
        raise SettingsError("Sign-in was not finished. Try again.")
    return service


def _http_status(exc: BaseException) -> int:
    resp = getattr(exc, "resp", None)
    try:
        return int(getattr(resp, "status", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _sheet_rows(result) -> dict:
    rows = (result or {}).get("values") or []
    return {str(r[0]).strip(): str(r[1]) for r in rows if len(r) >= 2 and str(r[0]).strip()}


def read_remote(service=None, *, interactive: bool = False) -> RemoteValues:
    """Rows `KEY | value` of the team connection sheet, validated; map rows apart (ACL-3162)."""
    sid = sheet_id()
    if not sid:
        raise SettingsError("The team connection file is not configured in this build. Ask your team lead.")
    if service is None:
        service = _service(interactive)
    if service is None:
        raise SettingsError("Not signed in with Google. Press Sign in with Google.")
    try:
        result = service.spreadsheets().values().get(
            spreadsheetId=sid, range=f"'{tab_name()}'!A:B").execute()
    except Exception as exc:  # noqa: BLE001 - Google error text can carry ids; use fixed texts
        status = _http_status(exc)
        if status in (403, 404):
            raise SettingsError("No access to the ACL connection file. Ask your team lead to share it "
                                "with your Adopy Google account.") from None
        if status == 400:
            raise SettingsError("The ACL connection file has no connection tab. Ask your team lead to fix it.") from None
        raise SettingsError("Could not read the ACL connection file. Check the internet connection and try again.") from None
    values, codes = _split_map_rows(_sheet_rows(result))
    return RemoteValues(validate(values, allow_empty=True) if codes else validate(values), codes)


# -- writing the machine settings --------------------------------------------

def _clear_text_secrets() -> set:
    try:
        from config import token_vault

        return token_vault.clear_text_secret_keys(paths.get_machine_env_path())
    except Exception:
        return set()


def apply(values: dict, writer: Callable[[dict], Any] | None = None) -> dict:
    """Validate, then save to the machine settings only. Nothing is saved on error.

    ACL-3162: map rows go to the machine map file, never to `.env`; no map rows = the map is left as it is.
    """
    if isinstance(values, RemoteValues):
        codes = values.cm_map
        values = dict(values)
    else:
        values, codes = _split_map_rows(values)
    clean = validate(values, allow_empty=True) if codes else validate(values)
    # ACL-2330: a secret whose stored line is still clear text is rewritten even when the value is the same,
    # so it gets encrypted (the vault migration leaves such lines it cannot move on its own).
    clear = _clear_text_secrets()
    changed = {k: v for k, v in clean.items() if (os.environ.get(k) or "").strip() != v or k in clear}
    if changed:
        try:
            (writer or paths.update_machine_env)(changed)
        except Exception:
            raise SettingsError("The settings are valid, but they could not be saved in this machine's settings.") from None
        if "ACL_LIBRARY_TOKEN" in changed or "ACL_LIBRARY_REPO" in changed:
            try:
                from src.analysis_agent import team_library as tl

                tl.use_backend(None)
            except Exception:
                pass
    saved = _write_cm_map(codes)
    return {"updated": len(changed), "library": "ACL_LIBRARY_TOKEN" in clean, "bi": "BI_MYSQL_HOST" in clean,
            "cm_map": saved}


def sign_in(writer: Callable[[dict], Any] | None = None, service=None) -> dict:
    """Interactive: Google sign-in, read the sheet, save the values. Checks are separate."""
    values = read_remote(service, interactive=True)
    try:
        _signed_out_marker().unlink()
    except OSError:
        pass
    return apply(values, writer)


def refresh_on_start() -> dict | None:
    """Silent re-read at dashboard start. No sign-in, no popups; failures keep the stored values."""
    try:
        if not sheet_id() or not has_google_token():
            return None
        return apply(read_remote(interactive=False))
    except SettingsError as exc:
        log.info("Team connection settings were not refreshed: %s", exc)
    except Exception:
        log.info("Team connection settings were not refreshed.")
    return None


# -- checks (one read per connection) ----------------------------------------

def check_library() -> dict:
    if paths.is_web_child():
        from src.analysis_agent import team_library as tl
        configured = tl.configured()
        try:
            for kind in ("targets", "ad_texts"):
                tl.fetch(kind)
        except tl.LibraryError:
            return {"name": "Team library", "ok": False, "configured": configured,
                    "line": "Check the Team Library settings on the Web server."}
        return {"name": "Team library", "ok": True, "configured": True,
                "line": "Team library connected on the Web server"}
    token = (os.environ.get("ACL_LIBRARY_TOKEN") or "").strip()
    if not token or _signed_out():
        return {"name": "Team library", "ok": False, "configured": False,
                "line": "Team library: not connected"}
    from src.analysis_agent import team_library as tl

    repo = (os.environ.get("ACL_LIBRARY_REPO") or "").strip() or tl.DEFAULT_REPO
    branch = (os.environ.get("ACL_LIBRARY_BRANCH") or "").strip() or tl.DEFAULT_BRANCH
    try:
        be = tl.GitHubBackend(repo, token, branch)
        counts = {}
        for kind in ("targets", "ad_texts"):
            counts[kind] = len(tl._parse(kind, be.get(tl.FILES[kind][0]))[tl.FILES[kind][1]])
    except tl.LibraryError as exc:
        return {"name": "Team library", "ok": False, "configured": True,
                "line": "Team library: " + str(exc).replace(token, "[redacted]")}
    except Exception:
        return {"name": "Team library", "ok": False, "configured": True,
                "line": "Team library: could not be checked. Try again in a moment."}
    return {"name": "Team library", "ok": True, "configured": True,
            "line": f"Team library: connected ({counts['targets']} targets, {counts['ad_texts']} texts)"}


def check_bi() -> dict:
    from src.analysis_agent import bi_stats

    if not bi_stats.bi_enabled() or _signed_out():
        return {"name": "BI", "ok": False, "configured": False, "line": "BI: not connected"}
    try:
        cfg = bi_stats._settings()
        conn = bi_stats._connect(cfg)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.execute(f"SELECT MAX(`DATE`) FROM {bi_stats._table_ref(cfg)}")
                last = cur.fetchone()[0]
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return {"name": "BI", "ok": False, "configured": True,
                "line": "BI: could not connect (" + bi_stats.describe_error(exc) + ")"}
    return {"name": "BI", "ok": True, "configured": True,
            "line": f"BI: connected (last data date {str(last)[:10] if last else 'unknown'})"}


def check_multilogin() -> dict:
    """Local only (no network): is an automation token saved here? Connected in Accounts."""
    on = any((os.environ.get(f"MULTILOGIN_AUTOMATION_TOKEN_{slot}") or "").strip() for slot in "AB")
    return {"name": "Multilogin", "ok": on, "configured": on,
            "line": "Multilogin: connected" if on else "Multilogin: not connected (press Connect Multilogin on the Accounts screen)"}


def check_cm_map() -> dict:
    """ACL-3162: local only. A count, never names."""
    count = len(_local_cm_map())
    if count:
        return {"name": "Manager map", "ok": True, "configured": True, "line": f"Manager map: {count} managers"}
    try:
        from src.analysis_agent import cm_map

        state = cm_map.map_state()
    except Exception:
        state = "unusable"
    if state == "unusable":
        return {"name": "Manager map", "ok": False, "configured": True,
                "line": "Manager map: the file on this computer cannot be read \u2014 ask your team lead"}
    return {"name": "Manager map", "ok": False, "configured": False,
            "line": "Manager map: missing \u2014 sign in to the team connection file"}


def check_connections() -> list:
    """The two connections the team file provides; one read each."""
    return [check_library(), check_bi()]


def check_all() -> list:
    """Dashboard Connections: library, BI, Multilogin, manager map."""
    return check_connections() + [check_multilogin(), check_cm_map()]


def bi_accounts_for_manager(name: str) -> list:
    """Account aliases of one campaign manager, read from BI (CM_ID mapped by name)."""
    from src.analysis_agent import bi_stats

    codes = [c for c, n in bi_stats.load_cm_map().items() if n.casefold() == (name or "").strip().casefold()]
    if not codes:
        return []
    cfg = bi_stats._settings()
    conn = bi_stats._connect(cfg)
    try:
        with conn.cursor() as cur:
            marks = ", ".join(["%s"] * len(codes))
            cur.execute(f"SELECT DISTINCT `ACCOUNT_ALIAS` FROM {bi_stats._table_ref(cfg)} "
                        f"WHERE `CM_ID` IN ({marks})", codes)
            rows = cur.fetchall()
    finally:
        conn.close()
    return sorted({str(r[0]).strip() for r in rows if r and str(r[0] or "").strip()}, key=str.casefold)


# -- Connections status for the dashboard (no values) ------------------------

def status() -> dict:
    """Which connections are configured here. Booleans and masks only, never values."""
    from src.analysis_agent import bi_stats

    token = (os.environ.get("ACL_LIBRARY_TOKEN") or "").strip()
    bi = bi_stats.bi_enabled()
    multilogin = any((os.environ.get(f"MULTILOGIN_AUTOMATION_TOKEN_{slot}") or "").strip() for slot in "AB")
    return {
        "multilogin": {"configured": multilogin, "masked": "********" if multilogin else ""},
        "source_line": "Source: BI" if bi else "Source: saved history (BI not connected)",
        "file_configured": bool(sheet_id()),
        "signed_in": has_google_token(),
        "library": {"configured": bool(token), "masked": "********" if token else ""},
        "bi": {"configured": bi, "masked": "********" if bi else ""},
        "cm_map": len(_local_cm_map()),
    }


# -- lead: publish what the RUNNING dashboard loaded -------------------------

def shareable() -> dict:
    """Values the running dashboard actually loaded (effective environment)."""
    out = {k: (os.environ.get(k) or "").strip() for k in ALLOWED_KEYS}
    return {k: v for k, v in out.items() if v}


def shareable_report() -> dict:
    """What this machine can publish, without values; says clearly what is missing."""
    have = shareable()
    lib = "ACL_LIBRARY_TOKEN" in have
    bi = all(k in have for k in ("BI_MYSQL_HOST", "BI_MYSQL_USER", "BI_MYSQL_PASSWORD"))
    notes = []
    if not lib:
        notes.append("This computer has no team library token to share.")
    if not bi:
        notes.append("This computer has no BI connection to share.")
    return {"library": lib, "bi": bi, "notes": notes, "can_publish": lib or bi}


def _other_sheet_ids() -> set:
    """Ids of the company-wide telemetry and accounts sheets: never a publish target."""
    ids = set()
    try:
        ids.add(paths.DEFAULT_TELEMETRY_SHEET_ID)
        ids.add((os.environ.get("GSHEET_TELEMETRY_ID") or "").strip())
        from src.analysis_agent import gsheet_accounts as ga

        ids.add(ga.DEFAULT_ACCOUNTS_SHEET_ID)
        ids.add((os.environ.get("GSHEET_ACCOUNTS_ID") or "").strip())
    except Exception:
        pass
    ids.discard("")
    return ids


def publish(service=None) -> dict:
    """Write the effective values into the team sheet (lead only; needs edit access)."""
    report = shareable_report()
    if not report["can_publish"]:
        raise SettingsError(" ".join(report["notes"]))
    have = shareable()
    if not report["bi"]:
        have = {k: v for k, v in have.items() if k not in BI_KEYS + BI_OPTIONAL_KEYS}
    if not report["library"]:
        have = {k: v for k, v in have.items() if k not in LIBRARY_KEYS}
    validate(have)
    sid = sheet_id()
    if not sid:
        raise SettingsError("The team connection file is not configured in this build.")
    if sid in _other_sheet_ids():
        raise SettingsError("The team connection file id is the same as another team sheet. "
                            "Nothing was published.")
    if service is None:
        from src.fb_ads_rpa import telemetry_sync as ts

        service = ts._service_oauth(sid)  # write-scope user token, separate from the read token
    tab = tab_name()
    try:
        existing = service.spreadsheets().values().get(spreadsheetId=sid, range=f"'{tab}'!A:B").execute()
    except Exception as exc:  # noqa: BLE001
        if _http_status(exc) == 400:
            raise SettingsError("The ACL connection file has no connection tab. Nothing was published.") from None
        raise SettingsError("Could not open the ACL connection file. You need edit access to it.") from None
    # ACL-3162: the lead's own map; an empty one keeps the sheet's map rows exactly as they are
    # (also rows this build cannot read), so a publish never wipes or trims the team map.
    local = _split_map_rows({f"BI_CM_{c}": n for c, n in _local_cm_map().items()})[1]
    if local:
        map_rows = [[f"BI_CM_{c}", n] for c, n in sorted(local.items(), key=lambda item: (len(item[0]), item[0]))]
    else:
        map_rows = [[k, v] for k, v in _sheet_rows(existing).items() if str(k).strip().upper().startswith("BI_CM_")]
    rows = [[k, v] for k, v in sorted(have.items())] + map_rows
    try:
        service.spreadsheets().values().clear(spreadsheetId=sid, range=f"'{tab}'!A:B", body={}).execute()
        service.spreadsheets().values().update(
            spreadsheetId=sid, range=f"'{tab}'!A1", valueInputOption="RAW",
            body={"values": rows}).execute()
    except Exception:
        raise SettingsError("Could not write the ACL connection file. You need edit access to it.") from None
    return {"published": True, "library": report["library"], "bi": report["bi"], "notes": report["notes"],
            "cm_map": len(map_rows)}
