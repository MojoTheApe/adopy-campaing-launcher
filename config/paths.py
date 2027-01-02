"""Paths and durable per-machine configuration for ACL.

Code is updated/re-cloned; account maps, tokens and operator settings are not.
All writers therefore target the OS-local ACL directory and use atomic file
replacement.  Checkout-local files are read only as a one-time legacy source.
"""
import contextlib
import csv
import errno
import io
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

# Файлы по умолчанию на рабочем столе: Upload FB.xlsx (аккаунты/офферы для
# выгрузки) и папка Creatives. Статистика к ним не относится: ACL-3094 — она
# приходит только из BI и локального архива (bi_archive), книги больше нет.
#
# Defaults are built from the CURRENT user's Desktop, not a literal
# C:\Users\<owner>\... — on this machine they resolve to exactly the same
# paths as before, but on a media buyer's machine running ACL they point at
# that buyer's own Desktop instead of at a stranger's, which cannot exist. A
# missing file is then an honest "your file isn't there" rather than a
# confusing error naming someone else's account.
_DESKTOP = os.path.join(os.path.expanduser("~"), "Desktop")

UPLOAD_FB_EXCEL_DEFAULT = os.path.join(_DESKTOP, "Upluad FB.xlsx")
CREATIVES_ROOT_DEFAULT = os.path.join(_DESKTOP, "Creatives")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
AD_ACCOUNT_MAP_DEFAULT = str(PROJECT_ROOT / "config" / "ad_account_map.csv")
AD_ACCOUNT_MAP_EXAMPLE = str(PROJECT_ROOT / "config" / "ad_account_map.example.csv")
ENV_EXAMPLE = str(PROJECT_ROOT / ".env.example")


def get_upload_fb_excel_path() -> str:
    """Path to Upload FB.xlsx (Accounts, Main, offers) — for agent 5 (Jira tasks)."""
    return os.environ.get("UPLOAD_FB_EXCEL", "").strip() or UPLOAD_FB_EXCEL_DEFAULT


def get_creatives_root() -> str:
    """Root folder for creative files (.mp4 / .jpeg); searched recursively by filename."""
    return os.environ.get("FB_CREATIVES_ROOT", "").strip() or CREATIVES_ROOT_DEFAULT


def get_local_config_dir() -> str:
    """Per-machine config that must NEVER travel with the code.

    ACL is moving from "one repo on the owner's machine" to a launcher installed
    on every media buyer's computer, updated from the shared work repo. That
    only works if the repo carries code and the machine carries its own
    accounts: ten buyers have ten different account maps, and a file living in
    git would both overwrite theirs on update and push theirs to a repository
    outside developers can read.

    Override with ACL_CONFIG_DIR. Default is the OS's own per-user data
    location, deliberately OUTSIDE the checkout so that deleting or re-cloning
    the repo cannot take a buyer's configuration with it.
    """
    explicit = os.environ.get("ACL_CONFIG_DIR", "").strip()
    if explicit:
        return unvirtualize_path(explicit)
    return _default_config_dir()


def _default_config_dir() -> str:
    base = get_real_local_appdata()
    if base:  # Windows — every buyer machine today
        return os.path.join(base, "ACL")
    if sys.platform == "darwin":  # macOS: где Finder и установщик ищут данные программ
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support", "ACL")
    return os.path.join(os.path.expanduser("~"), ".config", "acl")


def person_dir(base: "str | os.PathLike | None" = None) -> str:
    """ACL-3603: the folder of the signed-in person's own files (accounts, countries, drafts, jobs).

    ``base`` is the settings folder. The same folder for the person whose cache it holds and in Web."""
    from config import signed_in

    return str(signed_in.folder(base if base is not None else get_local_config_dir()))


def harden_machine_dir(directory: str | None = None) -> None:
    """Машинная папка видна только владельцу: папка 0700, файлы верхнего уровня 0600.

    На Mac/Linux в ней токены и пароли прокси, а по умолчанию новые файлы
    читаются всеми пользователями компьютера. На Windows права папки в
    профиле пользователя уже личные, поэтому там ничего не делаем. Папку
    не создаём, вложенные каталоги не трогаем, ошибки глотаем: это
    не должно мешать запуску.
    """
    if os.name == "nt":
        return
    try:
        target = directory if directory else get_local_config_dir()
        if not os.path.isdir(target):
            return
        os.chmod(target, 0o700)
        with os.scandir(target) as it:
            for entry in it:
                try:
                    if entry.is_file(follow_symlinks=False):
                        os.chmod(entry.path, 0o600)
                except OSError:
                    continue  # один файл не лишает защиты остальные
    except OSError:
        pass


def config_identity(directory: str | os.PathLike | None = None) -> str:
    """Чей это ACL: короткий отпечаток каталога настроек, а не сам путь.

    На одной машине могут жить два человека — два пользователя Windows или
    удалённый стол, — и у каждого свой %LOCALAPPDATA%, а порт общий. Лаунчер
    видел на 9090 «какой-то ACL» и открывал его как свой: второй человек
    молча попадал в дешборд первого, с чужими аккаунтами (ACL-1309, 24.09).

    Отпечаток, а не путь: `/health` доступен любому процессу на машине, и
    путь в нём выдал бы имя чужой учётной записи. Для сравнения «мой или
    нет» хватает хэша.
    """
    import hashlib

    path = os.path.normcase(os.path.realpath(str(directory or get_local_config_dir())))
    return hashlib.sha256(path.encode("utf-8")).hexdigest()[:16]


# --- One settings folder for every launch path (ACL-1680) -------------------
# A process started from Claude Desktop runs inside its MSIX package, where
# Windows hands it a *virtualised* %LOCALAPPDATA%:
#   C:\Users\X\AppData\Local\Packages\<Package>\LocalCache\Local
# ``ACL`` under that root is a private copy, not the folder Explorer, the
# installer and the buyer's own shortcut use. Every launcher must therefore
# resolve the REAL folder the same way; this is that one place.
_VIRTUAL_APPDATA = re.compile(
    r"^(?P<real>.+?)[\\/]Packages[\\/][^\\/]+[\\/]LocalCache[\\/]Local(?P<rest>(?:[\\/].*)?)$",
    re.IGNORECASE,
)


def unvirtualize_path(path: str) -> str:
    r"""Map a path inside an MSIX package's virtual AppData\Local to the real one.

    Anything that is not such a path is returned unchanged, so an explicit
    ACL_CONFIG_DIR that points elsewhere (tests, portable installs) is honoured.
    """
    match = _VIRTUAL_APPDATA.match(path or "")
    if not match:
        return path
    return match.group("real") + match.group("rest").replace("/", "\\")


def get_real_local_appdata() -> str:
    r"""The real per-user ``AppData\Local``, or "" off Windows / when unknown.

    Starts from %LOCALAPPDATA%; when that is the package-virtualised root the
    real one is derived from it (``USERPROFILE`` is not virtualised and is the
    fallback when %LOCALAPPDATA% is missing).
    """
    base = os.environ.get("LOCALAPPDATA", "").strip()
    if base:
        return unvirtualize_path(base)
    profile = os.environ.get("USERPROFILE", "").strip()
    if profile and os.name == "nt":
        return os.path.join(profile, "AppData", "Local")
    return ""


