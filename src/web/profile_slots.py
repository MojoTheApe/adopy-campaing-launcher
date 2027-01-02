"""Сколько профилей Multilogin публикуют разом — по свободной памяти машины (ACL-1321).

«Publish all» отправляет все аккаунты сразу (acl-1210), и до ACL-1321 сервер
поднимал все профили параллельно. Замер 25–26.09 на ноутбуке владельца: три
профиля Mimic с Ads Manager — память занята на 85–89 %, шаги в 1,2–2,7 раза
медленнее, вкладки подвисают (ACL-1320). Каждый профиль берёт ~1–2 ГБ. Шесть
аккаунтов разом такой ноутбук не вытянет, а машина с 64 ГБ — вытянет.

Решение владельца (26.09): сколько профилей идёт разом, дешборд решает сам,
по свободной физической памяти; пол — один, потолок есть, и на машине его
можно переопределить настройкой.

Правило (`decide`), проверяется перед КАЖДЫМ стартом:

* ничего не идёт — старт всегда (пол: одна работа идёт при любой памяти);
* `ACL_MAX_PARALLEL_PROFILES=N` в машинном `.env` — ровно N разом, память
  не спрашивается (ручное переопределение);
* иначе потолок `ACL_MAX_PROFILES` (без него — по памяти машины, ACL-2668) и память: новый профиль
  стартует, если свободно не меньше «профиль + запас»
  (`ACL_PROFILE_MEMORY_GB` 1,5 + `ACL_MEMORY_RESERVE_GB` 1,5). Профиль,
  стартовавший меньше `ACL_PROFILE_WARMUP_S` (90 с) назад, свою память ещё
  не занял — её вычитаем из свободной сами, иначе шесть заданий,
  пришедших в одну секунду, увидели бы одну и ту же свободную память и
  стартовали бы все;
* память не прочиталась — не больше двух разом (`FALLBACK_LIMIT`).

Очередь (`ProfileSlots`) — в порядке отправки. Задание, чей профиль уже
занят другим заданием, ждёт своего профиля и не держит места: следующие за
ним аккаунты на других профилях идут вперёд, а оно остаётся первым в
очереди и стартует, как только профиль освободится. Ожидающие
перепроверяют решение по концу любого задания, по отмене и по таймеру
(`TICK_S`) — память освобождается и без конца заданий.

Настройки читаются из `os.environ` при каждом решении: машинный `.env`
загружает `config.paths.load_env` при старте дешборда, а
`update_machine_env` меняет окружение сразу, без перезапуска.

ACL-1424 (01.10): четыре профиля заняли 13,6 ГБ — по ≈3,4 ГБ, не 1,5. Решение
владельца: «начинать с 3,5 и подстраиваться под свободное место».

* Оценка на старте прогона — 3,5 ГБ на профиль (`ACL_PROFILE_MEMORY_GB`).
* Как только хоть один идущий профиль прогрелся (`ACL_PROFILE_WARMUP_S`),
  меряем память его дерева процессов Mimic (`measure_profiles`: корневой
  `chrome.exe` из папки Mimic с `--client-session-id=<id профиля>` и все
  его потомки; чужой Chrome не считается) и берём среднее по прогретым
  профилям вместо оценки — но не ниже пола `ACL_PROFILE_MEMORY_FLOOR_GB`
  (1,5): профиль, ещё не открывший кампании, весит мало и пустил бы лишних.
* Замер идёт в своём потоке (`ProfileUsage`), решение берёт последний
  готовый ответ и никогда его не ждёт; замер дольше `MEASURE_TIMEOUT_S`,
  сбой или профиль, которого не нашли, — снова оценка 3,5 ГБ.
* Свободную память читаем каждый раз заново: человек открыл тяжёлое —
  следующий профиль ждёт, закрыл — стартует. Потолок и пол — как были.

Ревью PR #425 (02.10), «никогда не перегружать»:

* Профиль на 90-й секунде ещё может не открыть список кампаний — замер мал,
  среднее падает к полу, а профиль потом дорастёт до ~3,4 ГБ. Поэтому у
  каждого идущего профиля храним пик замера (не опускается, пока задание
  идёт: закрывающийся профиль ACL-1444 среднее вниз не тянет), а профиль
  моложе `ACL_PROFILE_SETTLE_S` (300 с) считаем не легче оценки.
* Рост уже идущих профилей резервируем: к «профиль + запас» прибавляем
  `growth_mb` — сумму «сколько каждому замеренному профилю ещё до
  `profile_mb`», и свободной памяти должно хватить и на это.
* В решение (и в телеметрию) идут только числа МБ списком — без id профилей.
* Замер, зависший дольше `MEASURE_RESTART_FACTOR` × `MEASURE_TIMEOUT_S`,
  адаптацию больше не держит: запускаем новый.
"""
from __future__ import annotations

import logging
import math
import os
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, replace
from typing import Any, Callable

from src.fb_ads_rpa.mimic_process import is_mimic_executable, is_root_mimic_name

log = logging.getLogger(__name__)

#: Сколько секунд ожидающий спит между перепроверками, если его не будили.
TICK_S = 2.0

#: Сколько разом, когда память прочитать не удалось: осторожно, но не один.
FALLBACK_LIMIT = 2

#: ACL-1603: жёсткий потолок — не больше стольких профилей разом, что бы ни
#: показывала оценка памяти. Меняется на машине через `ACL_MAX_PROFILES`.
#: ACL-2668 (решение владельца 16.11): без настройки потолок зависит от памяти
#: машины (`ceiling_for_memory`); 2 — только когда память прочитать не удалось.
DEFAULT_CEILING = 2
#: ACL-2668: ступени «вся память машины → потолок». Границы с запасом: Windows
#: показывает меньше номинала (8 ГБ ≈ 7,8 ГБ, 16 ГБ ≈ 15,8 ГБ).
#: До 12 ГБ (машина 8 ГБ) → 2; до 24 ГБ (16 ГБ) → 4; до 48 ГБ (32 ГБ) → 5; больше → 6.
#: Сверху всё равно стоит порог занятой памяти 92 % (`DEFAULT_MAX_USED_PCT`).
RAM_CEILING_STEPS = ((12 * 1024, 2), (24 * 1024, 4), (48 * 1024, 5))
RAM_CEILING_TOP = 6
DEFAULT_PROFILE_MEMORY_GB = 3.5
#: ACL-1603: замер профиля не ниже 3,5 ГБ, запас под ОС и чужие программы — 3 ГБ.
DEFAULT_PROFILE_FLOOR_GB = 3.5
DEFAULT_RESERVE_GB = 3.0
#: ACL-2255: решение по ДОЛЕ занятой памяти, а не по «N ГБ на профиль»: новый профиль можно
#: (ACL-2400: порог 92 % — при обычной работе (Claude, браузер, 1-2 профиля) занято 86-89 %, и 75/85 % значило «никогда»)
#: стартовать, пока занято не больше стольких процентов всей памяти (`ACL_MEMORY_MAX_USED_PCT`).
DEFAULT_MAX_USED_PCT = 92.0
#: ...но на машине с малой памятью свободного остаётся не меньше этого (МБ).
MIN_FREE_MB = 1024
DEFAULT_WARMUP_S = 90.0
#: Моложе этого профиль считаем не легче оценки: кампании/редактор ещё впереди.
DEFAULT_SETTLE_S = 300.0

#: Замер памяти профилей: свежим ответ считается столько секунд, дальше —
#: перечитать; старше `MEASURE_MAX_AGE_S` — не верить и брать оценку.
MEASURE_TTL_S = 5.0
MEASURE_MAX_AGE_S = 30.0
#: ACL-1642: «профиль открыт?» — свежим ответ считается столько секунд; старше
#: `OPEN_MAX_AGE_S` — не верить (профиль считается закрытым, как до ACL-1642).
OPEN_TTL_S = 5.0
#: Ответ «открыт» снимает проверку памяти, поэтому верим ему только пока он
#: свеж (ревью #644, N2): закрытое руками окно не должно пускать профиль без памяти.
OPEN_MAX_AGE_S = OPEN_TTL_S
#: Проверка, не вернувшаяся за это время, считается зависшей: новую не ждём
#: бесконечно, а через `OPEN_RESTART_S` запускаем заново.
OPEN_RESTART_S = 20.0

#: Замер, не вернувшийся за это время, считается сбоем (решение — по оценке).
MEASURE_TIMEOUT_S = 5.0
#: Замер висит дольше стольких таймаутов — бросаем его и запускаем новый.
MEASURE_RESTART_FACTOR = 4.0

#: ACL-2113: окно, оставленное «для удобства» (чистая публикация), уступает место,
#: когда простаивает не меньше стольких секунд (`ACL_KEPT_IDLE_CLOSE_MIN`, минуты).
#: ACL-2668 (решение владельца 16.11): такое окно место не занимает и уступает сразу,
#: как только заданию не хватает памяти — без 10 минут простоя. Настройка машины
#: остаётся только аварийным возвратом ожидания.
DEFAULT_KEPT_IDLE_CLOSE_S = 0.0
#: Два вида оставленных окон. «review» (сверка не подтвердила запись, ручное
#: завершение, проблемы кабинета — ACL-2091) автоматически не закрывается никогда.
KEPT_REVIEW = "review"
KEPT_CONVENIENCE = "convenience"
#: ACL-2549 + ACL-2686: окно, оставленное на проблеме аккаунта (checkpoint, разлогин, блок 368).
#: Как «review», само не закрывается; но места не занимает и других не задерживает: проблема
#: одного аккаунта видна только на его строке, очередь остальных идёт.
KEPT_PROBLEM = "problem"
KEPT_KINDS = (KEPT_REVIEW, KEPT_CONVENIENCE, KEPT_PROBLEM)
#: Отказы, при которых простаивающее «удобное» окно можно закрыть ради нового.
#: ACL-2668: в потолке «удобные» окна не считаются — закрывать их стоит только ради памяти.
EVICT_REASONS = frozenset({"memory_low", "below_reserve"})
#: Пауза между двумя закрытиями ради одного ожидающего: память возвращается не мгновенно.
EVICT_GAP_S = 10.0
#: После неудачного закрытия то же окно не трогаем столько секунд.
EVICT_RETRY_S = 60.0