# ── своя установка ACL.exe (ACL-3145) ─────────────────────────────────────
# Установщик всегда кладёт версии в Programs\ACL текущего пользователя. Копия,
# которую запустил ярлык на панели задач, может лежать в чужом профиле: тогда
# обновление всё равно ставит, ищет и запускает СВОЮ копию.
_ANY_PROFILE_VERSION_EXE = re.compile(
    r"(?i)[\\/]AppData[\\/]Local[\\/]Programs[\\/]ACL[\\/]versions[\\/][^\\/]+[\\/]ACL\.exe$")


def own_programs_dir() -> Path | None:
    r"""The current user's ``%LOCALAPPDATA%\Programs\ACL`` (the installer's folder), or None when unknown."""
    base = get_real_local_appdata()
    return Path(base) / "Programs" / "ACL" if base else None


@dataclass(frozen=True)
class RunningCopy:
    r"""Where the running ACL.exe is, compared with the user's own install folder.

    ``kind``: ``own`` (inside the own ``versions``), ``other_profile`` (another
    profile's ``Programs\ACL\versions``), ``custom_location`` or ``unknown``.
    """

    kind: str
    running: str
    own_folder: str


def _comparable(path: str) -> str:
    # CI идёт и на ubuntu, и на windows: normcase на ubuntu ничего не делает.
    return os.path.realpath(path).replace("\\", "/").casefold()


def classify_running_copy(exe, own_programs) -> RunningCopy:
    """Classify ``exe`` against ``own_programs``. Never raises; on any error the kind is ``unknown``."""
    try:
        running = os.path.realpath(os.fspath(exe))
        if own_programs is None:
            return RunningCopy("unknown", running, "")
        own_folder = os.path.realpath(os.fspath(own_programs))
        versions = _comparable(os.path.join(own_folder, "versions")).rstrip("/") + "/"
        if _comparable(running).startswith(versions):
            kind = "own"
        elif _ANY_PROFILE_VERSION_EXE.search(running):
            kind = "other_profile"
        else:
            kind = "custom_location"
        return RunningCopy(kind, running, own_folder)
    except Exception as exc:  # noqa: BLE001 - classification is advisory, never fatal
        # Только класс ошибки: её текст может содержать путь с именем пользователя.
        logging.getLogger(__name__).warning("running copy could not be classified: %s", type(exc).__name__)
        return RunningCopy("unknown", "", "")


def display_exe_path(copy: RunningCopy) -> str:
    r"""A path of the running copy that is safe to record: no user names, no full folders.

    ``own``: ``%LOCALAPPDATA%\Programs\ACL\versions\<v>\ACL.exe``; ``other_profile``:
    ``…\Users\<other profile>\AppData\Local\Programs\ACL\versions\<v>\ACL.exe``;
    ``custom_location``: ``…\ACL.exe``; otherwise the file name only.
    """
    parts = [p for p in re.split(r"[\\/]", copy.running or "") if p]
    name = parts[-1] if parts else "ACL.exe"
    parent = parts[-2] if len(parts) > 1 else ""
    if copy.kind == "own" and parent:
        return f"%LOCALAPPDATA%\\Programs\\ACL\\versions\\{parent}\\{name}"
    if copy.kind == "other_profile" and parent:
        return f"…\\Users\\<other profile>\\AppData\\Local\\Programs\\ACL\\versions\\{parent}\\{name}"
    if copy.kind == "custom_location":
        # Папки вне Programs\ACL могут называться именем человека: только имя файла.
        return f"…\\{name}"
    return name


def is_config_dir_explicit() -> bool:
    """True when ACL_CONFIG_DIR points somewhere other than the OS default folder (ACL-2334).

    The launchers pin the default folder into ACL_CONFIG_DIR themselves, so a value equal to the default
    does not count as an operator's choice.
    """
    explicit = os.environ.get("ACL_CONFIG_DIR", "").strip()
    if not explicit:
        return False
    norm = lambda p: os.path.normcase(os.path.normpath(p))  # noqa: E731
    return norm(unvirtualize_path(explicit)) != norm(_default_config_dir())


def is_virtualized_environment() -> bool:
    """True when this process sees the package-virtualised %LOCALAPPDATA%."""
    base = os.environ.get("LOCALAPPDATA", "").strip()
    return bool(base) and unvirtualize_path(base) != base


def get_shadow_config_dirs() -> list[str]:
    r"""Other ``ACL`` folders that may hold a divergent copy of the settings.

    These are the per-package virtual copies
    (``Packages\*\LocalCache\Local\ACL``) under the real AppData, excluding
    the folder in use now.
    """
    real = get_real_local_appdata()
    if not real:
        return []
    current = os.path.normcase(os.path.normpath(get_local_config_dir()))
    found: list[str] = []
    packages = os.path.join(real, "Packages")
    try:
        names = sorted(os.listdir(packages))
    except OSError:
        return []
    for name in names:
        candidate = os.path.join(packages, name, "LocalCache", "Local", "ACL")
        if os.path.isdir(candidate) and os.path.normcase(os.path.normpath(candidate)) != current:
            found.append(candidate)
    return found


def pin_config_dir_env() -> str:
    """Make ACL_CONFIG_DIR explicit for this process and every child it starts.

    Called first by every launcher (exe, serve.py behind start_dashboard.bat,
    installer scripts) so they all agree on one folder.
    """
    resolved = get_local_config_dir()
    os.environ["ACL_CONFIG_DIR"] = resolved
    return resolved


def get_obsidian_dashboard_dir() -> Path | None:
    """The team's Obsidian "дешборд" folder, or None when this machine has none.

    ACL_OBSIDIAN_DIR wins when it points at an existing folder. Otherwise the
    known locations are tried in order: the owner's machine keeps the vault at
    ~/Desktop/Obsidian/дешборд, other machines still use the older
    ~/Desktop/Obsidian/Kuwait Forms/дешборд. Callers must handle None (warn
    and carry on) instead of writing into a folder that does not exist.
    """
    candidates: list[Path] = []
    explicit = os.environ.get("ACL_OBSIDIAN_DIR", "").strip()
    if explicit:
        candidates.append(Path(explicit))
    obsidian = Path.home() / "Desktop" / "Obsidian"
    candidates.append(obsidian / "дешборд")
    candidates.append(obsidian / "Kuwait Forms" / "дешборд")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


OBSIDIAN_MISSING_WARNING = "Obsidian vault not found; set ACL_OBSIDIAN_DIR"


WEB_USER_ENV = "ACL_WEB_USER"
SHARED_ENV_ENV = "ACL_SHARED_ENV"


def is_web_child() -> bool:
    """ACL-3098: процесс — ребёнок веб-шлюза одного сотрудника (шлюз задал ACL_WEB_USER)."""
    return bool((os.environ.get(WEB_USER_ENV) or "").strip())


def get_runtime_workspace() -> Path:
    """Writable runtime data survives replacement of a frozen installation."""
    import sys
    if is_web_child():
        # ACL-3098 M7: телеметрия, снимки и ранги вариаций — свои у каждого сотрудника.
        return Path(get_local_config_dir()) / "runtime"
    if getattr(sys, "frozen", False):
        return Path(get_local_config_dir()) / "workspace"
    return PROJECT_ROOT


#: ACL-3591: on the Web the Multilogin connection is one for the whole team. These keys are written to and
#: read from the shared settings file only; a personal copy never counts.
SHARED_MLX_KEYS = tuple(f"MULTILOGIN_{kind}_{slot}" for slot in "AB"
                        for kind in ("AUTOMATION_TOKEN", "WORKSPACE", "WORKSPACE_ID"))
_shared_mlx_lock = threading.RLock()
_shared_mlx_seen: tuple | None = None


def _web_shared_env_path() -> str:
    return (os.environ.get(SHARED_ENV_ENV) or "").strip() if is_web_child() else ""


def refresh_shared_multilogin(*, force: bool = False) -> None:
    """ACL-3591: bring this process up to the shared Multilogin connection; nothing outside the Web.

    Cheap: the file is read again only when it was replaced or changed. An unreadable file keeps
    the values the process already has.
    """
    global _shared_mlx_seen
    shared = _web_shared_env_path()
    if not shared:
        return
    with _shared_mlx_lock:
        try:
            info = os.stat(shared)
            seen = (shared, info.st_mtime_ns, info.st_size, info.st_ino)
            if seen == _shared_mlx_seen and not force:
                return
            from dotenv import dotenv_values

            with open(shared, encoding="utf-8-sig") as stream:
                values = dotenv_values(stream=stream, interpolate=False)
        except (ImportError, OSError, UnicodeError):
            return
        from config import token_vault

        changed = False
        for key in SHARED_MLX_KEYS:
            try:
                value = token_vault.decode_env_value(values.get(key) or "")
            except token_vault.VaultError:
                print(f"[config] the shared {key} is stored for another Windows user or is damaged; "
                      "connect it again", file=sys.stderr)
                value = ""
            if value:
                changed = changed or os.environ.get(key) != value
                os.environ[key] = value
            else:
                changed = os.environ.pop(key, None) is not None or changed
        _shared_mlx_seen = seen
        if changed:
            token_vault.reset_secret_cache()


def get_machine_env_path() -> str:
    return os.path.join(get_local_config_dir(), ".env")


def get_repo_env_path() -> str:
    return str(PROJECT_ROOT / ".env")


def get_draft_status_path() -> str:
    """Persistent operator verdicts survive an update or re-clone."""
    return os.path.join(person_dir(), "draft_status.json")


def get_publish_history_path() -> str:
    """ACL-2292: one JSON line per finished publish job, survives a dashboard restart."""
    return os.path.join(person_dir(), "publish_history.jsonl")


def is_valid_google_oauth_client(path) -> bool:
    """ACL-2319: True only for a file that parses as JSON with a client id.

    An empty or broken file (release 1315 shipped an empty one) counts as absent.
    """
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    for key in ("installed", "web"):
        section = payload.get(key)
        if isinstance(section, dict) and str(section.get("client_id") or "").strip():
            return True
    return False


def get_google_oauth_client_path() -> str:
    """OAuth client JSON used by the dashboard and telemetry consent flows.

    New installs keep it with machine configuration. Existing installs may
    still have the ignored legacy file inside ``config/``; it remains a
    read-only fallback until the migration copies it out of the checkout.
    ACL-2319: an invalid or empty file is skipped, so a valid bundled copy
    wins over a broken machine-local one.
    """
    explicit = os.environ.get("GSHEET_OAUTH_CLIENT", "").strip()
    if explicit:
        return explicit if os.path.isabs(explicit) else str(PROJECT_ROOT / explicit)
    local = os.path.join(get_local_config_dir(), "oauth_client.json")
    if is_valid_google_oauth_client(local):
        return local
    legacy = str(PROJECT_ROOT / "config" / "oauth_client.json")
    return legacy if is_valid_google_oauth_client(legacy) else local


def get_google_oauth_token_path() -> str:
    """Read-only Sheets token, always machine-local unless explicitly set."""
    explicit = os.environ.get("GSHEET_OAUTH_TOKEN", "").strip()
    if explicit:
        return explicit if os.path.isabs(explicit) else str(PROJECT_ROOT / explicit)
    return os.path.join(get_local_config_dir(), "token_accounts.json")


#: Сколько ждать, пока чужой открытый дескриптор освободит цель.
#:
#: На Windows `os.replace` падает с `PermissionError [WinError 5]`, если файл
#: в этот момент кем-то открыт — не заблокирован намеренно, а просто открыт:
#: вторая машина читает тот же `hidden_accounts.json`, антивирус смотрит
#: свежесозданный файл, дешборд перечитывает настройки. Окно — миллисекунды,
#: но пишем мы в эти файлы из нескольких процессов, и промах означает
#: потерянную правку оператора.
#:
#: POSIX такого не знает: там `rename` поверх открытого файла разрешён. Отсюда
#: и форма починки — не «сделать запись атомарной» (она атомарна), а
#: переждать. Полсекунды с запасом покрывают наблюдаемое окно; дольше ждать
#: незачем — если цель держат всерьёз, лучше честно упасть, чем зависнуть.
_REPLACE_ATTEMPTS = 10
_REPLACE_PAUSE = 0.05


def _replace_when_free(temp: Path, target: Path) -> None:
    """`os.replace` с ожиданием: последняя попытка бросает как обычно."""
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(temp, target)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_PAUSE)


#: ACL-3749: то же со стороны читателя: пока другой поток делает `os.replace`, открыть
#: файл нельзя (PermissionError). Это «занят», а не «испорчен» и не «пуст».
_READ_ATTEMPTS = 20


class BusyFileError(PermissionError):
    """ACL-3752: файл остался занят и после повторов. Дешборд отвечает на это одним сообщением."""


def _read_bytes_when_free(path: Path) -> bytes:
    """`read_bytes` с ожиданием. FileNotFoundError сразу; прочий OSError после всех попыток."""
    for attempt in range(_READ_ATTEMPTS):
        try:
            return path.read_bytes()
        except FileNotFoundError:
            raise
        except OSError as exc:
            if attempt == _READ_ATTEMPTS - 1:
                if isinstance(exc, PermissionError):
                    raise BusyFileError(exc.errno, "the file is busy") from exc     # без пути: текст видит человек
                raise
            time.sleep(_REPLACE_PAUSE)


#: ACL-1495: межпроцессный замок для машинных файлов (спрятанные аккаунты,
#: реестр таргетов).
#:
#: Прежний шаблон падал под нагрузкой двумя способами:
#:
#: * `msvcrt.locking(LK_LOCK)` — это не «ждать сколько нужно», а десять
#:   попыток раз в секунду, после чего EDEADLK («Resource deadlock
#:   avoided»). Взаимной блокировки нет — просто очередь длиннее десяти
#:   секунд. Здесь ждём сами: неблокирующая попытка в цикле, EDEADLK/EACCES
#:   — повод попробовать снова, предел — `_LOCK_TIMEOUT`.
#: * Первое использование: файл открывали в `a+b` и, увидев пустой, писали
#:   туда `b"0"`. Если байт 0 уже держит соседний процесс, запись в
#:   заблокированную область падает PermissionError на flush. Содержимое
#:   замку не нужно: Windows разрешает блокировать байт за концом файла,
#:   `flock` байтов не знает вовсе. Поэтому файл создаётся одним атомарным
#:   `os.open(O_CREAT)` и не пишется никогда.
_LOCK_TIMEOUT = 120.0
_LOCK_PAUSE_MIN = 0.005
_LOCK_PAUSE_MAX = 0.1
_LOCK_RETRY_ERRNOS = frozenset(
    e for e in (errno.EACCES, errno.EAGAIN, errno.EDEADLK, getattr(errno, "EWOULDBLOCK", None),
                errno.EINTR)
    if e is not None
)