@dataclass(frozen=True)
class SlotSettings:
    """Настройки решения.

    `override` — число разом без вопроса к памяти; из окружения НЕ читается
    (ACL-1603: потолок и память действуют всегда), оставлено для тестов.
    """

    override: int | None = None
    ceiling: int = DEFAULT_CEILING
    profile_mb: int = int(DEFAULT_PROFILE_MEMORY_GB * 1024)
    profile_floor_mb: int = int(DEFAULT_PROFILE_FLOOR_GB * 1024)
    reserve_mb: int = int(DEFAULT_RESERVE_GB * 1024)
    max_used_pct: float = DEFAULT_MAX_USED_PCT
    warmup_s: float = DEFAULT_WARMUP_S
    settle_s: float = DEFAULT_SETTLE_S
    kept_idle_close_s: float = DEFAULT_KEPT_IDLE_CLOSE_S


@dataclass(frozen=True)
class MemoryReading:
    total_mb: int
    available_mb: int


def _env_number(env: dict[str, str] | Any, key: str, default: float, *, minimum: float) -> float:
    raw = str(env.get(key, "") or "").strip().replace(",", ".")
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        log.warning("%s=%r is not a number; using %s", key, raw, default)
        return default
    if value < minimum:
        log.warning("%s=%r is below %s; using %s", key, raw, minimum, default)
        return default
    return value


def ceiling_for_memory(total_mb: int | None) -> int:
    """ACL-2668: потолок по умолчанию для машины с такой памятью; None → `DEFAULT_CEILING`."""
    if not total_mb or total_mb <= 0:
        return DEFAULT_CEILING
    for below_mb, ceiling in RAM_CEILING_STEPS:
        if total_mb < below_mb:
            return ceiling
    return RAM_CEILING_TOP


_machine_total_mb_cache: int | None = None


def machine_total_mb() -> int | None:
    """Вся физическая память машины (МБ); читается один раз — она не меняется на ходу."""
    global _machine_total_mb_cache
    if _machine_total_mb_cache is None:
        memory = read_memory()
        if memory is not None and memory.total_mb > 0:
            _machine_total_mb_cache = int(memory.total_mb)
    return _machine_total_mb_cache


def default_ceiling() -> int:
    """ACL-2668: потолок этой машины, если байер не задал свой в Settings."""
    return ceiling_for_memory(machine_total_mb())


def load_settings(env: dict[str, str] | Any = None) -> SlotSettings:
    """Настройки из окружения (машинный `.env`). Мусор в значении — умолчание."""
    env = os.environ if env is None else env
    # ACL-1603: потолок — `ACL_MAX_PROFILES`. Прежние имена
    # `ACL_MAX_PARALLEL_PROFILES` / `ACL_MAX_PARALLEL_CEILING` читаются как
    # его запасные: ручное число больше не отменяет память и потолок.
    # ACL-2668: без числа в настройках — потолок по памяти машины.
    ceiling = default_ceiling()
    for key in ("ACL_MAX_PROFILES", "ACL_MAX_PARALLEL_PROFILES", "ACL_MAX_PARALLEL_CEILING"):
        raw = str(env.get(key, "") or "").strip().lower()
        if not raw or raw in ("auto", "0"):
            continue
        try:
            ceiling = max(1, int(float(raw.replace(",", "."))))
            break
        except ValueError:
            log.warning("%s=%r is not a whole number; trying the next setting", key, raw)
    return SlotSettings(
        ceiling=ceiling,
        profile_mb=int(_env_number(env, "ACL_PROFILE_MEMORY_GB", DEFAULT_PROFILE_MEMORY_GB, minimum=0.1) * 1024),
        profile_floor_mb=int(_env_number(env, "ACL_PROFILE_MEMORY_FLOOR_GB", DEFAULT_PROFILE_FLOOR_GB,
                                         minimum=0.1) * 1024),
        reserve_mb=int(_env_number(env, "ACL_MEMORY_RESERVE_GB", DEFAULT_RESERVE_GB, minimum=0) * 1024),
        max_used_pct=min(99.0, _env_number(env, "ACL_MEMORY_MAX_USED_PCT", DEFAULT_MAX_USED_PCT,
                                           minimum=0)),   # ACL-2668: Settings разрешает 0–95
        warmup_s=_env_number(env, "ACL_PROFILE_WARMUP_S", DEFAULT_WARMUP_S, minimum=0),
        settle_s=_env_number(env, "ACL_PROFILE_SETTLE_S", DEFAULT_SETTLE_S, minimum=0),
        kept_idle_close_s=_env_number(env, "ACL_KEPT_IDLE_CLOSE_MIN",
                                      DEFAULT_KEPT_IDLE_CLOSE_S / 60.0, minimum=0) * 60.0,
    )


def keep_free_mb(total_mb: int, settings: SlotSettings) -> int:
    """ACL-2255: сколько памяти должно оставаться свободной при доле `max_used_pct` (не меньше `MIN_FREE_MB`)."""
    share = int(max(0, int(total_mb)) * (100.0 - settings.max_used_pct) / 100.0)
    return max(share, MIN_FREE_MB)


def free_more_mb(memory: MemoryReading, settings: SlotSettings, extra_mb: int = 0) -> int:
    """ACL-2369: сколько МБ надо освободить, чтобы прошёл тест памяти (0 — уже хватает)."""
    return max(0, keep_free_mb(memory.total_mb, settings) + int(extra_mb) - int(memory.available_mb))


def format_mb(mb: int) -> str:
    """ACL-2369: «6.6 GB» от 1024 МБ (вверх до 0.1 ГБ), ниже — целые МБ вверх до 50 («600 MB»); 0 — пусто."""
    mb = int(mb)
    if mb <= 0:
        return ""
    if mb >= 1024:
        return f"{math.ceil(mb / 1024 * 10 - 1e-9) / 10:.1f} GB"
    return f"{math.ceil(mb / 50) * 50} MB"


def used_pct(memory: MemoryReading) -> float:
    """Какая доля памяти занята сейчас, %."""
    if memory.total_mb <= 0:
        return 100.0
    return round(100.0 * (memory.total_mb - memory.available_mb) / memory.total_mb, 1)