def _try_lock(fd: int) -> bool:
    """Одна неблокирующая попытка. False — замок занят, пробовать ещё."""
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno in _LOCK_RETRY_ERRNOS:
            return False
        raise


def _unlock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def machine_file_lock(lock_path: str | Path, timeout: float | None = None):
    """Эксклюзивный замок между процессами этой машины на время блока.

    Ждёт с растущей паузой (5 мс → 100 мс, с разбросом, чтобы очередь не
    шагала в ногу) не дольше `timeout` (по умолчанию `_LOCK_TIMEOUT`), затем
    бросает TimeoutError. Внутрипроцессную очередь потоков вызывающий держит
    сам (RLock модуля) — этот замок про соседние процессы.
    """
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Создать-или-открыть — одна атомарная операция ОС; в файл не пишем.
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o666)
    try:
        limit = _LOCK_TIMEOUT if timeout is None else timeout
        deadline = time.monotonic() + limit
        pause = _LOCK_PAUSE_MIN
        while not _try_lock(fd):
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(
                    f"Another ACL process kept {path.name} busy for {limit:g} s; try again."
                )
            time.sleep(min(left, pause * random.uniform(0.5, 1.5)))
            pause = min(pause * 2, _LOCK_PAUSE_MAX)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def _atomic_write(path: str | Path, data: bytes) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_when_free(temp, target)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except Exception:
            pass


def _atomic_copy(source: str | Path, destination: str | Path) -> None:
    _atomic_write(destination, Path(source).read_bytes())


def write_csv_atomic(
    path: str | Path,
    fieldnames: list[str],
    rows: list[dict[str, object]],
) -> None:
    """Replace a machine CSV without leaving a partial file after a crash."""
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    _atomic_write(path, stream.getvalue().encode("utf-8"))


def inspect_account_map(path: str | Path) -> dict[str, object]:
    """Validate schema and placeholders without exposing any secret values."""
    result: dict[str, object] = {
        "valid": False,
        "rows": 0,
        "placeholder_rows": 0,
        "only_placeholders": False,
        "missing_profile_rows": 0,
        "invalid_ad_account_rows": 0,
        "errors": [],
    }
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            headers = set(reader.fieldnames or [])
            missing_headers = sorted({"account_name", "ad_account_id"} - headers)
            if missing_headers:
                result["errors"] = ["missing columns: " + ", ".join(missing_headers)]
                return result
            rows = [row for row in reader if (row.get("account_name") or "").strip()]
    except Exception as exc:
        result["errors"] = [f"unreadable CSV: {type(exc).__name__}: {exc}"]
        return result

    placeholders = 0
    missing_profiles = 0
    invalid_ad_accounts = 0
    for row in rows:
        joined = " ".join(str(value or "").strip().lower() for value in row.values())
        if any(
            marker in joined
            for marker in (
                "act_1234567890",
                "your-profile-uuid",
                "your-folder-uuid",
                "proxy.example.com",
            )
        ):
            placeholders += 1
        if not (row.get("profile_id") or "").strip():
            missing_profiles += 1
        ad_account_id = (row.get("ad_account_id") or "").strip()
        if not re.fullmatch(r"act_\d+", ad_account_id):
            invalid_ad_accounts += 1

    errors: list[str] = []
    if not rows:
        errors.append("no account rows")
    if placeholders:
        errors.append(f"{placeholders} placeholder row(s)")
    if invalid_ad_accounts:
        errors.append(f"{invalid_ad_accounts} invalid ad_account_id row(s)")
    result.update(
        {
            "valid": bool(rows) and placeholders == 0 and invalid_ad_accounts == 0,
            "rows": len(rows),
            "placeholder_rows": placeholders,
            "only_placeholders": bool(rows) and placeholders == len(rows),
            "missing_profile_rows": missing_profiles,
            "invalid_ad_account_rows": invalid_ad_accounts,
            "errors": errors,
        }
    )
    return result


def get_ad_account_map_path() -> str:
    """CSV mapping Excel sheet name (account) -> act_* ad account id.

    Resolution order, first hit wins:
      1. META_AD_ACCOUNT_MAP_PATH — explicit override, unchanged behaviour.
      2. <local config dir>/ad_account_map.csv — where a buyer's own map lives.
      3. config/ad_account_map.csv in the checkout — how it has always worked;
         kept so existing installs keep running untouched after this change.

    When none exists, returns the local-config path rather than the repo one:
    the file is meant to be created there, so callers' "not found" errors point
    a new install at the right place instead of back into git.
    """
    local = os.path.join(get_local_config_dir(), "ad_account_map.csv")
    if is_web_child():
        # ACL-3098: карта сотрудника — только в его папке; ни общий путь из .env, ни карта checkout.
        return local
    mine = person_dir()
    if os.path.normcase(mine) != os.path.normcase(str(get_local_config_dir())):
        # ACL-3603: another person than the one whose list the settings folder holds.
        return os.path.join(mine, "ad_account_map.csv")
    explicit = os.environ.get("META_AD_ACCOUNT_MAP_PATH", "").strip()
    if explicit:
        return explicit
    if os.path.exists(local):
        return local
    if os.path.exists(AD_ACCOUNT_MAP_DEFAULT):
        return AD_ACCOUNT_MAP_DEFAULT
    return local


def get_account_collapse_journal_path() -> str:
    """ACL-3062: journal of map rows joined under an explicit name rule (resumable after a crash)."""
    return os.path.join(person_dir(), "account_collapse.json")


def get_account_map_backup_path() -> str:
    """ACL-3062: copy of the account map taken once, before the first join of rule-equal rows."""
    return os.path.join(os.path.dirname(get_ad_account_map_path()) or get_local_config_dir(),
                        "ad_account_map.before-acl3062.csv")


def migrate_legacy_account_map() -> str:
    """Move an older install's account map out of the checkout, once.

    Machines that ran ACL before 2026-08-25 keep their map inside the checkout.
    They still work — the resolver falls back to it — but the file is one
    `git clean` or re-clone away from being lost, and it is the last thing
    holding a buyer's account ids inside a repository outside developers read.

    Deliberately copies ONLY when the machine-local file is absent, and never
    merges the two. The dashboard lets a buyer remove an account; merging would
    resurrect exactly the rows someone chose to delete, on every start, with no
    way to make the deletion stick.

    The checkout copy is left in place rather than deleted: it costs nothing,
    and an automatic delete of the only file holding real ad account ids is not
    something a start-up path should do behind a person's back. Returns a
    human-readable note, or "" when there was nothing to do.
    """
    local = os.path.join(get_local_config_dir(), "ad_account_map.csv")
    legacy = AD_ACCOUNT_MAP_DEFAULT
    local_info = inspect_account_map(local) if os.path.exists(local) else None
    legacy_info = inspect_account_map(legacy) if os.path.exists(legacy) else None

    if local_info and local_info.get("valid"):
        return ""
    if not legacy_info or not legacy_info.get("valid"):
        if local_info and not local_info.get("valid"):
            return "machine account map needs attention; no valid legacy map was copied"
        return ""

    # A fresh installer used to create the placeholder destination before this
    # migration ran.  That exact state must not mask a real legacy map.
    if local_info and not local_info.get("only_placeholders"):
        return "machine account map is invalid; left untouched for manual recovery"
    try:
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        if os.path.exists(local):
            backup = f"{local}.pre-migration.bak"
            if not os.path.exists(backup):
                shutil.copy2(local, backup)
        _atomic_copy(legacy, local)
    except Exception as exc:  # never block start-up over a convenience move
        return f"could not copy the account map to {local}: {exc}"
    return f"validated account map copied out of the checkout to {local}"


BI_CM_MAP_NAME = "bi_cm_map.json"
#: ACL-3162: where the map lived before; read only as a one-time migration source.
BI_CM_MAP_LEGACY = str(PROJECT_ROOT / "config" / BI_CM_MAP_NAME)
_BI_CM_MAP_GIT_PATH = "config/" + BI_CM_MAP_NAME
_BI_CM_MAP_GIT_TIMEOUT = 10


def get_bi_cm_map_path() -> str:
    """ACL-3162: BI manager map (CM_ID -> name), machine-local only.

    Employee names are not shipped in the repo or the installer. The file is
    written by the one-time migration (``migrate_legacy_bi_cm_map``) and by the
    team connection sheet refresh; the repo's ``bi_cm_map.example.json`` is never
    read as data.
    """
    return os.path.join(get_local_config_dir(), BI_CM_MAP_NAME)


def parse_bi_cm_map(data: bytes | str) -> dict[str, str] | None:
    """Codes -> names of a map file, or None when it is not a usable real map.

    None for bad JSON, a non-object, an example-marked file (``"_example": true``)
    or a map with no non-empty name.
    """
    try:
        if isinstance(data, bytes):
            data = data.decode("utf-8-sig")
        parsed = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(parsed, dict) or parsed.get("_example"):
        return None
    codes = parsed.get("codes", parsed)
    if not isinstance(codes, dict):
        return None
    out = {
        str(k).strip(): v.strip()
        for k, v in codes.items()
        if not str(k).startswith("_") and str(k).strip() and isinstance(v, str) and v.strip()
    }
    return out or None


def _bi_cm_map_git_source(repo: str | Path, *, run=None) -> bytes | None:
    """The map as it was before git deleted it (source installs only), or None.

    A source install's update merges the deletion of the tracked file before the
    new code's migration runs, so the checkout file is gone by then. History is
    read with ``git show <deleting commit>^:config/bi_cm_map.json``; the bytes go
    straight into the migration (no temp file). Any failure means "no source".
    """
    repo = Path(repo)
    if not (repo / ".git").exists():
        return None
    run = run or subprocess.run
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        found = run(["git", "-C", str(repo), "log", "-1", "--diff-filter=D", "--format=%H", "--", _BI_CM_MAP_GIT_PATH],
                    capture_output=True, timeout=_BI_CM_MAP_GIT_TIMEOUT, creationflags=flags)
        commit = (found.stdout or b"").decode("ascii", "replace").strip() if found.returncode == 0 else ""
        if not re.fullmatch(r"[0-9a-fA-F]{4,64}", commit):
            return None
        shown = run(["git", "-C", str(repo), "show", f"{commit}^:{_BI_CM_MAP_GIT_PATH}"],
                    capture_output=True, timeout=_BI_CM_MAP_GIT_TIMEOUT, creationflags=flags)
        return shown.stdout if shown.returncode == 0 and shown.stdout else None
    except Exception:
        return None


def _version_sort_key(folder: Path) -> tuple:
    parts = re.findall(r"\d+", folder.name)
    if parts:
        return (1, tuple(int(p) for p in parts), 0.0, folder.name)
    try:
        mtime = folder.stat().st_mtime
    except OSError:
        mtime = 0.0
    return (0, (), mtime, folder.name)


def _bi_cm_map_version_sources(executable: str, frozen: bool) -> list[Path]:
    """Packaged builds: the map of older version folders, newest first, running one excluded.

    Layout ``.../Programs/ACL/versions/<v>/ACL.exe``; old folders stay after an
    update and still hold the map the older builds shipped.
    """
    if not frozen:
        return []
    try:
        running = Path(executable).resolve().parent
        versions = running.parent
        if versions.name.lower() != "versions":
            return []
        folders = [f for f in versions.iterdir() if f.is_dir() and f.resolve() != running]
    except OSError:
        return []
    folders.sort(key=_version_sort_key, reverse=True)
    return [f / "_internal" / "config" / BI_CM_MAP_NAME for f in folders]


def _bi_cm_map_sources_default() -> list:
    frozen = bool(getattr(sys, "frozen", False))
    sources: list = [Path(BI_CM_MAP_LEGACY)]
    if frozen:
        sources += _bi_cm_map_version_sources(sys.executable, True)
    else:
        # Lazy: git runs only when the checkout file is not a valid source.
        sources.append(lambda: _bi_cm_map_git_source(PROJECT_ROOT))
    return sources


def _bi_cm_map_sources() -> list:
    """Migration sources in order (Path, bytes, or a callable returning bytes/None). Tests replace this with ``[]``."""
    return _bi_cm_map_sources_default()


def migrate_legacy_bi_cm_map(sources: list | None = None) -> str:
    """ACL-3162: copy the BI manager map into the machine folder, once.

    Shaped like ``migrate_legacy_account_map``: nothing happens when the machine
    file exists (valid or not); it is never overwritten or merged. The first
    valid source wins (an example-marked or broken one is skipped); the source
    is left in place. Never raises: start-up must not depend on it. Returns a
    note without any names, or "" when there was nothing to do.
    """
    try:
        local = Path(get_bi_cm_map_path())
        if local.exists():
            try:
                valid = parse_bi_cm_map(local.read_bytes()) is not None
            except OSError:
                valid = False
            return "" if valid else "machine BI manager map (bi_cm_map.json) needs attention; left untouched"
        for source in (_bi_cm_map_sources() if sources is None else sources):
            if callable(source):
                source = source()
                if not source:
                    continue
            if isinstance(source, (bytes, bytearray)):
                data, origin = bytes(source), "git history"
            else:
                try:
                    data, origin = Path(source).read_bytes(), "an older install"
                except OSError:
                    continue
            if parse_bi_cm_map(data) is None:
                continue
            _atomic_write(local, data)
            return f"BI manager map (bi_cm_map.json) copied to the machine folder from {origin}"
        return ""
    except Exception as exc:  # never block start-up over a convenience copy
        return f"could not copy the BI manager map (bi_cm_map.json): {type(exc).__name__}"


_ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _dotenv_line(key: str, value: str) -> str:
    # JSON double-quoted strings are accepted by python-dotenv and keep tokens
    # containing spaces, #, quotes or backslashes unambiguous.
    import json

    # Readers use str.splitlines(), which also splits on U+2028/U+2029/U+0085 and the
    # C0 separators: such a value would start a new .env line on the next rewrite
    # (ACL-2306 review B1). ensure_ascii=True would not help: python-dotenv does not
    # decode \uXXXX, so every Cyrillic name or path would be corrupted. Refuse instead.
    if len(f"x{value}x".splitlines()) > 1:
        raise ValueError(f"the value of {key} contains a line separator")
    return f"{key}={json.dumps(value, ensure_ascii=False)}"