def read_memory() -> MemoryReading | None:
    """Свободная физическая память машины; None, если прочитать нечем.

    psutil стоит в venv (requirements.txt); без него — GlobalMemoryStatusEx.
    """
    try:
        import psutil

        vm = psutil.virtual_memory()
        return MemoryReading(total_mb=int(vm.total // 2**20), available_mb=int(vm.available // 2**20))
    except Exception:
        pass
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return MemoryReading(total_mb=int(status.ullTotalPhys // 2**20),
                             available_mb=int(status.ullAvailPhys // 2**20))
    except Exception:
        return None


def _mimic_processes() -> list[Any]:
    """Корневые и дочерние `chrome.exe` с нужными полями — через psutil."""
    import psutil

    return [p for p in psutil.process_iter(["name", "exe", "cmdline"])
            if is_root_mimic_name(p.info.get("name"))]


def _root_profile(proc: Any, wanted: dict[str, str]) -> str | None:
    """Какому из `wanted` профилей принадлежит корневой `chrome.exe` Mimic.

    None — не Mimic, дочерний процесс или чужой профиль. Только чтение
    полей, уже снятых psutil (`name`/`exe`/`cmdline`): процесс не трогаем.
    """
    info = getattr(proc, "info", {}) or {}
    exe = str(info.get("exe") or "")
    # Windows: прежняя проверка «mimic в пути»; на macOS — по месту файла (mimic_process).
    is_mimic = ("mimic" in exe.lower()) if sys.platform != "darwin" else is_mimic_executable(exe)
    if not is_mimic:
        return None
    args = [str(a) for a in (info.get("cmdline") or [])]
    if any(a.startswith("--type=") for a in args):
        return None   # дочерний процесс; его посчитаем в дереве корня
    found = None
    for a in args:
        key, _, value = a.partition("=")
        value = value.strip().strip('"').lower()
        if key == "--client-session-id" and value in wanted:
            found = wanted[value]
        elif key == "--user-data-dir":
            tail = value.replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1]
            if tail in wanted:
                found = wanted[tail]
        if found:
            break
    return found


def find_open_profiles(profiles: Any) -> set[str]:
    """Какие из `profiles` сейчас открыты в Multilogin (ACL-1642). Только чтение.

    Общая проверка RPA/дешборда учитывает длинное и короткое имя папки,
    а без папки ищет id профиля в процессе. Сам провайдер не открываем:
    вызываем только `profile_is_running`, без CDP/MLX-запросов и остановок.
    Сбой чтения — исключение наверх.
    """
    wanted = list(dict.fromkeys(str(p).strip() for p in profiles if str(p or "").strip()))
    if not wanted:
        return set()
    from src.fb_ads_rpa.browser import MultiloginDirectCDPProvider, _find_mlx_profile_dir

    direct = MultiloginDirectCDPProvider()
    return {p for p in wanted
            if direct.profile_is_running(str(_find_mlx_profile_dir(p) or ""), p)}


def measure_profiles(profiles: Any, *, processes: Callable[[], list[Any]] = _mimic_processes) -> dict[str, int]:
    """Память (МБ) дерева процессов Mimic каждого из `profiles`. Только чтение.

    Профиль узнаём по корневому `chrome.exe` из папки Mimic (Multilogin
    кладёт его в `mlx/deps/mimic_*`) с `--client-session-id=<id профиля>`
    (замер 01.10: это id профиля из карты аккаунтов) или с последней частью
    `--user-data-dir`, равной id. Свой Chrome человека не в папке Mimic — не
    считается. Память дерева — сумма рабочих наборов корня и всех потомков
    (общие страницы считаются дважды: оценка с запасом, а не в обрез).
    Профиля не нашли — его нет в ответе. Сбой чтения — исключение наверх.
    """
    wanted = {str(p).strip().lower(): str(p) for p in profiles if str(p or "").strip()}
    out: dict[str, int] = {}
    if not wanted:
        return out
    for proc in processes():
        found = _root_profile(proc, wanted)
        if not found:
            continue
        total = 0
        for member in [proc, *_children(proc)]:
            try:
                total += int(member.memory_info().rss)
            except Exception:
                continue   # процесс ушёл или закрыт для чтения — без него
        out[found] = out.get(found, 0) + total // 2**20
    return out


def _children(proc: Any) -> list[Any]:
    try:
        return list(proc.children(recursive=True))
    except Exception:
        return []


class ProfileUsage:
    """Замер памяти идущих профилей — в своём потоке, решение его не ждёт.

    `read(profiles)` отдаёт последний готовый замер этих профилей и, если он
    устарел (`ttl_s`), запускает новый в фоне. Ответ `status`:
    `ok` (есть `per_profile`), `pending` (первый замер ещё идёт), `timeout`
    (замер висит дольше `timeout_s`; второй поверх не запускаем, пока он не
    провисит `restart_factor` таймаутов — тогда запускаем новый), `failed`
    (замер упал), `stale` (последний ответ старше `max_age_s`). Кроме `ok`
    решает оценка. Готовый фоновый замер зовёт `on_ready` — очередь
    перепроверяет решение сразу, не дожидаясь таймера.

    `background=False` — мерить прямо в вызывающем потоке (тесты с
    подставным замером).
    """

    def __init__(
        self,
        measure: Callable[[list[str]], dict[str, int]] = measure_profiles,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl_s: float = MEASURE_TTL_S,
        max_age_s: float = MEASURE_MAX_AGE_S,
        timeout_s: float = MEASURE_TIMEOUT_S,
        restart_factor: float = MEASURE_RESTART_FACTOR,
        background: bool = True,
        on_ready: Callable[[], None] | None = None,
    ) -> None:
        self._measure = measure
        self._clock = clock
        self._ttl_s = ttl_s
        self._max_age_s = max_age_s
        self._timeout_s = timeout_s
        self._restart_after_s = timeout_s * restart_factor
        self._background = background
        self.on_ready = on_ready
        self._lock = threading.Lock()
        # Последний ответ: когда, каких профилей, что (None — сбой).
        self._at: float | None = None
        self._for: frozenset[str] = frozenset()
        self._value: dict[str, int] | None = None
        self._error = ""
        self._inflight_since: float | None = None
        # Номер замера: брошенный зависший замер, вернувшись, не снимает
        # отметку «идёт» с нового.
        self._gen = 0

    def _run(self, profiles: list[str], gen: int = 0) -> None:
        try:
            value, error = dict(self._measure(profiles)), ""
        except Exception as exc:   # нечем прочитать, нет прав — решит оценка
            value, error = None, type(exc).__name__
            log.info("profile memory probe failed: %s", exc)
        with self._lock:
            self._at, self._for, self._value, self._error = self._clock(), frozenset(profiles), value, error
            if gen == self._gen:
                self._inflight_since = None
        if self._background and self.on_ready is not None:
            try:
                self.on_ready()
            except Exception:
                pass

    def read(self, profiles: list[str]) -> dict[str, Any]:
        wanted = frozenset(profiles)
        now = self._clock()
        with self._lock:
            fresh = self._at is not None and self._for == wanted and now - self._at < self._ttl_s
            hung = (self._inflight_since is not None
                    and now - self._inflight_since > self._restart_after_s)
            if hung:
                log.info("profile memory probe hung for %.0f s; starting a new one",
                         now - self._inflight_since)
            start = not fresh and (self._inflight_since is None or hung)
            if start:
                self._inflight_since = now
                self._gen += 1
            gen = self._gen
        if start:
            if self._background:
                threading.Thread(target=self._run, args=(sorted(wanted), gen), daemon=True,
                                 name="acl-profile-memory").start()
            else:
                self._run(sorted(wanted), gen)
        with self._lock:
            if self._at is not None and self._for == wanted and now - self._at < self._max_age_s:
                if self._value is None:
                    return {"status": "failed", "error": self._error}
                return {"status": "ok", "per_profile": dict(self._value), "age_s": round(now - self._at, 1)}
            if self._inflight_since is not None and now - self._inflight_since > self._timeout_s:
                return {"status": "timeout"}
            if self._inflight_since is not None:
                return {"status": "pending"}
            return {"status": "stale"}


class OpenProfileProbe:
    """Открыт ли профиль в Multilogin (ACL-1642) — только чтение, не ждёт.

    Проверка — список процессов Mimic (`find_open_profiles`): ничего не
    открывает, не закрывает и не цепляется к порту. Идёт в своём потоке;
    `read` отдаёт последний готовый ответ и никогда его не ждёт, поэтому
    под замком очереди вызывать безопасно. Нет свежего ответа, проверка
    упала или зависла — `None`: профиль считаем закрытым (как до ACL-1642),
    память спрашиваем как раньше. `read_result` также сохраняет признак ещё
    идущей проверки: перед закрытием другого окна ради памяти очередь даёт
    ей не больше одного окна свежести. Готовый ответ будит ожидающих (`on_ready`).
    `background=False` — проверять прямо в вызывающем потоке (тесты).
    """

    def __init__(
        self,
        check: Callable[[list[str]], set[str]] = find_open_profiles,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl_s: float = OPEN_TTL_S,
        max_age_s: float = OPEN_MAX_AGE_S,
        restart_s: float = OPEN_RESTART_S,
        background: bool = True,
        on_ready: Callable[[], None] | None = None,
    ) -> None:
        self._check = check
        self._clock = clock
        self._ttl_s = ttl_s
        self._max_age_s = max_age_s
        self._restart_s = restart_s
        self._background = background
        self.on_ready = on_ready
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, bool]] = {}
        self._want: set[str] = set()
        self._inflight_since: float | None = None
        self._gen = 0
        #: Когда проверка падала в последний раз: до конца TTL не повторяем
        #: (ревью #644, B1: иначе сбой + `wake` = цикл из потоков).
        self._failed_at: float | None = None
        #: Сколько раз реально проверяли (для тестов: кэш работает).
        self.checks = 0

    def _run(self, profiles: list[str], gen: int) -> None:
        try:
            opened = {str(p) for p in self._check(profiles)}
        except Exception as exc:   # нет прав / нет psutil — профиль «неизвестен»
            opened = None
            log.info("open-profile probe failed: %s", exc)
        with self._lock:
            self.checks += 1
            if gen != self._gen:
                # Зависшая старая проверка не делает свой ответ снова свежим
                # поверх уже завершившейся новой (особенно ответа «закрыт»).
                return
            now = self._clock()
            if opened is not None:
                self._failed_at = None
                for p in profiles:
                    self._cache[p] = (now, p in opened)
            else:
                self._failed_at = now
            self._inflight_since = None
        # Сбой нового не сообщает — ожидающих не будим.
        if opened is not None and self._background and self.on_ready is not None:
            try:
                self.on_ready()
            except Exception:
                pass

    def read(self, profile: str) -> bool | None:
        return self.read_result(profile)["open"]

    def read_result(self, profile: str) -> dict[str, Any]:
        """Один неблокирующий снимок факта и ещё идущей проверки под одним замком."""
        profile = str(profile or "")
        if not profile:
            return {"open": None, "pending": False}
        now = self._clock()
        with self._lock:
            hit = self._cache.get(profile)
            fresh = hit is not None and now - hit[0] < self._ttl_s
            hung = self._inflight_since is not None and now - self._inflight_since > self._restart_s
            start = False
            backoff = self._failed_at is not None and now - self._failed_at < self._ttl_s
            if not fresh:
                self._want.add(profile)
                if (self._inflight_since is None or hung) and not backoff:
                    start = True
                    self._inflight_since = now
                    self._gen += 1
            gen = self._gen
            batch = sorted(self._want) if start else []
            if start:
                self._want.clear()
        if start:
            if self._background:
                try:
                    threading.Thread(target=self._run, args=(batch, gen), daemon=True,
                                     name="acl-open-profile").start()
                except Exception as exc:   # поток не стартовал — ответа нет, как при сбое проверки
                    log.info("open-profile probe could not start: %s", exc)
                    with self._lock:
                        if gen == self._gen:
                            self._failed_at = self._clock()
                            self._inflight_since = None
            else:
                self._run(batch, gen)
        with self._lock:
            hit = self._cache.get(profile)
            if hit is not None and self._clock() - hit[0] < self._max_age_s:
                return {"open": hit[1], "pending": False}
            backoff = (self._failed_at is not None
                       and self._clock() - self._failed_at < self._ttl_s)
            # Другой пакет мог только что закончиться; запрос этого профиля
            # всё ещё стоит в очереди на следующий, а не ответил «закрыт».
            pending = self._inflight_since is not None or (profile in self._want and not backoff)
            return {"open": None, "pending": pending}


def decide(running: int, warming: int, memory: MemoryReading | None,
           settings: SlotSettings, measured_mb: int | None = None,
           current_mb: list[int] | None = None,
           profile_open: bool = False) -> dict[str, Any]:
    """Можно ли стартовать ещё один профиль. Чистая функция — всё на входе.

    `running` — сколько профилей идёт, `warming` — сколько из них стартовали
    недавно и память ещё не заняли, `measured_mb` — средняя замеренная
    память прогретого профиля (None — замера нет, решает оценка),
    `current_mb` — сколько каждый замеренный профиль занимает сейчас: до
    `profile_mb` он ещё дорастёт, этот рост (`growth_mb`) резервируем. Ответ —
    факты для телеметрии: `allow`, `reason`, `limit` (сколько разом сейчас
    выходит), память, `profile_mb` (по чём считали профиль) и его источник.

    `profile_open` (ACL-1642) — профиль задания уже открыт: его память уже
    занята и из «свободно» вычтена, нового профиля стартом не прибавится.
    Тогда `memory_low` / `below_reserve` не спрашиваем; потолок действует.
    """
    out: dict[str, Any] = {"running": running, "warming": warming, "cap": settings.ceiling,
                           "reserve_mb": settings.reserve_mb, "profile_open": bool(profile_open)}
    if memory is not None:
        out.update(total_mb=memory.total_mb, available_mb=memory.available_mb)
    if settings.override is None:
        if measured_mb is not None:
            settings = replace(settings, profile_mb=max(int(measured_mb), settings.profile_floor_mb))
            out.update(measured_mb=int(measured_mb), profile_mb_source="measured")
        else:
            out["profile_mb_source"] = "estimate"
        out["profile_mb"] = settings.profile_mb
    # ACL-2255: рост идущих профилей больше не резервируем «ГБ на профиль» — их память
    # уже в доле занятого; ждёт только то, что стартовало и ещё не заняло её (`warming`).
    growth = 0
    if settings.override is not None:
        limit = settings.override
        out.update(limit=limit, allow=running < limit,
                   reason="override" if running < limit else "override_full")
        return out
    if running >= settings.ceiling:
        out.update(limit=settings.ceiling, allow=False, reason="ceiling")
        return out
    if profile_open:
        # ACL-1642: профиль уже открыт — новой памяти нет (и знать её не нужно),
        # потолок проверен выше.
        out.update(limit=min(settings.ceiling, running + 1), allow=True, reason="profile_open")
        return out
    if memory is None:
        # Память не прочиталась: не блокируем навсегда, но и не больше двух.
        limit = min(FALLBACK_LIMIT, settings.ceiling)
        out.update(limit=limit, allow=running < limit,
                   reason="memory_unknown" if running < limit else "memory_unknown_full")
        return out
    keep = keep_free_mb(memory.total_mb, settings)
    need = keep + settings.profile_mb * warming
    out.update(need_mb=need, keep_free_mb=keep, short_mb=max(0, need - int(memory.available_mb)),
               max_used_pct=settings.max_used_pct,
               used_pct=used_pct(memory))
    if memory.available_mb < keep:
        # Занято больше допустимой доли — новый профиль не стартует, пока память
        # не вернётся (идущие профили при этом не трогаем).
        out.update(limit=running, allow=False, reason="below_reserve")
        return out
    limit = _auto_limit(running, warming, memory, settings, growth)
    ok = memory.available_mb >= need
    out.update(limit=limit, allow=ok, reason="memory_ok" if ok else "memory_low")
    return out


def _auto_limit(running: int, warming: int, memory: MemoryReading | None,
                settings: SlotSettings, growth_mb: int = 0) -> int:
    """Сколько профилей разом выходит по памяти сейчас (для показа и журнала)."""
    if memory is None:
        return max(1, min(FALLBACK_LIMIT, settings.ceiling))
    spare = (memory.available_mb - keep_free_mb(memory.total_mb, settings)
             - settings.profile_mb * warming - growth_mb)
    more = max(0, spare // settings.profile_mb) if settings.profile_mb > 0 else 0
    return int(max(1, min(settings.ceiling, running + more)))


class ProfileSlots:
    """Очередь заданий публикации к профилям: сколько разом — решает `decide`.

    Потокобезопасна; `acquire` блокирует поток задания, пока ему не дадут
    место (или его не отменят). Порядок замков: сначала свой, потом
    вызываемые из-под него `cancelled`/`on_wait` (замок заданий). Снаружи
    под замком заданий сюда не входить.
    """

    def __init__(
        self,
        *,
        memory: Callable[[], MemoryReading | None] = read_memory,
        settings: Callable[[], SlotSettings] = load_settings,
        clock: Callable[[], float] = time.monotonic,
        tick_s: float = TICK_S,
        usage: ProfileUsage | None = None,
        open_probe: OpenProfileProbe | None = None,
        evictor: Callable[[str, str, str, float], bool] | None = None,
        remote: "RemoteSlots | None" = None,
        canceller: Callable[[str, str], Any] | None = None,
        on_gone: Callable[[str, str], Any] | None = None,
    ) -> None:
        # ACL-2113: `evictor(job_id, label, profile, idle_s)` закрывает простаивающее «удобное»
        # окно (MLX stop, ждёт выхода процесса) и отвечает, закрыто ли. Вызывается
        # БЕЗ замка очереди. None — окна сами не закрываются.
        self._evictor = evictor
        # ACL-3098: ребёнок веб-режима — место выдаёт машинный координатор, локальный `decide`
        # не спрашивается; закрыть остывшее окно просит тоже координатор (heartbeat).
        self._remote = remote
        if remote is not None:
            remote.on_close = self._remote_close
            remote.on_gone = self._remote_gone
        #: ACL-3173: `on_gone(job_id, reason)` — a kept window of this job was closed for a buyer take.
        self._on_gone = on_gone
        #: ACL-3199 N1: остановить идущее задание, место которого координатор не принял обратно.
        self._canceller = canceller
        self._memory = memory
        # Замер идущих профилей (ACL-1424): готовый ответ будит ожидающих.
        self._usage = usage if usage is not None else ProfileUsage()
        if self._usage.on_ready is None:
            self._usage.on_ready = self.wake
        # ACL-1642: открыт ли профиль задания — отдельный неблокирующий кэш.
        self._open = open_probe if open_probe is not None else OpenProfileProbe()
        if self._open.on_ready is None:
            self._open.on_ready = self.wake
        self._settings = settings
        self._clock = clock
        self._tick_s = tick_s
        self._cond = threading.Condition()
        self._waiting: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        self._running: dict[str, dict[str, Any]] = {}
        # ACL-1580: сколько мест выдано каждому профилю за всё время — по
        # счётчику чтение узнаёт, что профилем успело воспользоваться другое
        # задание, пока оно ждало закрыть запущенный им профиль.
        self._grants: dict[str, int] = {}

    # ── решение под замком ─────────────────────────────────────────────

    def _busy_profiles(self) -> set[str]:
        # Оставленное открытым окно профиль не «занимает»: его новое задание
        # берёт себе (см. `_reuse_kept`), а не ждёт.
        # ACL-2113: окно, которое прямо сейчас закрывается (`closing`), занято: задание
        # того же аккаунта ждёт, пока остановка кончится, и поднимает профиль заново.
        return {r["profile"] for r in self._running.values()
                if not r.get("kept") or r.get("closing")}

    def _kept(self) -> list[str]:
        return [j for j, r in self._running.items() if r.get("kept")]

    def _kept_of(self, kind: str) -> list[str]:
        return [j for j, r in self._running.items()
                if r.get("kept") and (r.get("kept_kind") or KEPT_REVIEW) == kind]

    @staticmethod
    def _is_convenience(r: dict[str, Any]) -> bool:
        return bool(r.get("kept")) and (r.get("kept_kind") or KEPT_REVIEW) == KEPT_CONVENIENCE

    @staticmethod
    def _takes_no_slot(r: dict[str, Any]) -> bool:
        """ACL-2668/2686: «удобное» окно и (ACL-2549) окно с проблемой аккаунта потолок не занимают."""
        return bool(r.get("kept")) and (r.get("kept_kind") or KEPT_REVIEW) in (KEPT_CONVENIENCE, KEPT_PROBLEM)

    def _count_running(self, profile: str = "") -> int:
        # ACL-2668: «удобное» окно (лёгкая вкладка после чистой публикации / Check plan)
        # место не занимает: потолок его не считает. Память оно занимает по-настоящему —
        # её видит замер свободной памяти, и при нехватке окно уступает сразу (`_evict_one`).
        # ACL-2549: окно с проблемой аккаунта тоже не в счёт — других оно не задерживает.
        return len([1 for r in self._running.values()
                    if not (r.get("kept") and profile and r["profile"] == profile)
                    and not self._takes_no_slot(r)])

    def _kept_accounts(self, kind: str = KEPT_REVIEW) -> list[str]:
        return sorted({str(self._running[j].get("label") or "") for j in self._kept_of(kind)
                       if self._running[j].get("label")})

    def kept_labels(self) -> list[str]:
        """ACL-2278: accounts whose finished/kept windows still hold memory (both kinds), sorted."""
        with self._cond:
            return sorted({str(r.get("label") or "") for r in self._running.values()
                           if r.get("kept") and not r.get("closing") and r.get("label")})

    def release_kept(self, label: str) -> int:
        """Снять место с оставленного окна аккаунта, не закрывая его (ACL-1603).

        Выход, когда окно не закрыть из панели задания: человек сам решил,
        что окно можно не считать. Возвращает, сколько мест снято.
        """
        from src.meta_campaign_agent.ad_account_map import same_name_row

        label = str(label or "").strip()
        with self._cond:
            names = [str(r.get("label") or "").strip() for r in self._running.values() if r.get("kept")]
            # ACL-3657: тот же выбор, что и у «Close window»: точное имя, регистр, потом одно имя с другими пробелами.
            name = (same_name_row(names, label) if label else "").lower()
            gone = [j for j, r in self._running.items()
                    if name and r.get("kept") and str(r.get("label") or "").strip().lower() == name]
            leases = self._drop(gone)
        return self._release_remote(gone, leases)

    def release_profile_kept(self, profile: str) -> int:
        """ACL-3739: профиль закрыт — его оставленные окна мест больше не держат."""
        with self._cond:
            gone = [j for j, r in self._running.items() if r.get("kept") and r["profile"] == profile]
            leases = self._drop(gone)
        return self._release_remote(gone, leases)

    def _drop(self, gone: list[str]) -> list:
        leases = [self._running[j].get("lease_id") for j in gone]
        for j in gone:
            del self._running[j]
        self._cond.notify_all()
        return leases

    def _release_remote(self, gone: list[str], leases: list) -> int:
        if self._remote is not None:
            for lease_id in leases:
                if lease_id:
                    self._remote.release(lease_id)
        return len(gone)

    def _reuse_kept(self, profile: str) -> str:
        """Новое задание на профиль берёт место оставленного там окна.

        Возвращает вид взятого окна (`review`/`problem`/`convenience`) или "" — окна не было.
        Окно «на проверку» остаётся таким и после повторного использования (ACL-2113).
        ACL-2549: окно с проблемой — нет: новое задание (Retry) прошло чисто — проблема решена,
        и окно становится обычным (по исходу этого задания).
        """
        kinds: list[str] = []
        for j in [j for j, r in self._running.items()
                  if r.get("kept") and not r.get("closing") and r["profile"] == profile]:
            kinds.append(self._running[j].get("kept_kind") or KEPT_REVIEW)
            del self._running[j]
        if not kinds:
            return ""
        if KEPT_REVIEW in kinds:
            return KEPT_REVIEW
        return KEPT_PROBLEM if KEPT_PROBLEM in kinds else KEPT_CONVENIENCE

    def _idle_candidate(self, for_profile: str, settings: SlotSettings) -> str | None:
        """Самое давно не тронутое простаивающее «удобное» окно (LRU), которое можно закрыть.

        ACL-2790: «уступающее» окно (`preemptible`) закрывается сразу, без `kept_idle_close_s`.
        Не закрылось (окно ещё под замком чтения/команды) — пробуем его снова на следующем круге,
        но сначала любое другое подходящее окно: ждать `EVICT_RETRY_S` ему не за что.
        """
        now = self._clock()
        best: tuple[float, str] | None = None
        retry: tuple[float, str] | None = None
        for j, r in self._running.items():
            if not r.get("kept") or (r.get("kept_kind") or KEPT_REVIEW) != KEPT_CONVENIENCE:
                continue
            if r.get("closing") or r["profile"] == for_profile:
                continue
            since = float(r.get("kept_at") if r.get("kept_at") is not None else r["started"])
            preemptible = bool(r.get("preemptible"))
            if not preemptible and now - since < settings.kept_idle_close_s:
                continue
            failed = r.get("evict_failed_at")
            if failed is not None and now - float(failed) < EVICT_RETRY_S:
                if preemptible and not self._in_use(j, r) and (retry is None or since < retry[0]):
                    retry = (since, j)
                continue
            if self._in_use(j, r):
                continue
            if best is None or since < best[0]:
                best = (since, j)
        if best is None:
            best = retry
        return best[1] if best else None

    def _in_use(self, job_id: str, entry: dict[str, Any]) -> bool:
        """Кто-то идёт на профиле окна или ждёт его — окно не простаивает."""
        if any(k != job_id and o["profile"] == entry["profile"] and not o.get("kept")
               for k, o in self._running.items()):
            return True
        return any(w["profile"] == entry["profile"] for w in self._waiting.values())

    def _evict_one(self, job_id: str, profile: str) -> dict[str, Any] | None:
        """Закрыть одно простаивающее «удобное» окно ради `job_id`. Вызывать под замком очереди.

        Замок на время остановки отпускается (остановка ждёт выхода процесса, это
        секунды): под ним очередь и показ встали бы. `acquire` держит замок один раз,
        поэтому `release`/`acquire` здесь снимают и берут его целиком.
        Возвращает запись «что закрыли» или None.
        """
        if self._evictor is None:
            return None
        waiter = self._waiting.get(job_id)
        if waiter is None:
            return None
        now = self._clock()
        last = waiter.get("last_evict")
        if last is not None and now - float(last) < EVICT_GAP_S:
            return None
        cand = self._idle_candidate(profile, self._settings())
        if cand is None:
            return None
        entry = self._running[cand]
        entry["closing"] = True
        prev_evict = waiter.get("last_evict")
        waiter["last_evict"] = now
        label, prof = str(entry.get("label") or ""), entry["profile"]
        since = float(entry.get("kept_at") if entry.get("kept_at") is not None else entry["started"])
        idle_s = round(now - since, 1)
        closed = False
        self._cond.release()
        try:
            try:
                closed = bool(self._evictor(cand, label, prof, idle_s))
            except Exception:
                log.exception("Could not close the idle kept window of %s", label)
        finally:
            self._cond.acquire()
        cur = self._running.get(cand)
        if cur is not None:
            cur["closing"] = False
            if closed:
                del self._running[cand]
            else:
                cur["evict_failed_at"] = self._clock()
        self._cond.notify_all()
        if not closed:
            if entry.get("preemptible") and job_id in self._waiting:
                # ACL-2790: уступающее окно было ещё под замком — пауза `EVICT_GAP_S` (она ради
                # возврата памяти после закрытия) тут ни к чему: следующий круг пробует снова.
                self._waiting[job_id]["last_evict"] = prev_evict
            return None
        return {"label": label, "idle_s": idle_s, "job_id": cand}

    def touch(self, label: str) -> None:
        """Окно аккаунта только что использовали (чтение, ручная работа): простой — с нуля."""
        label = str(label or "").strip().lower()
        touched: list[str] = []
        with self._cond:
            for r in self._running.values():
                if r.get("kept") and str(r.get("label") or "").strip().lower() == label:
                    r["kept_at"] = self._clock()
                    touched.append(r.get("lease_id") or "")
        if self._remote is not None:
            for lease_id in touched:
                if lease_id:
                    self._remote.touch(lease_id)

    def _head(self) -> str | None:
        """Первое в очереди задание, чей профиль свободен."""
        busy = self._busy_profiles()
        for job_id, w in self._waiting.items():
            if w["profile"] not in busy:
                return job_id
        return None

    def _warming(self) -> int:
        warmup = self._settings().warmup_s
        now = self._clock()
        return sum(1 for r in self._running.values()
                   if not r.get("kept") and now - r["started"] < warmup)

    def _is_open(self, profile: str) -> bool:
        """Профиль уже открыт в Multilogin (ACL-1642). Не ждёт: кэш, `None` = нет."""
        return bool(profile) and self._open.read(profile) is True

    def _head_blocked_on_memory(self, head: str | None) -> bool:
        """Голова очереди стоит именно на памяти (не на потолке и не на обзоре окон)."""
        if head is None:
            return False
        held = self._decide_now(self._waiting[head]["profile"])
        return not held.get("allow") and held.get("reason") in ("memory_low", "below_reserve")

    def _may_start_ahead(self, job_id: str, head: str | None) -> bool:
        """ACL-1642: голова очереди ждёт память, а профиль этого задания уже открыт.

        Такое задание новой памяти не просит — пропускаем его вперёд. Не
        голодает ли голова: вперёд идут только задания на УЖЕ открытых
        профилях, их число конечно (по одному на профиль), и память головы
        они не берут. Среди таких идёт первое по очереди.
        """
        if head is None or head == job_id:
            return False
        if not self._is_open(self._waiting[job_id]["profile"]):
            return False
        if not self._head_blocked_on_memory(head):
            return False
        busy = self._busy_profiles()
        for other, w in self._waiting.items():
            if other == job_id:
                break
            if other != head and w["profile"] not in busy and self._is_open(w["profile"]):
                return False   # раньше стоит такое же задание — оно первое
        return True

    def _verdict(self, job_id: str) -> dict[str, Any]:
        w = self._waiting[job_id]
        ahead = list(self._waiting).index(job_id)
        if w["profile"] in self._busy_profiles():
            return {"allow": False, "reason": "profile", "ahead": ahead}
        head = self._head()
        jumped = False
        if head != job_id:
            if not self._may_start_ahead(job_id, head):
                # Стоим за головой, ждущей память: так и показываем (ревью #644, N3).
                return {"allow": False, "reason": "order", "ahead": ahead,
                        "behind_memory": self._head_blocked_on_memory(head)}
            jumped = True
        decision = self._decide_now(w["profile"])
        decision["ahead"] = ahead
        if jumped:
            if not (decision.get("allow") and decision.get("reason") == "profile_open"):
                # Потолок или сбой чтения: вперёд не пускаем, ждём своей очереди.
                return {"allow": False, "reason": "order", "ahead": ahead}
            decision["started_ahead"] = True
        return decision

    def _decide_now(self, profile: str = "") -> dict[str, Any]:
        """`decide` с замером прогретых профилей вместо оценки, если он есть.

        `profile` — профиль ждущего задания: оставленное на нём окно не
        считаем, задание займёт его место само.
        """
        settings = self._settings()
        # ACL-1603: окна, оставленные открытыми после сбоя (ревью), держат место.
        running = self._count_running(profile)
        measured_mb: int | None = None
        probe: dict[str, Any] = {}
        # Мерим, только когда это что-то решает: авто, кто-то идёт, потолок не взят.
        current: list[int] = []
        kept_n = len(self._kept())
        # ACL-2668: открытые «удобные» окна в `running` не входят, но замер нужен и им:
        # закрытое руками окно снимается отсюда.
        if settings.override is None and (kept_n or 0 < running < settings.ceiling):
            now = self._clock()
            settled = [r for r in self._running.values() if now - r["started"] >= settings.warmup_s]
            if settled:
                probe = self._usage.read(sorted({r["profile"] for r in settled}))
                per = probe.get("per_profile") or {}
                if probe.get("status") == "ok":
                    # Окно закрыли руками (в Multilogin) — место больше не держим.
                    for j in [j for j, r in self._running.items()
                              if r.get("kept") and r in settled and r["profile"] not in per]:
                        del self._running[j]
                    # Пересчёт, а не «минус один»: убранное окно могло быть тем,
                    # что мы и так не считали (тот же профиль) — вычли бы дважды.
                    running = self._count_running(profile)
                    kept_n = len(self._kept())
                if probe.get("status") == "ok" and per:
                    values: list[int] = []
                    for r in settled:
                        if r["profile"] not in per:
                            continue   # не нашли — не в среднем (закрылся / ещё не виден)
                        now_mb = int(per[r["profile"]])
                        # Пик: дерево, которое сжимается (профиль закрывается,
                        # ACL-1444) или ещё не выросло, среднее вниз не тянет.
                        r["peak_mb"] = max(int(r.get("peak_mb") or 0), now_mb)
                        value = r["peak_mb"]
                        if now - r["started"] < settings.settle_s:
                            # Молодой профиль кампании/редактор ещё не открыл —
                            # не легче оценки, что бы ни показал замер.
                            value = max(value, settings.profile_mb)
                        values.append(value)
                        current.append(now_mb)
                    if values:
                        # ACL-1603: самый тяжёлый из недавних замеров, не среднее.
                        measured_mb = int(max(values))
        memory = self._memory()
        opened = self._open.read_result(profile)
        decision = decide(running, self._warming(), memory, settings, measured_mb, current,
                          profile_open=opened["open"] is True)
        if opened["pending"]:
            decision["profile_open_pending"] = True
        if kept_n:
            decision["kept"] = kept_n
            # ACL-2113: `kept_accounts` — окна на проверке (их закрывает человек);
            # «удобные» окна уступают место сами и перечислены отдельно.
            decision["kept_accounts"] = self._kept_accounts(KEPT_REVIEW)
            if self._kept_of(KEPT_CONVENIENCE):
                decision["convenience_accounts"] = self._kept_accounts(KEPT_CONVENIENCE)
                decision["idle_close_s"] = settings.kept_idle_close_s
            if (not decision.get("allow") and decision.get("reason") == "ceiling"
                    and self._kept_of(KEPT_REVIEW)):
                # Потолок занят окнами на проверке: человеку надо их закрыть.
                # ACL-2668: «удобные» окна потолок не занимают — на них не ссылаемся.
                decision["reason"] = "review_windows"
        if probe:
            decision["measure"] = probe.get("status")
            if current:
                # Только числа: id профилей в телеметрию не уходят (ревью #425).
                decision["per_profile_mb"] = sorted(current)
        return decision

    # ── для заданий ────────────────────────────────────────────────────

    def acquire(
        self,
        job_id: str,
        profile: str,
        *,
        cancelled: Callable[[], bool] = lambda: False,
        on_wait: Callable[[dict[str, Any]], None] | None = None,
        share_profile: bool = False,
        once: bool = False,
    ) -> dict[str, Any] | None:
        """Ждать места для задания. None — задание отменили, пока ждало.

        ACL-2268: `once=True` (background warm-up) - one look, no waiting and no eviction: the first "no"
        returns None and leaves no entry in the queue. A window of another account is never closed for it.

        Ответ: `waited_s`, `decision` (что разрешило старт), `first_hold`
        (почему пришлось ждать; None — не ждало), `shared`.

        ACL-1580: `share_profile=True` (чтение спенда запускает закрытый
        профиль) — если место этого профиля уже держит другое задание, чтение
        берёт его же место (`shared`, в «running» не встаёт, `release` ему
        отпускать нечего). Память профиля уже учтена; а ждать в очереди
        нельзя: Publish на этом профиле держит место и ждёт замок профиля,
        который держит чтение, — ждали бы друг друга. Проверка — под замком
        очереди, на каждом круге ожидания.
        """
        profile = str(profile or job_id)
        if self._remote is None:
            return self._acquire(job_id, profile, cancelled=cancelled, on_wait=on_wait,
                                 share_profile=share_profile, once=once)
        outcome: dict[str, Any] = {}
        try:
            got = self._acquire(job_id, profile, cancelled=cancelled, on_wait=on_wait,
                                share_profile=share_profile, once=once, outcome=outcome)
        finally:
            if not outcome.get("granted"):
                # ACL-3098: запрос снят (отмена, разовый, общий профиль) — координатор его забывает.
                self._remote.cancel(job_id)
        return got

    def _acquire(self, job_id: str, profile: str, *, cancelled: Callable[[], bool],
                 on_wait: Callable[[dict[str, Any]], None] | None, share_profile: bool, once: bool,
                 outcome: dict[str, Any] | None = None) -> dict[str, Any] | None:
        with self._cond:
            enqueued = self._clock()
            self._waiting[job_id] = {"profile": profile, "since": enqueued}
            first_hold: dict[str, Any] | None = None
            last_note: tuple | None = None
            closed_for_room: list[dict[str, Any]] = []
            try:
                while True:
                    if cancelled():
                        return None
                    if share_profile and profile in self._busy_profiles():
                        del self._waiting[job_id]
                        self._cond.notify_all()
                        return {"waited_s": round(self._clock() - enqueued, 1),
                                "decision": {"allow": True, "reason": "shared_profile"},
                                "first_hold": first_hold, "shared": True}
                    verdict = self._verdict(job_id) if self._remote is None else self._remote_verdict(job_id)
                    probe_wait_s = 0.0
                    if (self._evictor is not None and verdict.get("profile_open_pending")
                            and verdict.get("reason") in ("memory_low", "below_reserve",
                                                          "memory_unknown_full")):
                        # ACL-1642: неизвестный первый ответ ещё может означать ноль
                        # новой памяти. До закрытия ДРУГОГО окна дайте фоновой проверке
                        # ответить; замок на ожидании свободен. Бюджет один на задание,
                        # зависший/перезапущенный замер не продлевает его бесконечно.
                        since = self._waiting[job_id].setdefault("open_probe_wait_since", self._clock())
                        probe_wait_s = max(0.0, OPEN_TTL_S - (self._clock() - since))
                    if once and not verdict.get("allow"):
                        return None
                    if (not verdict.get("allow") and self._evictor is not None and self._remote is None
                            and verdict.get("reason") in EVICT_REASONS and probe_wait_s <= 0):
                        # ACL-2113: место или память заняты «удобными» окнами — закрыть
                        # самое давнее простаивающее и проверить заново.
                        done = self._evict_one(job_id, profile)
                        if done is not None:
                            closed_for_room.append(done)
                            continue
                    if verdict.get("allow"):
                        del self._waiting[job_id]
                        stale = ([r.get("lease_id") for r in self._running.values()
                                  if r.get("kept") and not r.get("closing") and r["profile"] == profile]
                                 if self._remote is not None else [])
                        reused = self._reuse_kept(profile)
                        self._running[job_id] = {"profile": profile, "started": self._clock()}
                        if self._remote is not None:
                            # ACL-3098: тёплое окно этого профиля координатор уже отдал новому месту.
                            self._running[job_id]["lease_id"] = verdict.get("lease_id")
                            for lease_id in stale:
                                if lease_id and lease_id != verdict.get("lease_id"):
                                    self._remote.forget(lease_id)
                            if outcome is not None:
                                outcome["granted"] = True
                        self._grants[profile] = self._grants.get(profile, 0) + 1
                        self._cond.notify_all()   # следующий в очереди — перепроверить
                        return {"waited_s": round(self._clock() - enqueued, 1),
                                "decision": verdict, "first_hold": first_hold, "shared": False,
                                "reused_kept": reused, "closed_for_room": closed_for_room}
                    if first_hold is None:
                        first_hold = verdict
                    note: tuple = (verdict.get("reason"), verdict.get("ahead"),
                                   bool(verdict.get("behind_memory")))
                    if verdict.get("reason") == "memory_low":
                        # Причина на экране — «свободно X ГБ, профиль ~Y ГБ»:
                        # заметная перемена цифр тоже новость (шаг 0,5 / 0,25 ГБ).
                        note += (int(verdict.get("available_mb") or 0) // 512,
                                 int(verdict.get("profile_mb") or 0) // 256)
                    if on_wait is not None and note != last_note:
                        last_note = note
                        try:
                            on_wait(dict(verdict))
                        except Exception:
                            pass   # показ очереди не должен ронять задание
                    self._cond.wait(timeout=min(self._tick_s, probe_wait_s)
                                    if probe_wait_s > 0 else self._tick_s)
            finally:
                if job_id in self._waiting:
                    del self._waiting[job_id]
                    self._cond.notify_all()

    def release(self, job_id: str) -> None:
        """Задание кончилось — место свободно, ожидающие перепроверяют."""
        with self._cond:
            gone = self._running.pop(job_id, None)
            self._cond.notify_all()
        if self._remote is not None and gone and gone.get("lease_id"):
            self._remote.release(gone["lease_id"])

    # ── ACL-3098: веб-режим, место у машинного координатора ─────────────

    def _remote_verdict(self, job_id: str) -> dict[str, Any]:
        """Решение координатора для ждущего задания. Вызывать под замком; на время запроса он отпускается."""
        w = self._waiting[job_id]
        ahead = list(self._waiting).index(job_id)
        if w["profile"] in self._busy_profiles():
            return {"allow": False, "reason": "profile", "ahead": ahead}
        remote = self._remote
        self._cond.release()
        try:
            verdict = remote.acquire(job_id, w["profile"], w["profile"])
            fallback = (verdict.get("reason") == SERVER_QUEUE_DOWN and bool(verdict.get("unreachable"))
                        and remote.local_fallback_allowed())
            if remote.gateway_alive is not None:
                remote.note_fallback(fallback)
        finally:
            self._cond.acquire()
        if fallback:
            return self._desktop_fallback_verdict(job_id, ahead)
        return verdict

    def _desktop_fallback_verdict(self, job_id: str, ahead: int) -> dict[str, Any]:
        """G-C: шлюза нет — своё решение по памяти, но не больше DESKTOP_FALLBACK_MAX профилей.

        Профили, поднятые так, у координатора не числятся и после его возврата не переподключаются:
        пока они идут, машина может быть выше потолка на ≤ DESKTOP_FALLBACK_MAX. Новые старты после
        возврата координатора — снова только с его выдачей."""
        if len(self._running) >= DESKTOP_FALLBACK_MAX:
            return {"allow": False, "reason": "ceiling", "ceiling": DESKTOP_FALLBACK_MAX, "ahead": ahead,
                    "fallback": DESKTOP_FALLBACK}
        verdict = self._verdict(job_id)
        verdict["fallback"] = DESKTOP_FALLBACK
        return verdict

    def _remote_gone(self, lease_id: str, reason: str) -> None:
        """ACL-3173: the coordinator dropped a kept window's lease (taken to a buyer's PC, already closed)."""
        with self._cond:
            job_id = next((j for j, r in self._running.items() if r.get("lease_id") == lease_id), None)
            entry = self._running.get(job_id) if job_id else None
            if entry is not None and entry.get("kept"):
                del self._running[job_id]
            elif entry is not None:
                entry["lease_id"] = None   # a running job is never dropped; keep it, the slot is not ours
            self._cond.notify_all()
        if job_id and self._on_gone is not None:
            try:
                self._on_gone(job_id, reason)
            except Exception:
                log.exception("Could not mark job %s as closed after its window was taken", job_id)

    def _remote_close(self, lease_id: str, reason: str) -> None:
        """Координатор просит закрыть оставленное окно (остыло / нужно место). Идущее задание не трогаем."""
        with self._cond:
            job_id = next((j for j, r in self._running.items() if r.get("lease_id") == lease_id), None)
            entry = self._running.get(job_id) if job_id else None
            refused = reason.startswith(REATTACH_REFUSED)
            refused_running = refused and entry is not None and not entry.get("kept")
            if refused_running:
                entry["lease_id"] = None      # место не наше: release по концу задания координатору не шлём
            elif entry is not None and (not entry.get("kept") or entry.get("closing")):
                return
        if refused_running:
            why = reason.partition(":")[2] or "ceiling"
            log.error("Job %s lost its profile slot while the slot coordinator restarted (%s); stopping it",
                      job_id, why)
            if self._canceller is None:
                log.error("Job %s keeps running outside the machine slot count: nothing can stop it here", job_id)
                return
            try:
                self._canceller(job_id, why)
            except Exception:
                log.exception("Could not stop job %s after its slot was refused", job_id)
            return
        with self._cond:
            entry = self._running.get(job_id) if job_id else None
            if entry is not None and (not entry.get("kept") or entry.get("closing")):
                return
            if entry is not None:
                entry["closing"] = True
                label, prof = str(entry.get("label") or ""), entry["profile"]
                since = float(entry.get("kept_at") if entry.get("kept_at") is not None else entry["started"])
                idle_s = round(self._clock() - since, 1)
        if entry is None:
            self._remote.release(lease_id)    # окна здесь уже нет — место не держим
            return
        closed = False
        if self._evictor is not None:
            try:
                closed = bool(self._evictor(job_id, label, prof, idle_s))
            except Exception:
                log.exception("Could not close the %s kept window of %s", reason, label)
        with self._cond:
            cur = self._running.get(job_id)
            if cur is not None:
                cur["closing"] = False
                if closed:
                    del self._running[job_id]
            self._cond.notify_all()
        if closed:
            self._remote.release(lease_id)
        elif reason.startswith(REATTACH_REFUSED):
            # Место уже забыто (координатор его не принял): повтора не будет — сказать об этом в лог.
            log.error("Kept window of %s stays open outside the machine slot count: it could not be closed",
                      label)

    def keep(self, job_id: str, label: str = "", kind: str = KEPT_REVIEW, *,
             preemptible: bool = False) -> None:
        """Задание кончилось, но окно профиля оставлено открытым (ACL-1603).

        Место остаётся занятым, пока профиль не закроют (`release`): иначе
        очередь не видела бы открытых окон и пускала третий и четвёртый Mimic.

        ACL-2113: `kind` — зачем окно оставлено. `review` (по умолчанию) — человеку
        нужно проверить, окно держит место, пока его не закроют. `convenience` —
        чистая публикация, окно оставлено для удобства: место не занимает
        (ACL-2668) и, когда новому заданию не хватает памяти, сразу уступает
        (`evictor`).

        ACL-2790: `preemptible=True` (только для `convenience`) — окно оставлено после чтения или
        команды покупателя лишь затем, чтобы следующая команда не поднимала профиль заново. Любое
        задание, которому нужно место или память, закрывает его сразу, не дожидаясь простоя.
        """
        with self._cond:
            if job_id in self._running:
                r = self._running[job_id]
                r["kept"] = True
                r["label"] = str(label or "")
                r["kept_kind"] = kind if kind in KEPT_KINDS else KEPT_REVIEW
                r["preemptible"] = bool(preemptible) and r["kept_kind"] == KEPT_CONVENIENCE
                r["kept_at"] = self._clock()
            entry = self._running.get(job_id)
            self._cond.notify_all()
        if self._remote is not None and entry is not None and entry.get("lease_id"):
            self._remote.warm(entry["lease_id"], entry["kept_kind"])

    def grants(self, profile: str) -> int:
        """Сколько мест выдано этому профилю (ACL-1580)."""
        with self._cond:
            return self._grants.get(str(profile or ""), 0)

    def holds(self, job_id: str, profile: str = "") -> bool:
        """ACL-2262: держит ли это задание сейчас своё место (оно идёт, а не ждёт) — для этого профиля."""
        with self._cond:
            run = self._running.get(str(job_id or ""))
            # ACL-2273: ids differ only by case/spaces in the account map; same physical profile.
            return run is not None and (not profile or str(run.get("profile") or "").strip().lower()
                                        == str(profile).strip().lower())

    def others_on(self, profile: str, job_id: str | tuple[str, ...] = "") -> bool:
        """Держит ли место этого профиля или ждёт его кто-то, кроме `job_id` (ACL-1580)."""
        profile = str(profile or "")
        excluded = {job_id} if isinstance(job_id,str) else set(job_id)
        with self._cond:
            return any(j not in excluded and r["profile"] == profile and not r.get("kept")
                       for j, r in [*self._running.items(), *self._waiting.items()])

    def wake(self) -> None:
        """Перепроверить сейчас (отмена ждущего задания)."""
        with self._cond:
            self._cond.notify_all()

    def occupied(self) -> bool:
        """Идёт или ждёт хоть одно задание, либо открыто оставленное окно (ACL-2260)."""
        with self._cond:
            return bool(self._running or self._waiting)

    def working(self) -> bool:
        """Идёт или ждёт хоть одно задание; оставленные открытыми окна не в счёт (ACL-2668).

        Окно, оставленное после публикации или Check plan, само ничего не делает: утреннее
        чтение кабинетов и пересборку отчёта оно не откладывает.
        """
        with self._cond:
            return bool(self._waiting) or any(not r.get("kept") for r in self._running.values())

    def snapshot(self) -> dict[str, Any]:
        """Что идёт, что ждёт и что решилось бы для следующего — для дешборда."""
        with self._cond:
            settings = self._settings()
            return {
                "settings": asdict(settings),
                "mode": "override" if settings.override is not None else "auto",
                "running": [{"job_id": j, "profile": r["profile"], "kept": bool(r.get("kept")),
                             "kept_kind": (r.get("kept_kind") or KEPT_REVIEW) if r.get("kept") else ""}
                            for j, r in self._running.items()],
                "waiting": [{"job_id": j, "profile": w["profile"]} for j, w in self._waiting.items()],
                "next": self._decide_now() if self._remote is None else {"reason": SERVER_QUEUE},
            }


# ── ACL-3098: веб-режим — места профилей у машинного координатора ──────────
SLOT_URL_ENV = "ACL_SLOT_COORDINATOR_URL"
SLOT_TOKEN_ENV = "ACL_SLOT_TOKEN"
#: ACL-3183 G-C: десктоп входит в машинный пул только по явной настройке — URL координатора и файл
#: токена, который шлюз переписывает при каждом старте (`<web-root>\gateway\slot_token`).
SLOT_TOKEN_FILE_ENV = "ACL_SLOT_TOKEN_FILE"
GATEWAY_URL_ENV = "ACL_GATEWAY_URL"
DEFAULT_GATEWAY_URL = "http://127.0.0.1:9400"
DESKTOP_HOLDER = "desktop"
#: Координатор и шлюз оба лежат — десктоп решает сам, но не больше стольких профилей разом.
DESKTOP_FALLBACK_MAX = 2
DESKTOP_FALLBACK = "desktop_fallback"
REMOTE_TIMEOUT_S = 3.0
REMOTE_HEARTBEAT_S = 15.0
SERVER_QUEUE = "server_queue"
SERVER_QUEUE_DOWN = "server_queue_unavailable"
#: ACL-3199 N1: координатор не принял позднее возвращение места (`src/web_gateway/slots.py`).
REATTACH_REFUSED = "reattach_refused"


class RemoteSlots:
    """Клиент координатора мест шлюза (`src/web_gateway/slots_server.py`).

    Работает только в ребёнке веб-режима: там решение «можно ли поднять профиль» принимает
    координатор на всю машину, а не этот процесс. Координатор недоступен — новых стартов нет
    (ждём «очередь сервера»), идущие задания не трогаются. Тихого отката на локальное решение нет.

    `post(path, body) -> (status, json)` подменяется в тестах; по умолчанию — urllib на loopback.
    Heartbeat держит все места этого процесса (идущие и тёплые); ответ `close` (координатор решил
    закрыть остывшее/вытесняемое окно) отдаётся в `on_close(lease_id, reason)`.
    """

    def __init__(self, url: str, token: str, holder: str, *,
                 post: Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]] | None = None,
                 heartbeat_s: float = REMOTE_HEARTBEAT_S, start_thread: bool = True,
                 token_file: "str | os.PathLike[str] | None" = None,
                 gateway_alive: Callable[[], bool] | None = None) -> None:
        self.url = str(url or "").rstrip("/")
        self.token = str(token or "")
        self.holder = str(holder or "")
        #: ACL-3183 G-C: у десктопа токен в файле (шлюз меняет его при каждом старте) — читаем на запрос.
        self.token_file = token_file
        #: Только у десктопа: проверка «шлюз жив». У ребёнка веб-режима None — отката нет никогда.
        self.gateway_alive = gateway_alive
        #: Последний запрос не дошёл до координатора (сеть/порт), а не получил отказ.
        self.last_unreachable = False
        self._token_problem: str | None = None
        self._in_fallback = False
        self._post = post if post is not None else self._http_post
        self._heartbeat_s = float(heartbeat_s)
        self._lock = threading.Lock()
        self._leases: dict[str, dict[str, Any]] = {}
        self.on_close: Callable[[str, str], None] | None = None
        #: ACL-3173: the coordinator dropped this lease (the profile went to a buyer's own PC; it is closed).
        self.on_gone: Callable[[str, str], None] | None = None
        #: Закрытие окна идёт вне цикла heartbeat: медленный стоп MLX не должен задержать продление
        #: остальных мест дольше LEASE_TTL координатора (тогда их место ушло бы другому, а reattach
        #: вернул бы его сверх потолка). Тесты подменяют на синхронный вызов.
        self.run_close: Callable[[Callable[[], None]], None] = (
            lambda fn: threading.Thread(target=fn, name="acl-slot-close", daemon=True).start())
        self._closing: set[str] = set()
        self._stop = threading.Event()
        if start_thread:
            threading.Thread(target=self._loop, name="acl-slot-heartbeat", daemon=True).start()

    def _http_post(self, path: str, body: dict[str, Any], *, headers: "dict[str, str] | None" = None,
                   timeout: "float | None" = None) -> tuple[int, dict[str, Any]]:
        import json
        import urllib.error
        import urllib.request

        req = urllib.request.Request(f"{self.url}{path}", data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"content-type": "application/json",
                                              "x-acl-slot-token": self.current_token(), **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout or REMOTE_TIMEOUT_S) as res:  # noqa: S310 - loopback
                return res.status, json.loads(res.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as err:
            try:
                return err.code, json.loads(err.read().decode("utf-8") or "{}")
            except Exception:
                return err.code, {}

    def current_token(self) -> str:
        if self.token_file is None:
            return self.token
        from pathlib import Path

        try:
            token = Path(self.token_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            problem = f"{type(exc).__name__} errno={getattr(exc, 'errno', None)}"
            if problem != self._token_problem:
                log.warning("Slot token file %s is not readable (%s); the coordinator will refuse",
                            self.token_file, problem)
            self._token_problem = problem
            return ""
        if self._token_problem is not None:
            log.info("Slot token file %s is readable again", self.token_file)
        self._token_problem = None
        return token

    def local_fallback_allowed(self) -> bool:
        """G-C: десктоп решает сам, только когда координатор недоступен И шлюз не отвечает на /health.
        Ребёнок веб-режима — никогда (у него нет `gateway_alive`)."""
        if self.gateway_alive is None:
            return False
        try:
            return not self.gateway_alive()
        except Exception:
            log.exception("Gateway health probe failed; waiting for the server queue instead of deciding locally")
            return False

    def note_fallback(self, active: bool) -> None:
        """Вход в своё решение и выход из него — в лог, по одному разу на переход."""
        if active != self._in_fallback:
            if active:
                log.warning("Slot coordinator and gateway are down: deciding locally, at most %s profiles",
                            DESKTOP_FALLBACK_MAX)
            else:
                log.info("Slot coordinator is back: profiles start only with its grant again")
        self._in_fallback = active

    def _call(self, path: str, body: dict[str, Any]) -> dict[str, Any] | None:
        try:
            status, data = self._post(path, body)
        except Exception as exc:
            log.warning("Slot coordinator unreachable (%s): %s", path, type(exc).__name__)
            self.last_unreachable = True
            return None
        self.last_unreachable = False
        if status >= 300 and status != 202:
            log.warning("Slot coordinator refused %s with %s", path, status)
            return None
        return data if isinstance(data, dict) else {}

    def acquire(self, job_id: str, profile: str, account: str = "") -> dict[str, Any]:
        """Решение для ожидающего задания в форме `decide`: allow/reason (+ lease_id при выдаче)."""
        ans = self._call("/slots/acquire", {"holder": self.holder, "job_id": job_id, "profile_id": profile,
                                            "account": account})
        if ans is None:
            # Отказ (401 за старый токен, 400, 500) — не «недоступен»: откат десктопа только на сбой связи.
            return {"allow": False, "reason": SERVER_QUEUE_DOWN, "unreachable": self.last_unreachable}
        if ans.get("reason") == "held" and ans.get("final"):
            # ACL-3173 M5: the account is with a buyer on their own PC; the job ends with that text.
            from src.fb_ads_rpa.profile_lease import ProfileLeaseError
            from src.web import buyer_holds

            hold = buyer_holds.held_profile_id(profile)
            if hold is not None:
                raise buyer_holds.ProfileHeld(hold)
            raise ProfileLeaseError("This account was with a buyer on their own PC when the job asked for it. "
                                    "Start the job again once it is back on the server.")
        if ans.get("granted") is True and ans.get("lease_id"):
            with self._lock:
                self._leases[str(ans["lease_id"])] = {"job_id": job_id, "profile_id": profile, "account": account,
                                                      "state": "running", "kind": "", "held": False}
            return {"allow": True, "reason": "server_grant", "lease_id": str(ans["lease_id"]),
                    "reused_warm": bool(ans.get("reused_warm"))}
        position = int(ans.get("position") or 0)
        return {"allow": False, "reason": SERVER_QUEUE, "server_reason": str(ans.get("reason") or ""),
                "position": position, "ahead": max(0, position - 1), "closing": ans.get("closing")}

    def cancel(self, job_id: str) -> None:
        """Ожидание снято (отмена, разовый запрос): координатор забывает запрос.

        ACL-3199 N8: если место успели выдать, а задание его так и не приняло (сбой между выдачей и
        записью), оно забывается и здесь — иначе heartbeat продлевал бы его, а после перезапуска
        координатора вернул бы место, которого никто не держит."""
        with self._lock:
            for lease_id in [lid for lid, meta in self._leases.items() if meta.get("job_id") == job_id]:
                del self._leases[lease_id]
        self._call("/slots/release", {"job_id": job_id})

    def release(self, lease_id: str) -> None:
        with self._lock:
            self._leases.pop(str(lease_id), None)
        self._call("/slots/release", {"lease_id": lease_id})

    def forget(self, lease_id: str) -> None:
        """Место уже снято координатором (тёплое окно взято новым заданием) — только перестать его держать."""
        with self._lock:
            self._leases.pop(str(lease_id), None)

    def warm(self, lease_id: str, kind: str, held: bool = False) -> None:
        with self._lock:
            lease = self._leases.get(str(lease_id))
            if lease is not None:
                lease.update(state="warm", kind=kind, held=bool(held))
        self._call("/slots/warm", {"lease_id": lease_id, "kind": kind, "held": bool(held)})

    def touch(self, lease_id: str) -> None:
        self._call("/slots/touch", {"lease_id": lease_id})

    def profile_status(self, profile_id: str) -> dict[str, int] | None:
        """ACL-3173: running/waiting/warm of one profile on the whole machine; None — not answered."""
        ans = self._call("/slots/profile", {"profile_id": profile_id})
        if ans is None or not all(isinstance(ans.get(k), int) for k in ("running", "waiting", "warm")):
            return None
        return {k: int(ans[k]) for k in ("running", "waiting", "warm")}

    def own_windows(self, profile_id: str) -> int:
        """ACL-3635: how many of the warm windows of this profile are of this child itself."""
        with self._lock:
            return sum(1 for m in self._leases.values() if m.get("state") == "warm"
                       and str(m.get("profile_id") or "").casefold() == profile_id.casefold())

    def drop_profile(self, profile_id: str, reason: str = "taken") -> bool:
        """ACL-3173: the profile went to a buyer's PC (already stopped): drop its warm windows everywhere."""
        ans = self._call("/slots/drop-profile", {"profile_id": profile_id, "reason": reason})
        return ans is not None and isinstance(ans.get("dropped"), int)

    def heartbeat_once(self) -> None:
        with self._lock:
            leases = dict(self._leases)
        for lease_id, meta in leases.items():
            ans = self._call("/slots/heartbeat", {"lease_id": lease_id})
            if ans is None:
                continue          # координатор лежит: место держим, при возврате придёт reattach
            if ans.get("gone"):
                self._gone(lease_id, str(ans["gone"]))
                continue
            if ans.get("unknown"):
                # Координатор перезапущен: вернуть место, как оно есть.
                back = self._call("/slots/reattach", {"lease_id": lease_id, "holder": self.holder, **meta})
                if back is not None and back.get("gone"):
                    self._gone(lease_id, str(back["gone"]))       # ACL-3173 B3: never brought back
                    continue
                if back is not None and back.get("refused"):
                    # ACL-3199 N1: место ушло другому — не держим его и закрываем окно/задание.
                    log.warning("Slot coordinator refused to take back a slot (%s); closing it", back["refused"])
                    self.forget(lease_id)
                    if self.on_close is not None:
                        self._close_in_background(lease_id, f"{REATTACH_REFUSED}:{back['refused']}")
                continue
            if ans.get("close") and self.on_close is not None:
                self._close_in_background(lease_id, str(ans["close"]))

    def _gone(self, lease_id: str, reason: str) -> None:
        """ACL-3173: the coordinator dropped this lease; stop holding it and tell the queue (no reattach)."""
        self.forget(lease_id)
        if self.on_gone is not None:
            try:
                self.on_gone(lease_id, reason)
            except Exception:
                log.exception("Could not mark a dropped slot as closed")

    def _close_in_background(self, lease_id: str, reason: str) -> None:
        with self._lock:
            if lease_id in self._closing:
                return            # уже закрывается: второй стоп того же окна не нужен
            self._closing.add(lease_id)
        on_close = self.on_close

        def run() -> None:
            try:
                if on_close is not None:
                    on_close(lease_id, reason)
            except Exception:
                log.exception("Could not close a profile the slot coordinator asked to close")
            finally:
                with self._lock:
                    self._closing.discard(lease_id)

        self.run_close(run)

    def _loop(self) -> None:
        while not self._stop.wait(self._heartbeat_s):
            try:
                self.heartbeat_once()
            except Exception:
                log.exception("slot heartbeat failed")

    def stop(self) -> None:
        self._stop.set()


def remote_slots_from_env(*, start_thread: bool = True) -> RemoteSlots | None:
    """RemoteSlots, если процесс — ребёнок веб-режима (`ACL_SLOT_COORDINATOR_URL`); иначе None.

    Токен координатора сразу убирается из окружения: Playwright, git и помощники Multilogin,
    которых запускает этот процесс, его не наследуют.
    """
    url = (os.environ.get(SLOT_URL_ENV) or "").strip()
    token = os.environ.pop(SLOT_TOKEN_ENV, "")
    user = (os.environ.get("ACL_WEB_USER") or "").strip().lower()
    if not user and not token and not os.environ.get("ACL_WEB_CHILD_SECRET"):
        # Только процесс без признаков ребёнка шлюза — десктоп. Ребёнок с пустой почтой остаётся
        # на машинном координаторе (holder "anonymous"), а не получает свои места без потолка.
        return _desktop_remote_from_env(url, start_thread=start_thread)
    import hashlib

    holder = hashlib.sha256(user.encode("utf-8")).hexdigest()[:16] if user else "anonymous"
    if not url or not token:
        # Веб-режим без координатора — сбой запуска. Локальные места здесь значили бы обход потолка
        # машины, поэтому клиент «всегда недоступен»: новые старты ждут очередь сервера.
        log.error("Web workspace started without its slot coordinator; profiles will not start")
        return RemoteSlots("", "", holder, post=_coordinator_missing, start_thread=False)
    return RemoteSlots(url, token, holder, start_thread=start_thread)


def _desktop_remote_from_env(url: str, *, start_thread: bool) -> RemoteSlots | None:
    """ACL-3183 G-C: десктоп в машинном пуле — только при обеих настройках; иначе всё как было (None)."""
    token_file = (os.environ.get(SLOT_TOKEN_FILE_ENV) or "").strip()
    if not url and not token_file:
        return None
    if not url or not token_file:
        log.warning("Desktop slot pool needs both %s and %s; using this computer's own slots",
                    SLOT_URL_ENV, SLOT_TOKEN_FILE_ENV)
        return None
    gateway = (os.environ.get(GATEWAY_URL_ENV) or DEFAULT_GATEWAY_URL).strip().rstrip("/")
    return RemoteSlots(url, "", DESKTOP_HOLDER, token_file=token_file,
                       gateway_alive=lambda: _gateway_health_ok(gateway), start_thread=start_thread)


def _gateway_health_ok(gateway_url: str) -> bool:
    """Шлюз жив, если ответил хоть что-то (и 503 — процесс есть, координатор ему тоже принадлежит).
    «Лежит» — только нет соединения или нет ответа: тогда десктоп вправе решать сам."""
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(f"{gateway_url}/health", timeout=REMOTE_TIMEOUT_S):  # noqa: S310
            return True
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False


def _coordinator_missing(path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    raise ConnectionError("slot coordinator is not configured")