class SharedEnvRefused(Exception):
    """ACL-3600: the `only_if` check of a shared write refused it; nothing was written."""


def update_machine_env(values: dict[str, str], *, only_if=None) -> str:
    """Atomically update machine-local `.env`; never write secrets to checkout.

    ACL-3591: on the Web the Multilogin connection keys go to the shared settings file instead.
    Raises when it cannot be written; nothing changes then.

    ACL-3600: `only_if(current) -> reason` sees the shared connection under the same file lock as
    the write; a non-empty reason raises `SharedEnvRefused` and nothing changes.
    """
    for key in values:
        if not _ENV_KEY.fullmatch(key):
            raise ValueError(f"invalid environment key: {key!r}")

    if is_web_child():
        common = {k: v for k, v in values.items() if k in SHARED_MLX_KEYS}
        if common:
            shared = _web_shared_env_path()
            if not shared:
                raise OSError("the shared settings file is not configured")
            # Held over write and environment update, so a refresh cannot put older values back.
            with _shared_mlx_lock:
                _write_env_values(Path(shared), common, encoding="utf-8-sig", only_if=only_if)
            values = {k: v for k, v in values.items() if k not in common}
            if not values:
                return shared

    target = Path(get_machine_env_path())
    if not target.exists():
        migrate_legacy_env(create_from_example=True)
    _write_env_values(target, values)
    return str(target)


def _shared_mlx_values(text: str) -> dict[str, str]:
    """ACL-3600: the shared connection keys as written in `text`, readable form."""
    from dotenv import dotenv_values

    from config import token_vault

    raw = dotenv_values(stream=io.StringIO(text), interpolate=False)
    out = {}
    for key in SHARED_MLX_KEYS:
        try:
            out[key] = token_vault.decode_env_value(raw.get(key) or "")
        except token_vault.VaultError:
            out[key] = ""
    return out


def _write_env_values(target: Path, values: dict[str, str], *, encoding: str = "utf-8",
                      only_if=None) -> None:
    from config import token_vault

    def stored(key: str, value: str) -> str:
        # ACL-1358: automation tokens go to disk in Windows protected form; the
        # process environment below still gets the plain value.
        if token_vault.is_secret_env_key(key):
            return token_vault.encode_env_value(value)
        return value

    with machine_file_lock(target.with_name(".env.lock")):
        lines = target.read_text(encoding=encoding).splitlines() if target.exists() else []
        if only_if is not None:
            reason = only_if(_shared_mlx_values("\n".join(lines)))
            if reason:
                raise SharedEnvRefused(reason)
        pending = dict(values)
        out: list[str] = []
        for line in lines:
            match = re.match(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=", line)
            key = match.group(1) if match else None
            if key in values:
                if key in pending:
                    out.append(_dotenv_line(key, stored(key, pending.pop(key))))
                # Remove obsolete duplicate assignments for this updated key: dotenv
                # uses the last value, so a later old token would survive Disconnect.
            else:
                out.append(line)
        if pending and out and out[-1].strip():
            out.append("")
        out.extend(_dotenv_line(key, stored(key, value)) for key, value in pending.items())
        _atomic_write(target, ("\n".join(out).rstrip() + "\n").encode("utf-8"))
    for key, value in values.items():
        os.environ[key] = value
    try:
        token_vault.reset_secret_cache()  # a new token must be hidden by value at once
    except Exception:
        pass


def _read_env_value(path: str | Path, key: str) -> str | None:
    try:
        from dotenv import dotenv_values

        value = dotenv_values(path).get(key)
        return None if value is None else str(value)
    except Exception:
        return None


_STALE_GRAPH_PIN = re.compile(
    rb"^(?P<head>[ \t]*(?:export[ \t]+)?META_GRAPH_API_VERSION[ \t]*=[ \t]*)"
    rb"(?P<q>[\"']?)v22\.0(?P=q)(?P<tail>[ \t]*(?:#[^\r\n]*)?)(?P<eol>\r\n|\n|\r|)$",
    re.I,
)


def _clear_stale_graph_pin(path: Path) -> str:
    """Blank a `META_GRAPH_API_VERSION=v22.0` line in place, byte for byte (ACL-2123).

    Only that one line changes: BOM, encoding, line endings, other lines and an
    inline comment survive. An unreadable file is left alone (never raises);
    returns a log note or "".
    """
    try:
        lines = Path(path).read_bytes().splitlines(keepends=True)
        hit = False
        for n, line in enumerate(lines):
            m = _STALE_GRAPH_PIN.match(line)
            if m:
                lines[n] = m.group("head") + m.group("tail") + m.group("eol")
                hit = True
        if not hit:
            return ""
        _atomic_write(path, b"".join(lines))
    except Exception as exc:
        return f"META_GRAPH_API_VERSION pin check skipped ({type(exc).__name__}); .env left untouched"
    if os.environ.get("META_GRAPH_API_VERSION", "").strip().lower() == "v22.0":
        os.environ.pop("META_GRAPH_API_VERSION", None)
    return "unsupported META_GRAPH_API_VERSION=v22.0 pin cleared; version now comes from meta.json"


def migrate_legacy_env(*, create_from_example: bool = False) -> str:
    """Copy checkout `.env` to the machine once, then normalize old defaults."""
    local = Path(get_machine_env_path())
    source: Path | None = None
    note = ""
    if not local.exists():
        repo = Path(get_repo_env_path())
        example = Path(ENV_EXAMPLE)
        if repo.is_file():
            source = repo
            note = f"settings copied out of the checkout to {local}"
        elif create_from_example and example.is_file():
            source = example
            note = f"machine settings created from the safe example at {local}"
        if source is not None:
            _atomic_copy(source, local)

    if local.exists():
        engine = (_read_env_value(local, "FB_RPA_ENGINE") or "").strip().lower()
        if not engine:
            try:
                update_machine_env({"FB_RPA_ENGINE": "recorded_flow"})
                suffix = "legacy blank RPA engine normalized to recorded_flow"
            except (OSError, UnicodeError) as exc:  # e.g. a cp1251 .env: leave it as is
                suffix = f"RPA engine normalization skipped ({type(exc).__name__}); .env left untouched"
            note = f"{note}; {suffix}" if note else suffix
        # ACL-2123: v22.0 pinned from the old .env.example; the Graph API version
        # now comes from config/meta_rules/meta.json, so the stale pin is cleared.
        cleared = _clear_stale_graph_pin(local)
        if cleared:
            note = f"{note}; {cleared}" if note else cleared
    return note


def migrate_legacy_draft_status() -> str:
    """Copy the last dashboard verdict out of the checkout, once.

    The file contains no credentials, but it is operator state: an update or
    re-clone must not silently erase a blocked verdict and make yesterday's
    campaign look unreviewed.  Invalid JSON is deliberately ignored rather
    than copied into the machine configuration.
    """
    local = Path(get_draft_status_path())
    legacy = PROJECT_ROOT / "output" / "draft_status.json"
    if local.exists() or not legacy.is_file():
        return ""
    try:
        payload = json.loads(legacy.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return "legacy draft status is invalid; left in the checkout"
        _atomic_copy(legacy, local)
    except Exception as exc:
        return f"could not copy draft status to {local}: {exc}"
    return f"draft status copied out of the checkout to {local}"


def migrate_legacy_google_oauth() -> list[str]:
    """Copy ignored OAuth files out of the checkout without deleting sources."""
    notes: list[str] = []
    pairs = (
        (
            PROJECT_ROOT / "config" / "oauth_client.json",
            Path(get_local_config_dir()) / "oauth_client.json",
            "OAuth client",
        ),
        (
            PROJECT_ROOT / "config" / "token_accounts.json",
            Path(get_google_oauth_token_path()),
            "Google read token",
        ),
    )
    for source, destination, label in pairs:
        if not source.is_file() or source.resolve() == destination.resolve():
            continue
        if label == "OAuth client":
            # ACL-2319: copy only a valid client; a valid one replaces an invalid local copy,
            # a valid local copy is never overwritten.
            if not is_valid_google_oauth_client(source) or (
                destination.exists() and is_valid_google_oauth_client(destination)
            ):
                continue
        elif destination.exists():
            continue
        try:
            _atomic_copy(source, destination)
            notes.append(f"{label} copied out of the checkout to {destination}")
        except Exception as exc:
            notes.append(f"could not migrate {label} to {destination}: {exc}")
    return notes


def protect_machine_secrets() -> list[str]:
    """ACL-1358: move plain tokens into Windows protected storage, once.

    Covers the Multilogin automation tokens, ACL_LIBRARY_TOKEN and BI_MYSQL_PASSWORD (ACL-2318) in the machine ``.env`` and the
    Google token files. Each file is backed up (encrypted) and verified before
    the plain text is replaced; a failure leaves the file as it was. Does
    nothing where DPAPI is unavailable (non-Windows).
    """
    from config import token_vault

    if not token_vault.available():
        return []
    config_dir = Path(get_local_config_dir())
    notes: list[str] = []
    env_path = Path(get_machine_env_path())
    if env_path.is_file():
        try:
            with machine_file_lock(env_path.with_name(".env.lock")):
                note = token_vault.migrate_env_file(env_path, config_dir)
        except Exception as exc:
            note = f".env: could not move tokens to protected storage ({type(exc).__name__})"
        if note:
            notes.append(note)
    token_files = {Path(get_google_oauth_token_path())}
    token_files.update(config_dir / name for name in token_vault.TOKEN_FILES)
    for path in sorted(token_files):
        try:
            with machine_file_lock(config_dir / token_vault.TOKEN_LOCK_NAME):
                note = token_vault.migrate_file(path, config_dir)
        except Exception as exc:
            note = f"{path.name}: could not move to protected storage ({type(exc).__name__}); left as it was"
        if note:
            notes.append(note)
    token_vault.reset_secret_cache()
    return notes


def unprotect_machine_secrets(*, from_backup: bool = False) -> list[str]:
    """ACL-1358 rollback: write the protected tokens back as plain text.

    For the same Windows user only (DPAPI). Meant to run before going back to
    a version older than ACL-1358, which cannot read ``dpapi:v1:`` values or
    ``ACLDPAPI1`` files. A live file that cannot be opened is restored from the
    newest encrypted backup in ``protected-backup/``; ``from_backup`` forces
    that for every file. The next start of a current version protects the
    tokens again.
    """
    from config import token_vault

    if not token_vault.available():
        return []
    config_dir = Path(get_local_config_dir())
    notes: list[str] = []
    env_path = Path(get_machine_env_path())
    if env_path.is_file() or from_backup:
        try:
            with machine_file_lock(env_path.with_name(".env.lock")):
                note = token_vault.unprotect_env_file(env_path, config_dir, from_backup=from_backup)
        except Exception as exc:
            note = f".env: could not restore tokens ({type(exc).__name__})"
        if note:
            notes.append(note)
    token_files = {Path(get_google_oauth_token_path())}
    token_files.update(config_dir / name for name in token_vault.TOKEN_FILES)
    for path in sorted(token_files):
        try:
            with machine_file_lock(config_dir / token_vault.TOKEN_LOCK_NAME):
                note = token_vault.unprotect_file(path, config_dir, from_backup=from_backup)
        except Exception as exc:
            note = f"{path.name}: could not restore ({type(exc).__name__}); left as it was"
        if note:
            notes.append(note)
    token_vault.reset_secret_cache()
    return notes


DEFER_PROTECTION_ENV = "ACL_DEFER_TOKEN_PROTECTION"


def protection_deferred() -> bool:
    return (os.environ.get(DEFER_PROTECTION_ENV) or "").strip() == "1"


def health_url_for(host: str, port: int) -> str:
    """Loopback URL of the dashboard's /health; a wildcard bind host is not connectable."""
    host = (host or "").strip()
    if host in ("", "0.0.0.0"):
        host = "127.0.0.1"
    elif host in ("::", "[::]"):
        host = "[::1]"
    elif ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}/health"


def protect_secrets_when_healthy(
    health_url: str,
    *,
    expected_version=lambda: "",
    settle_s: float = 15.0,
    timeout_s: float = 900.0,
    poll_s: float = 2.0,
    fetch=None,
    sleep=time.sleep,
    clock=time.monotonic,
) -> list[str] | None:
    """ACL-1358: protect the tokens only after this version has proven healthy.

    "Healthy" is the updater's own acceptance (packaging/windows/updater.py
    ``_is_acl``): ``/health`` says ``app == "ACL"``, ``ok is True`` and the
    version of this very process, non-empty. A bare 200 is not enough: a build
    that answers without (or with another) version is rolled back by the
    updater after its start timeout, and the old version cannot read protected
    tokens. After that, ``settle_s`` passes, then the tokens are protected and
    the deferral is lifted. Returns the notes, or None if it never became
    healthy. Never raises.
    """
    def default_fetch(url: str):
        import urllib.request

        with urllib.request.urlopen(url, timeout=3) as response:  # noqa: S310 - loopback health URL
            return json.loads(response.read().decode("utf-8"))

    probe = fetch or default_fetch

    def accepted() -> bool:
        answer = probe(health_url)
        if not isinstance(answer, dict):
            return False
        version = answer.get("version")
        return (answer.get("app") == "ACL" and answer.get("ok") is True
                and isinstance(version, str) and bool(version) and version == expected_version())

    deadline = clock() + timeout_s
    while clock() < deadline:
        try:
            if accepted():
                break
        except Exception:
            pass
        sleep(poll_s)
    else:
        return None
    sleep(settle_s)
    os.environ.pop(DEFER_PROTECTION_ENV, None)
    try:
        return protect_machine_secrets()
    except Exception:
        return []


def ensure_machine_config() -> list[str]:
    """Idempotent install/upgrade provisioning, migration before examples."""
    Path(get_local_config_dir()).mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    env_note = migrate_legacy_env(create_from_example=True)
    if env_note:
        notes.append(env_note)
    map_note = migrate_legacy_account_map()
    if map_note:
        notes.append(map_note)
    status_note = migrate_legacy_draft_status()
    if status_note:
        notes.append(status_note)
    notes.extend(migrate_legacy_google_oauth())
    notes.extend(protect_machine_secrets())
    local_map = Path(get_local_config_dir()) / "ad_account_map.csv"
    if not local_map.exists() and Path(AD_ACCOUNT_MAP_EXAMPLE).is_file():
        _atomic_copy(AD_ACCOUNT_MAP_EXAMPLE, local_map)
        notes.append(f"account map example created at {local_map}; replace placeholders")
    return notes


def get_env_files() -> list[str]:
    """`.env` files to load, in the order they should be applied.

    Once the machine-local file exists it is the only file loaded. Checkout
    `.env` is a legacy fallback only until migration; layering both lets a stale
    checkout silently fill keys that an operator deliberately removed locally.
    """
    local = get_machine_env_path()
    if is_web_child():
        # ACL-3098 B3: свой `.env` сотрудника, затем общий файл команды (ACL_SHARED_ENV). `.env`
        # checkout в веб-режиме не читается никогда. load_dotenv не перезаписывает — первый выигрывает.
        shared = (os.environ.get(SHARED_ENV_ENV) or "").strip()
        # ACL-3591: Multilogin connection keys are the exception, see `load_env`.
        return [f for f in (local, shared) if f and os.path.isfile(f)]
    if os.path.exists(local):
        return [local]
    files = []
    repo = get_repo_env_path()
    if os.path.exists(repo):
        files.append(repo)
    return files


# The telemetry spreadsheet is the same one for every campaign manager, exactly
# like the accounts sheet. Leaving it as a setting meant every fresh install
# arrived with telemetry off and nobody knowing it existed: on 2026-09-04 the
# fleet was two machines and one of them had never sent a row, so a stalled run
# on the other could only be investigated through screenshots.
#
# A spreadsheet id is not a secret — access is controlled by who the sheet is
# shared with — and DEFAULT_ACCOUNTS_SHEET_ID already sets this precedent.
DEFAULT_TELEMETRY_SHEET_ID = "1M0FYL0EnxWFtTsCmKvFwJwuV0l2jWyvHmxfQdwcH6bs"


def load_env() -> list[str]:
    """Load the machine's settings. Returns the files actually loaded."""
    # ACL-1358: the packaged app (ACL.exe -> launcher -> serve.py) never runs
    # ensure_machine_config, so plain tokens would stay plain on installer
    # based machines. Every start comes through here: protect them first.
    # Idempotent and cheap once done; a failure leaves the files as they were.
    # serve.py defers it (ACL_DEFER_TOKEN_PROTECTION) until this version has
    # answered /health: an update that fails before that point is rolled back by
    # the updater to the previous version, which cannot read protected tokens.
    if not protection_deferred():
        try:
            for note in protect_machine_secrets():
                print(f"[config] {note}", file=sys.stderr)
        except Exception:
            pass
    try:
        from dotenv import load_dotenv
    except Exception:
        return []
    loaded = []
    with _shared_mlx_lock:
        # ACL-3591: on the Web the Multilogin connection comes from the shared file only. An empty
        # placeholder stops load_dotenv from bringing a personal copy in, even for a moment.
        held = [k for k in SHARED_MLX_KEYS if k not in os.environ] if _web_shared_env_path() else []
        for key in held:
            os.environ[key] = ""
        for f in get_env_files():
            try:
                load_dotenv(f)
                loaded.append(f)
            except Exception:
                continue
        refresh_shared_multilogin(force=True)
        for key in held:
            if os.environ.get(key) == "":
                os.environ.pop(key, None)
    # Fill in what every machine shares, after the machine's own files so a
    # deliberate local value always wins. Set on the environment rather than
    # read at each call site: telemetry belongs to the RPA track, and this way
    # it needs no change there to start reporting.
    if not (os.environ.get("GSHEET_TELEMETRY_ID") or "").strip():
        os.environ["GSHEET_TELEMETRY_ID"] = DEFAULT_TELEMETRY_SHEET_ID
    # ACL-1358: tokens stored in protected form become plain only in this
    # process's environment. One that cannot be opened (another Windows user,
    # damaged value) is dropped so the app asks to reconnect.
    try:
        from config import token_vault

        for key in token_vault.decrypt_environment():
            print(f"[config] {key} is stored for another Windows user or is damaged; "
                  "connect it again", file=sys.stderr)
    except Exception:
        pass
    return loaded


# ── Agent 10: Facebook Ads Manager publish (Playwright) ──────────────────────

FB_ADS_AUTH_STATE_DEFAULT = ".auth/fb_state.json"
FB_ADS_MANAGER_URL_DEFAULT = "https://adsmanager.facebook.com/adsmanager/manage/campaigns"
FB_PUBLISH_OUTPUT_DIR_DEFAULT = "output/fb_publish_runs"


def get_fb_ads_auth_state_path() -> str:
    """Путь к сохранённой сессии браузера (storage_state), созданной run_fb_login_session.py.
    Переменная FB_ADS_AUTH_STATE переопределяет путь. Файл в git не попадает (см. .gitignore)."""
    return os.environ.get("FB_ADS_AUTH_STATE", "").strip() or FB_ADS_AUTH_STATE_DEFAULT


def get_fb_ads_manager_url() -> str:
    """URL Ads Manager, с которого стартует флоу создания кампании."""
    return os.environ.get("FB_ADS_MANAGER_URL", "").strip() or FB_ADS_MANAGER_URL_DEFAULT


def get_fb_publish_output_dir() -> str:
    """Папка для скриншотов, trace-файлов и отчётов по прогонам агента 10."""
    return os.environ.get("FB_PUBLISH_OUTPUT_DIR", "").strip() or FB_PUBLISH_OUTPUT_DIR_DEFAULT


def get_hidden_accounts_path() -> str:
    """Аккаунты, убранные байером с глаз на ЭТОЙ машине.

    Список из общей таблицы одинаков у всех, а работает человек с двумя
    аккаунтами из двенадцати. Остальные он не может ни настроить, ни удалить:
    удалять нечего — записи на машине нет, а вычеркнуть строку из общей
    таблицы дешборд не вправе.

    Поэтому «спрятать» — настройка вида, и живёт она рядом с картой
    аккаунтов, в машинной папке: у десяти байеров десять разных наборов, и
    файл в гите означал бы, что вид одного человека становится видом всех.
    """
    return os.path.join(person_dir(), "hidden_accounts.json")


def get_limited_qa_prod_requesters_path() -> str:
    """ACL-3189: the PROD Campaign Manager list for LP duplication — only on THIS machine.

    Maps each CM name (as the stats show it) to the ``requester_id`` the PROD
    backend accepts. The owner installs it; it is never in git or the installer.
    """
    return os.path.join(get_local_config_dir(), "limited_qa_prod_requesters.json")


def get_limited_qa_dev_requesters_path() -> str:
    """ACL-3164: an optional DEV Campaign Manager list for LP duplication — only on THIS machine.

    Same schema as the PROD list. Without it the DEV list is derived from the BI manager map.
    """
    return os.path.join(get_local_config_dir(), "limited_qa_dev_requesters.json")


def get_builder_hidden_path() -> str:
    """ACL-3178: accounts a buyer removed from the Builder of one country on THIS machine.

    A view setting of the Builder only: the account map, the Accounts tab, the
    statistics workbook and Meta keep the account. Per machine, like the hidden
    accounts of the Accounts tab, because each buyer builds on their own set.
    """
    return os.path.join(person_dir(), "builder_hidden_accounts.json")


def get_account_notes_path() -> str:
    """Заметки менеджера к аккаунтам (ACL-1620) — только на ЭТОЙ машине.

    Текст пишет человек про свои аккаунты; в гит он попасть не должен,
    поэтому файл лежит в машинной папке, а не в репозитории.
    """
    return os.path.join(person_dir(), "account_notes.json")
