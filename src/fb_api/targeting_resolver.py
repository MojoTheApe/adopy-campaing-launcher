"""Резолвер детального таргетинга: интересы, поведения, должности, работодатели (ACL-1771).

Библиотека таргетов — это строки человека: «Title Case», «Alpari Group or Plus500», поведения,
должности, работодатели. Точный поиск по имени их не находит. Порядок поиска для одного термина:

1. подтверждённый ранее выбор (локальный кэш, `get_local_config_dir()`); id интересов
   перепроверяются тем же пакетным `adinterestvalid` (`interest_fbid_list`), без лишних чтений;
2. точное имя через `adinterestvalid`;
3. `/search type=adinterest q=…`, постранично;
4. список поведений `adTargetingCategory class=behaviors` (один раз на задание), затем
   `adworkposition`, `adworkemployer`, `adeducationschool`,
   `adeducationmajor` (документированные типы поиска);
5. если вся строка не нашлась — делим по « or » / «/» и ищем каждую часть отдельно. Даже когда все
   части найдены точно, разбиение — это ДРУГОЙ таргетинг (OR вместо одного термина), поэтому оно
   предлагается как кандидат и требует разового подтверждения.

Молчаливой подмены нет: автоматически берётся только точное совпадение имени (регистр,
повторные пробелы и разделители «- _ /» не важны; символы + # & . и диакритика СОХРАНЯЮТСЯ).
Всё остальное — «picked X for Y?» с кандидатами: публикация блокируется до подтверждения.
Потолка чтений нет (ACL-2668 #36): все термины проверяются за один Check plan; паузу между
вызовами держит клиент Graph, повторы снимает кэш поиска. Только чтения: ни одного POST.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import tempfile
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.fb_api.facts_cache import plausible_pick
from src.fb_api.graph import GraphError

#: Куда кладётся тип попадания в `flexible_spec`.
BUCKETS = ("interests", "behaviors", "work_positions", "work_employers",
           "education_schools", "education_majors")
#: Разбиение «A or B»: в кэше это отдельный тип с набором выборов.
SPLIT = "split"
#: Типы поиска Graph для должностей/работодателей/учебных заведений (q=термин, одна страница).
WORK_SEARCHES = (("work_positions", "adworkposition"), ("work_employers", "adworkemployer"))
EDU_SEARCHES = (("education_schools", "adeducationschool"), ("education_majors", "adeducationmajor"))

#: ACL-2668 (#36, решение владельца 16.11): у поиска интересов НЕТ потолка чтений - Check plan проверяет все
#: термины за один проход. Паузу между вызовами держит клиент Graph (`min_interval_s`), повторы снимает кэш.
#: Числа ниже - только ОЦЕНКА чтений для запаса бюджета публикации (`creator.estimate_targeting_reads`):
#: база + шаг на каждую различную строку (целую и каждую её часть). Это не потолок.
JOB_READ_BASE = 6
JOB_READ_PER_TERM = 6
#: Верх ОЦЕНКИ чтений таргетинга (`creator.estimate_targeting_reads`). Это не потолок: у поиска его нет (#36),
#: у публикации своего бюджета вызовов тоже нет (ACL-2668, решение 8). После Check plan результаты в кэше.
PUBLISH_READS_ALLOWANCE = 90
#: Сколько секунд результаты поиска живут между Check plan и публикацией (повторных чтений нет).
SEARCH_CACHE_TTL_S = 600.0
#: Страниц на один поиск - это объём ответа, а не бюджет: точное имя Meta отдаёт в первой полусотне,
#: дальше идут слабые кандидаты, из которых показываем только MAX_CANDIDATES.
SEARCH_PAGES = 2
BEHAVIOR_PAGES = 3
SEARCH_LIMIT = 50
BEHAVIOR_LIMIT = 1000
#: Кандидат: «сильный» (предлагается как «picked X for Y?») и «слабый» (только в списке).
STRONG_SCORE = 0.78
WEAK_SCORE = 0.5
MAX_CANDIDATES = 8
#: ACL-2668: резолвер больше не отдаёт «unknown» из-за бюджета чтений; текст остаётся для его читателей
#: (creator, preflight_rules) на случай состояния «unknown».
UNKNOWN_MESSAGE = "Couldn't check all interests — press Check with Meta again"
#: ACL-2267: тёплая находка, которую Meta больше не отдаёт, а поиск точного имени не нашёл.
#: ACL-2938: версия правила, по которому записана тёплая находка (2 = решение после всех стадий, ACL-2932).
WARM_RULE_VERSION = 2
WARM_GONE_REASON = "The saved match is no longer offered by Meta; pick a candidate"
#: Строк в ответе adinterestvalid (без limit Meta отдаёт страницу по умолчанию, и хвост пакета теряется).
VALID_LIMIT = 200

#: ACL-1920. Какие поиски резолвера НЕОБЯЗАТЕЛЬНЫ: отказ Meta (код 10 «Permission Denied», 200-299)
#: пропускает этот поиск на всё задание и становится предупреждением с названием поиска. Остальные
#: (`adinterest`, `adgeolocation`, `adlocale`) обязательны: без них таргетинг не разрешить безопасно,
#: отказ остаётся ошибкой. Значение: (название для человека, что тогда не сопоставляется).
#: ACL-2499: эти поиски - запасные; ЛЮБАЯ ошибка Graph (не только отказ по правам, например код 100)
#: даёт предупреждение, а результат поиска интересов остаётся главным.
ANY_ERROR_OPTIONAL = frozenset({"targetingsearch"})
OPTIONAL_LOOKUPS = {
    "adinterestvalid": ("exact-name interest check", "interests were matched through the interest search instead"),
    "adTargetingCategory": ("behaviors lookup", "behaviors were not matched"),
    "adworkposition": ("work positions lookup", "work positions were not matched"),
    "adworkemployer": ("work employers lookup", "work employers were not matched"),
    "adeducationschool": ("education schools lookup", "education schools were not matched"),
    "adeducationmajor": ("education majors lookup", "education majors were not matched"),
    # Поиск окна Detailed targeting в Ads Manager: шире, чем /search?type=adinterest (интерес,
    # который человек находит руками, там бывает, а в adinterest - нет).
    "targetingsearch": ("ad account targeting search", "terms were matched through the interest search only"),
}
REQUIRED_LOOKUPS = ("adinterest", "adgeolocation", "adlocale")


#: ACL-2939: ключ в `_touched` для строки «подтверждённые интересы не перепроверены».
IDS_UNVERIFIED = "_ids_unverified"


def is_permission_refusal(exc: BaseException) -> bool:
    """Meta отказала по правам: код 10 или семейство 200-299 (в т.ч. 294)."""
    code = getattr(exc, "code", None)
    return isinstance(exc, GraphError) and isinstance(code, int) and (code == 10 or 200 <= code <= 299)


def name_lookup(exc: GraphError, search_type: str) -> GraphError:
    """Та же ошибка, но с типом поиска в тексте (если Graph его ещё не назвал)."""
    if f"search_type={search_type}" in str(exc) or f"lookup={search_type}" in str(exc):
        return exc
    return GraphError(f"{exc} [lookup={search_type}]", code=exc.code, subcode=exc.subcode,
                      status=exc.status, details=exc.details)


#: Meta names countries, languages and interests in the language of the Facebook profile. The library is in English,
#: so without this a Portuguese profile answers "Espanhol" for "Spanish", nothing matches and the language is dropped.
SEARCH_LOCALE = {"locale": "en_US"}


def named_search(search_type: str, fn):
    """Вызвать поиск; любая ошибка Graph поднимается с названием этого поиска."""
    try:
        return fn()
    except GraphError as exc:
        raise name_lookup(exc, search_type) from exc


_SPLIT_RE = re.compile(r"\s+or\s+|\s*/\s*|\s*;\s*|\s*,\s*", re.IGNORECASE)
_SEP_RE = re.compile(r"[\s\-_]+")
#: Meta дописывает категорию в конец имени интереса: «swing trading (investing)».
_CATEGORY_TAIL_RE = re.compile(r"\s*\([^()]*\)\s*$")

CACHE_FILE = "targeting_confirmed.json"
_STORE_LOCK = threading.RLock()


class SearchCache:
    """Короткий кэш результатов поиска Meta между Check plan (ключ: область + запрос)."""

    def __init__(self, ttl: float = SEARCH_CACHE_TTL_S, clock=None):
        import time as _time

        self.ttl, self._clock = float(ttl), clock or _time.monotonic
        self._rows: dict[tuple, tuple[float, list[dict]]] = {}
        self._lock = threading.Lock()

    def get(self, scope: str, key: tuple) -> list[dict] | None:
        with self._lock:
            hit = self._rows.get((scope, key))
            if not hit:
                return None
            if self._clock() - hit[0] > self.ttl:
                self._rows.pop((scope, key), None)
                return None
            return hit[1]

    def put(self, scope: str, key: tuple, rows: list[dict]) -> None:
        with self._lock:
            now = self._clock()
            for k in [k for k, (ts, _) in self._rows.items() if now - ts > self.ttl]:
                del self._rows[k]      # просроченное не копим: память ограничена
            self._rows[(scope, key)] = (now, rows)

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()


def norm(text: str) -> str:
    """Имя для сравнения: регистр, повторные пробелы и разделители «- _» не важны.

    «/» не разделитель: это знак разбиения «A/B», и он не равен пробелу («A/B» != «A B»).

    Символы (+ # & . и т.п.) и диакритика сохраняются: «C++» не равно «C», «año» не равно «ano».
    """
    s = unicodedata.normalize("NFC", str(text or "")).casefold()
    return _SEP_RE.sub(" ", s).strip()


def base_name(text: str) -> str:
    """norm() без хвоста «(категория)»: «Swing trading (investing)» -> «swing trading».

    Если после отбрасывания скобки ничего не осталось, имя не трогаем.
    """
    stripped = _CATEGORY_TAIL_RE.sub("", str(text or ""))
    return norm(stripped) if stripped.strip() else norm(text)


def split_term(term: str) -> list[str]:
    """«A or B», «A/B» → ["A", "B"]; одна часть — деления нет."""
    parts = [p.strip() for p in _SPLIT_RE.split(str(term or "")) if p.strip()]
    return parts if len(parts) > 1 else []


def score(term: str, name: str) -> float:
    """Близость имени к термину 0..1 (нечёткая, только для списка кандидатов)."""
    a, b = norm(term), norm(name)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a == base_name(name):
        return 0.95          # то же имя, но с категорией Meta в скобках: выше любых «по словам»
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    if ta and tb and (ta <= tb or tb <= ta):
        ratio = max(ratio, 0.8)
    return round(ratio, 3)


def split_candidate(parts: list[dict]) -> dict:
    """Разбиение как кандидат: id = id частей через «+», имя = имена через « + »."""
    picks = [{"id": p["id"], "type": p["type"], "name": p["name"]} for p in parts]
    return {"id": "+".join(p["id"] for p in picks), "type": SPLIT,
            "name": " + ".join(p["name"] for p in picks), "picks": picks, "score": 1.0}


def picks_of(entry: dict) -> list[dict]:
    if entry.get("type") == SPLIT:
        return [dict(p) for p in entry.get("picks") or []]
    return [{"id": entry["id"], "type": entry["type"], "name": entry.get("name") or ""}]


class ConfirmedStoreUnreadable(RuntimeError):
    """The confirmed-targeting file exists but could not be read (ACL-2243): its state is unknown, not empty."""


class ConfirmedStore:
    """Локальный кэш подтверждённых человеком соответствий: (тип, термин) → id + имя."""

    def __init__(self, path: str | os.PathLike | None = None):
        self._path = Path(path) if path else None

    @property
    def path(self) -> Path:
        if self._path is not None:
            return self._path
        from config import paths

        return Path(paths.get_local_config_dir()) / CACHE_FILE

    def _read(self) -> dict[str, dict]:
        # A missing file is a first run (empty store); any other failure leaves the state unknown.
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise self._unreadable() from exc
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            raise self._unreadable()
        return entries

    def _unreadable(self) -> ConfirmedStoreUnreadable:
        return ConfirmedStoreUnreadable(
            f"Confirmed targeting could not be read from {self.path}. Nothing was changed or deleted. "
            "Close other programs using that file or restore it from a backup, then try again; "
            "if the file is damaged, move it away and confirm the targeting again.")

    def _write(self, entries: dict[str, dict]) -> None:
        p = self.path
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".tgt-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": 2, "entries": entries}, fh, ensure_ascii=False, indent=2, sort_keys=True)
            os.replace(tmp, p)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @staticmethod
    def _key(type_: str, term: str) -> str:
        return f"{type_}|{norm(term)}"

    @staticmethod
    def _valid_entry(row: Any) -> bool:
        if not isinstance(row, dict) or not row.get("id"):
            return False
        if row.get("type") == SPLIT:
            return bool(row.get("picks")) and all(
                isinstance(p, dict) and p.get("id") and p.get("type") in BUCKETS for p in row["picks"])
        return row.get("type") in BUCKETS

    def get_all(self, term: str) -> list[dict]:
        """Все подтверждённые выборы термина (по одному на тип)."""
        n = norm(term)
        return [r for k, r in sorted(self._read().items())
                if self._valid_entry(r) and k == self._key(r.get("type"), n)]

    def get(self, term: str) -> dict | None:
        rows = self.get_all(term)
        return rows[0] if rows else None

    def put(self, term: str, *, id: str, type: str, name: str, picks: list[dict] | None = None) -> dict:
        if type != SPLIT and type not in BUCKETS:
            raise ValueError(f"unknown targeting type {type!r}")
        if not norm(term):
            raise ValueError("empty term")
        row: dict[str, Any] = {"term": str(term).strip(), "type": type, "name": str(name),
                               "confirmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        if type == SPLIT:
            if not picks or any(p.get("type") not in BUCKETS or not re.fullmatch(r"\d{1,30}", str(p.get("id")))
                                for p in picks):
                raise ValueError("a split needs numeric picks of known types")
            row["picks"] = [{"id": str(p["id"]), "type": p["type"], "name": str(p.get("name") or "")}
                            for p in picks]
            row["id"] = "+".join(p["id"] for p in row["picks"])
        else:
            if not re.fullmatch(r"\d{1,30}", str(id)):
                raise ValueError("targeting id must be numeric")
            row["id"] = str(id)
        with _STORE_LOCK:
            entries = self._read()
            entries[self._key(type, term)] = row
            self._write(entries)
        return row

    def remove(self, term: str) -> bool:
        """Забыть термин целиком (все типы)."""
        n = norm(term)
        with _STORE_LOCK:
            entries = self._read()
            gone = [k for k in entries if k.split("|", 1)[-1] == n]
            for k in gone:
                entries.pop(k)
            if gone:
                self._write(entries)
        return bool(gone)

    def clear(self) -> int:
        with _STORE_LOCK:
            n = len(self._read())
            if n:
                self._write({})
        return n

    def entries(self) -> list[dict]:
        return sorted((r for r in self._read().values() if self._valid_entry(r)),
                      key=lambda r: (str(r.get("term") or "").casefold(), r["type"]))


# ───────── кандидаты последнего Check plan: подтвердить можно только их ─────────
_CANDIDATES: dict[str, dict[tuple[str, str], dict]] = {}
_CAND_LOCK = threading.Lock()


def register_candidates(items: list[dict]) -> None:
    """Запомнить кандидатов, показанных в Check plan (прежние того же термина заменяются)."""
    fresh: dict[str, dict[tuple[str, str], dict]] = {}
    for item in items or []:
        for it in (item.get("bad_parts") or []) + [item]:
            # A fresh result without candidates must also revoke its old choices.
            choices = fresh.setdefault(norm(it["term"]), {})
            rows = list(it.get("candidates") or [])
            if it.get("suggested"):
                rows.append(it["suggested"])
            for c in rows:
                if c.get("id") and c.get("type"):
                    choices[(str(c["id"]), str(c["type"]))] = dict(c)
    with _CAND_LOCK:
        _CANDIDATES.update(fresh)


def candidate_for(term: str, id: str, type: str) -> dict | None:
    with _CAND_LOCK:
        return (_CANDIDATES.get(norm(term)) or {}).get((str(id), str(type)))


def forget_candidates() -> None:
    with _CAND_LOCK:
        _CANDIDATES.clear()


_OK_STATES = ("exact", "confirmed")


# ACL-2925: автоматически берётся только кандидат, равный термину после мелкой нормализации.
# Оценки сходства (SequenceMatcher) тут не работают: «Hiking»/«Biking», «Coffee»/«Toffee».
_CORP_WORDS = ("l.p.", "lp", "inc", "inc.", "llc", "ltd", "co.", "corp", "corporation")
_DOMAIN_SUFFIXES = (".com", ".net", ".org")
#: Символы, которые несут смысл (C++, C#, AT&T, .NET), не вычёркиваются; остальная пунктуация и пробелы - да.
_KEEP_CHARS = "+#&.@"


def match_key(text: str, *, candidate: bool = False) -> str:
    """Форма имени для сравнения «равно после нормализации»; пусто - сравнивать нечего.

    Корпоративный/доменный хвост снимается ТОЛЬКО у кандидата (`candidate=True`), у термина - никогда:
    «The Co.» не должно совпасть с «The». Множественное число не трогаем вовсе.
    """
    n = norm(text)
    if not n:
        return ""
    changed = candidate
    while changed:                          # короткий фиксированный список хвостов
        changed = False
        for suf in _DOMAIN_SUFFIXES:
            if n.endswith(suf) and len(n) > len(suf):
                n, changed = n[: -len(suf)].strip(), True
        words = n.split(" ")
        if len(words) > 1 and words[-1] in _CORP_WORDS:
            n, changed = " ".join(words[:-1]), True
    return "".join(ch for ch in n if ch.isalnum() or ch in _KEEP_CHARS) or n


class TermResolver:
    """Ищет термины библиотеки в Meta. Кэш на задание; только чтения."""

    def __init__(self, client: Any, store: ConfirmedStore | None = None, *,
                 cache: SearchCache | None = None, scope: str = "", facts: Any = None, act: str = ""):
        self.client = client
        #: Кабинет «act_<digits>» для поиска act_X/targetingsearch; пусто - этот поиск не делается.
        self.act = act if re.fullmatch(r"act_[0-9]{1,32}", act or "") else ""
        self.store = store if store is not None else ConfirmedStore()
        #: ACL-2267: долгий кэш точных находок (term -> picks), см. facts_cache; по умолчанию - кэш машины.
        if facts is None:
            from src.fb_api import facts_cache

            facts = facts_cache.default()
        self._facts = facts
        #: Ключи долгого кэша, которых коснулся этот резолвер: сбрасываются при отказе Meta по таргетингу.
        self.touched_keys: set[str] = set()
        #: id интересов, о которых Meta ответила полным пакетом (valid или нет).
        self._ids_asked: set[str] = set()
        #: id, ответ о которых пришёл обрезанным: в этом задании не переспрашиваются и не считаются отвергнутыми.
        self._ids_cut: set[str] = set()
        #: Последний пакет adinterestvalid пришёл не целиком (ставит `_get_all`).
        self.valid_cut = False
        #: id тёплых интересов (из долгого кэша) и подтверждённых человеком - их судьба при отказе разная.
        self._warm_ids: set[str] = set()
        self._confirmed_ids: set[str] = set()
        #: Нормы терминов, чья тёплая запись удалена в этом задании (для причины в Check plan).
        self._warm_dropped: set[str] = set()
        #: Счётчики для телеметрии (без имён терминов).
        self.facts_stats = {"warm_hits": 0, "warm_saved": 0, "warm_dropped": 0, "warm_dropped_unattributed": 0}
        self._shared, self._scope = cache, scope
        #: Чтений Graph за задание (каждая страница): счётчик для телеметрии и тестов, не потолок.
        self.reads = 0
        self._results: dict[str, dict] = {}
        self._valid: dict[str, dict] = {}
        self._valid_asked: set[str] = set()
        self._valid_ids: set[str] = set()
        self._ids_checked = False
        self._behaviors: list[dict] | None = None
        self._query_cache: dict[tuple, list[dict]] = {}
        #: ACL-1920: необязательные поиски, в которых Meta отказала (тип -> текст), без повторов.
        self.refused: dict[str, str] = {}
        #: ACL-2499: из них те, где была не отказ по правам, а иная ошибка (текст предупреждения другой).
        self._failed: set[str] = set()
        self._ids_unverified = False
        #: Interest ids Meta rejected as `Invalid id` (their cache entries are dropped).
        self._bad_ids: set[str] = set()
        #: ACL-2925: info lines of the automatic decisions ("Used 'X' for 'Y'", "Removed 'Y': ..."), no repeats.
        self.notes: list[str] = []
        #: ACL-2939: отказы (ключи `refused` и IDS_UNVERIFIED), которых коснулась ТЕКУЩАЯ кампания; `reset_notes` обнуляет.
        self._touched: set[str] = set()
        #: ACL-2939: что коснулось за один `resolve` - уходит в результат термина и повторяется при его переиспользовании.
        self._collect: set[str] = set()

    def _touch(self, key: str) -> None:
        self._touched.add(key)
        self._collect.add(key)

    # -- необязательный поиск: отказ по правам пропускает его, а не роняет весь план
    def _lookup(self, search_type: str, params: dict, pages: int, *, path: str = "/search") -> list[dict]:
        if search_type in self.refused:
            self._touch(search_type)
            return []                      # уже отказано в этом задании: повторов нет
        optional = search_type in OPTIONAL_LOOKUPS
        before = getattr(self.client, "calls", None)
        try:
            return self._get_all(params, pages, path=path)
        except GraphError as exc:
            soft = optional and (is_permission_refusal(exc) or search_type in ANY_ERROR_OPTIONAL)
            if not soft:
                raise name_lookup(exc, search_type) from exc
            refusal = is_permission_refusal(exc)
        # Отказанный запрос тоже был чтением: он остаётся в счётчике.
        after = getattr(self.client, "calls", None)
        self.reads += max(1, after - before) if isinstance(before, int) and isinstance(after, int) else 1
        label, effect = OPTIONAL_LOOKUPS[search_type]
        if refusal:
            self.refused[search_type] = f"Meta refused the {label} ({search_type}) on this account; {effect}."
        else:
            # Текст ошибки не берём: в нём могут быть id и токены.
            self.refused[search_type] = f"The {label} ({search_type}) failed on this account; {effect}."
            self._failed.add(search_type)
        self._touch(search_type)
        return []

    def warnings(self) -> list[str]:
        """Предупреждения Check plan: какой именно поиск Meta отказала (английский текст)."""
        # ACL-2939: только отказы, которых коснулась текущая кампания (свои и повторённые из кэша терминов).
        out = [v for k, v in self.refused.items() if k in self._touched]
        if self._ids_unverified and IDS_UNVERIFIED in self._touched:
            out.append("Confirmed interest picks were not re-checked against Meta "
                       "(the exact-name interest check was refused).")
        return out

    def _blind_spots(self) -> str:
        """Отказанные поиски, где термин мог бы найтись (adinterestvalid не в счёт: его дублирует adinterest)."""
        gone = [OPTIONAL_LOOKUPS[t][0] for t in self.refused if t != "adinterestvalid"]
        if not gone:
            return ""
        verb = "failed" if all(t in self._failed for t in self.refused if t != "adinterestvalid") else "refused"
        lead = "Meta refused the " if verb == "refused" else "The "
        tail = " on this account" if verb == "refused" else " failed on this account"
        return (lead + " and the ".join(gone) + tail + ", so the term could not be "
                "checked there; fix the term or confirm a candidate")

    # -- чтение с кэшем; потолка чтений нет (ACL-2668 #36), паузу между вызовами держит клиент
    def _get_all(self, params: dict, pages: int, *, path: str = "/search") -> list[dict]:
        key = (tuple(sorted((k, json.dumps(v, sort_keys=True)) for k, v in params.items())), pages)
        if path != "/search":
            key = (path,) + key      # прежние ключи /search не меняются (общий кэш Check plan)
        if key in self._query_cache:
            return self._query_cache[key]
        if self._shared is not None:
            warm = self._shared.get(self._scope, key)
            if warm is not None:     # результат недавнего Check plan: ни одного чтения
                self._query_cache[key] = warm
                return warm
        cl = self.client
        used = getattr(cl, "calls", None)
        before = used if isinstance(used, int) else None
        cut_before = len(getattr(cl, "truncated", None) or [])
        rows = cl.get_all(path, {**params, **SEARCH_LOCALE}, max_pages=pages)
        after = getattr(cl, "calls", None)
        # Настоящие чтения: разница счётчика клиента (по странице на GET); без счётчика - как минимум одно.
        spent = (after - before) if before is not None and isinstance(after, int) else 1
        self.reads += max(1, spent)
        if params.get("type") == "adinterestvalid" and len(getattr(cl, "truncated", None) or []) > cut_before:
            # ACL-2267: неполный ответ пакета не кэшируется - при повторе обрезка была бы уже не видна,
            # и отсутствующий в нём id сочли бы отвергнутым.
            self.valid_cut = True
            return rows
        self._query_cache[key] = rows
        if self._shared is not None:
            self._shared.put(self._scope, key, rows)
        return rows

    # -- пакет adinterestvalid: имена + перепроверка id подтверждённых и тёплых интересов
    def _ask_valid(self, names: list[str], ids: list[str] | None = None) -> None:
        todo = [n for n in dict.fromkeys(names) if norm(n) not in self._valid_asked]
        ids = [i for i in dict.fromkeys(ids or [])
               if i not in self._valid_ids and i not in self._ids_asked and i not in self._bad_ids
               and i not in self._ids_cut]
        if "adinterestvalid" in self.refused:
            # Предупреждение - только о выборе человека; тёплые термины проверит поиск adinterest.
            self._ids_unverified = self._ids_unverified or any(i in self._confirmed_ids for i in ids)
            if any(i in self._confirmed_ids for i in ids):
                self._touch(IDS_UNVERIFIED)
            return
        if not todo and not ids:
            return
        params: dict[str, Any] = {"type": "adinterestvalid", "limit": VALID_LIMIT}
        if todo:
            params["interest_list"] = todo
        if ids:
            params["interest_fbid_list"] = ids
        self.valid_cut = False
        try:
            rows = self._lookup("adinterestvalid", params, 1)
        except GraphError as exc:
            bad = self._rejected_ids(exc, ids)
            if not bad:
                # ACL-2267: GraphError вычищает длинные числа, и настоящий id в тексте не виден. Если в пакете
                # были тёплые id (наша автоматическая находка, не выбор человека), убираем их все и
                # спрашиваем без них; остался отказ - он про выбор человека, и проверка падает, как раньше.
                warm = [i for i in ids if i in self._warm_ids and i not in self._confirmed_ids]
                if "invalid id" not in str(exc).casefold() or not warm:
                    raise
                self.facts_stats["warm_dropped_unattributed"] += len(warm)
                bad = set(warm)
            # A cached interest id that Meta calls "Invalid id" is dropped from both caches so the term is
            # searched again, not failing the plan check.
            self._drop_cached_ids(bad)
            self._bad_ids.update(bad)
            self._ask_valid(names, [i for i in ids if i not in bad])
            return
        if "adinterestvalid" in self.refused:
            self._ids_unverified = any(i in self._confirmed_ids for i in ids)  # поиск adinterest найдёт имена сам
            if self._ids_unverified:
                self._touch(IDS_UNVERIFIED)
            return
        # Обрезанный ответ (есть следующая страница или полная страница строк): отсутствие id в нём ничего
        # не значит, такие id не считаются спрошенными и не объявляются устаревшими.
        cut = self.valid_cut or len(rows) >= VALID_LIMIT
        for n in todo:
            self._valid_asked.add(norm(n))
        if ids and cut:
            self._ids_cut.update(ids)
        elif ids:
            self._ids_checked = True
            self._ids_asked.update(ids)
        for r in rows:
            if r.get("valid") is not False and r.get("id"):
                self._valid_ids.add(str(r["id"]))
                nm = str(r.get("name") or "")
                if nm:
                    self._valid[norm(nm)] = {"id": str(r["id"]), "type": "interests", "name": nm}

    @staticmethod
    def _rejected_ids(exc: Exception, asked: list[str]) -> set[str]:
        """Asked ids that Meta itself named in an `Invalid id` answer; none named means none dropped."""
        # GraphError scrubs digit runs of 8+ from its text (telemetry.scrub), so only ids short enough to
        # survive the scrub (never-real ones like 61) are recognised here; see _ask_valid for long ones.
        text = str(exc)
        if "invalid id" not in text.casefold():
            return set()
        named = set(re.findall(r"(?i)invalid id[:\s#]*([0-9]+)", text)) & set(asked)
        return named

    def _drop_cached_ids(self, bad: set[str]) -> None:
        """Единственная точка удаления отвергнутых id: и выбор человека, и долгий кэш (ACL-2258 + ACL-2267)."""
        # store.remove(term) forgets the term with all its confirmed choice kinds (interest, behavior, ...).
        for e in self.store.entries():
            if any(p["type"] == "interests" and str(p["id"]) in bad for p in picks_of(e)):
                self.store.remove(str(e.get("term") or ""))
        self._note_warm_dropped(self._facts.drop_interest_ids(bad))

    def _note_warm_dropped(self, keys) -> None:
        for k in keys or []:
            self._warm_dropped.add(k.split("|", 2)[-1])
            self.touched_keys.discard(k)
            self.facts_stats["warm_dropped"] += 1

    def _cached_interest_ids(self, terms: list[str]) -> list[str]:
        ids: list[str] = []
        for t in terms:
            for e in self.store.get_all(t):
                ids += [p["id"] for p in picks_of(e) if p["type"] == "interests" and p["id"] not in self._bad_ids]
        self._confirmed_ids.update(ids)
        return ids

    # -- долгий кэш точных находок (ACL-2267)
    def _warm_key(self, term: str) -> str:
        return self._facts.term_key("term", norm(term))

    def _warm_hit(self, term: str) -> list[dict] | None:
        """Точная находка из долгого кэша (или None). Битая или неправдоподобная запись = промах."""
        value = self._facts.get_term(self._warm_key(term))
        picks = value.get("picks") if isinstance(value, dict) else None
        if not isinstance(picks, list) or not picks or not all(plausible_pick(p, BUCKETS) for p in picks):
            return None
        if self._warm_legacy(term, value, picks):
            # ACL-2938: запись выбрана по старому правилу первой стадии («apple» -> «Apple (fruit)»):
            # убираем и ищем заново по текущему правилу (ACL-2932); подтверждённые термины не затрагиваются.
            self._facts.drop_terms([self._warm_key(term)])
            return None
        self.touched_keys.add(self._warm_key(term))
        return [{"id": str(p["id"]), "type": p["type"], "name": str(p.get("name") or "")} for p in picks]

    @staticmethod
    def _warm_legacy(term: str, value: dict, picks: list[dict]) -> bool:
        """Запись без метки правила, чьё имя не равно термину (хвост «(категория)» и т.п.), перепроверяется."""
        if value.get("rule", 0) >= WARM_RULE_VERSION:
            return False
        return any(norm(str(p.get("name") or "")) != norm(term) for p in picks)

    @staticmethod
    def _interest_ids(picks: list[dict] | None) -> list[str]:
        return [p["id"] for p in picks or [] if p.get("type") == "interests"]

    def _warm_interest_ids(self, terms: list[str]) -> list[str]:
        """id интересов из долгого кэша: их проверяет тот же пакет adinterestvalid (без лишнего вызова)."""
        ids: list[str] = []
        for t in terms:
            ids += [i for i in self._interest_ids(self._warm_hit(t)) if i not in self._bad_ids]
        self._warm_ids.update(ids)
        return ids

    def _warm_put(self, term: str, picks: list[dict]) -> None:
        if not picks or not all(plausible_pick(p, BUCKETS) for p in picks):
            return
        self._facts.put_term(self._warm_key(term), {"rule": WARM_RULE_VERSION, "picks": [
            {"id": str(p["id"]), "type": p["type"], "name": str(p.get("name") or "")} for p in picks]})
        self.touched_keys.add(self._warm_key(term))
        self.facts_stats["warm_saved"] += 1

    def _warm_verified(self, term: str, warm: list[dict]) -> bool:
        """Интересы тёплой находки подтвердила Meta (adinterestvalid). Отвергла - запись удаляется, идёт поиск."""
        ids = self._interest_ids(warm)
        if not ids:
            return True       # поведения, должности и пр.: доверяем до срока или отказа Meta (решение D1)
        if not any(i in self._bad_ids for i in ids):
            self._ask_valid([], ids)     # обычно ответ уже получен prefetch-пакетом: вызова нет
            if all(i in self._valid_ids for i in ids):
                return True
        if all(i in self._ids_asked or i in self._bad_ids for i in ids):
            key = self._warm_key(term)
            self._facts.drop_terms([key])    # Meta интерес не отдала: кэш недостоверен
            self._note_warm_dropped([key])
        return False     # не проверено (отказ, обрезанный ответ): ищем как обычно, запись не трогаем

    def prefetch(self, terms: list[str]) -> None:
        """Один пакетный adinterestvalid на все термины, их части и id подтверждённых и тёплых интересов."""
        pending = [t for t in terms if norm(t) not in self._results]
        todo = [t for t in pending if self._warm_hit(t) is None]
        every = todo + [p for t in todo for p in split_term(t)]
        # id подтверждённых и тёплых интересов проверяются в том же пакете, что и имена; термин,
        # который и подтверждён, и в кэше, попадает сюда по обоим признакам.
        id_terms = pending + [p for t in pending for p in split_term(t)]
        self._ask_valid(every, self._cached_interest_ids(id_terms) + self._warm_interest_ids(id_terms))

    @staticmethod
    def _row(r: dict, bucket: str) -> dict | None:
        if not r.get("id") or not r.get("name") or r.get("valid") is False:
            return None
        return {"id": str(r["id"]), "type": bucket, "name": str(r["name"])}

    def _stages(self, term: str):
        """Ленивый перебор групп строк (bucket, rows) в порядке резолва."""
        # adinterest обязателен: отказ Meta здесь остаётся ошибкой (с названием поиска).
        yield "interests", self._lookup("adinterest", {"type": "adinterest", "q": term, "limit": SEARCH_LIMIT},
                                        SEARCH_PAGES)
        if self.act:
            # Тот же поиск, что в окне Detailed targeting Ads Manager; строки несут свой type.
            found = self._lookup("targetingsearch", {"q": term, "limit": SEARCH_LIMIT}, 1,
                                 path=f"/{self.act}/targetingsearch")
            for bucket in ("interests", "behaviors"):
                rows = [r for r in found if r.get("type") == bucket]
                if rows:
                    yield bucket, rows
        if self._behaviors is not None and "adTargetingCategory" in self.refused:
            self._touch("adTargetingCategory")      # ACL-2939: список поведений из кэша задания, отказ тот же
        if self._behaviors is None:
            # Общий список поведений: на задание один раз.
            self._behaviors = self._lookup(
                "adTargetingCategory", {"type": "adTargetingCategory", "class": "behaviors", "limit": BEHAVIOR_LIMIT},
                BEHAVIOR_PAGES)
        yield "behaviors", self._behaviors
        for bucket, typ in WORK_SEARCHES + EDU_SEARCHES:
            yield bucket, self._lookup(typ, {"type": typ, "q": term, "limit": SEARCH_LIMIT}, 1)

    def _find(self, term: str) -> dict:
        """Одна строка целиком: подтверждённый -> точный -> кандидаты."""
        key = norm(term)
        stale = ""
        saved = self.store.get_all(term)
        if saved:
            ok = [e for e in saved if not self._stale(e)]
            if ok:
                return {"term": term, "state": "confirmed", "candidates": [], "reason": "",
                        "picks": [p for e in ok for p in picks_of(e)]}
            stale = "the confirmed pick is no longer returned by Meta; confirm it again"
        warm = self._warm_hit(term)
        if warm and self._warm_verified(term, warm):
            # точная находка прошлых прогонов; её интересы сверены с Meta пакетом adinterestvalid
            self.facts_stats["warm_hits"] += 1
            return {"term": term, "state": "exact", "picks": warm, "candidates": [], "reason": ""}
        if not stale and key in self._warm_dropped:
            stale = WARM_GONE_REASON
        cands: dict[tuple, dict] = {}
        self._ask_valid([term])
        hit = self._valid.get(key)
        if hit:
            self._warm_put(term, [hit])
            return {"term": term, "state": "exact", "picks": [hit], "candidates": [], "reason": ""}

        # ACL-2932: «Имя (категория)» и «Имя Inc.» собираются по ВСЕМ группам и решаются один раз после
        # цикла: ранний выход по хвосту в одной группе молча брал бы «(fruit)», не дойдя до «Apple Inc.».
        tail_hits: dict[tuple, dict] = {}     # имя совпало, но с «(категорией)»: (type, id) -> строка
        same_hits: dict[tuple, dict] = {}     # равны термину после match_key (корп./доменный хвост)
        tk = match_key(term)
        for bucket, rows in self._stages(term):
            for r in rows:
                c = self._row(r, bucket)
                if not c:
                    continue
                if norm(c["name"]) == key:
                    self._warm_put(term, [c])
                    return {"term": term, "state": "exact", "picks": [c], "candidates": [], "reason": ""}
                ident = (c["type"], c["id"])
                sc = score(term, c["name"])
                if base_name(c["name"]) == key:
                    tail_hits.setdefault(ident, c)
                    cands.setdefault(ident, {**c, "score": sc})
                elif c["type"] != "behaviors" and tk and tk == match_key(c["name"], candidate=True):
                    same_hits.setdefault(ident, c)
                    cands.setdefault(ident, {**c, "score": sc})
                elif sc >= WEAK_SCORE:
                    cands.setdefault(ident, {**c, "score": sc})
        if len(tail_hits) == 1 and not same_hits:
            # Единственный интерес с таким именем и категорией в скобках - это он и есть.
            # Два и больше или ещё «Apple Inc.» - смыслов несколько, решает человек, не мы (settle).
            (c,) = tail_hits.values()
            self._warm_put(term, [c])
            return {"term": term, "state": "exact", "picks": [c], "candidates": [], "reason": ""}
        # ACL-2932: «прошедшие» (хвост «(категория)» и равные после match_key) определяются ЗДЕСЬ по полному
        # набору всех групп и несутся в результате; обрезка до MAX_CANDIDATES их не меняет.
        passing = list({**tail_hits, **same_hits}.values())
        order = lambda c: (-c["score"], c["type"], c["name"])  # noqa: E731
        keep = sorted((cands[(c["type"], c["id"])] for c in passing), key=order)
        rest = sorted((c for k, c in cands.items() if k not in {(p["type"], p["id"]) for p in passing}), key=order)
        ranked = sorted((keep + rest)[:max(MAX_CANDIDATES, len(keep))], key=order)
        # ACL-2473: пометку об отказанных поисках даём только термину без кандидатов; при кандидатах
        # причина простая (нет точного совпадения, выберите один), аккаунт тут ни при чём.
        blind = "" if ranked else self._blind_spots()
        reason = "; ".join(x for x in (stale, blind) if x)
        return {"term": term, "state": "unresolved", "picks": [], "candidates": ranked, "reason": reason,
                "passing": [{**cands[(c["type"], c["id"])]} for c in passing]}

    def _stale(self, entry: dict) -> bool:
        """Интерес из кэша, которого Meta больше не отдаёт (проверено пакетом). Иные типы - доверяем."""
        if not self._ids_checked:
            return False
        # Нет в ответе пакета только то, о чём Meta спросили полным ответом; не спрошенное доверяем как раньше.
        return any(p["type"] == "interests" and p["id"] in self._ids_asked and p["id"] not in self._valid_ids
                   for p in picks_of(entry))

    def resolve(self, term: str) -> dict:
        """Результат по термину: state exact|confirmed|pending|unresolved."""
        key = norm(term)
        if key in self._results:
            cached = self._results[key]
            self._touched.update(cached.get("refusals") or ())      # ACL-2939: отказ повторяется и тут
            return cached
        self._collect = set()
        res = self._find(term)
        parts = split_term(term)
        if res["state"] == "unresolved" and parts:
            subs = [self._find(p) if norm(p) != key else res for p in parts]
            if all(s["state"] in _OK_STATES for s in subs):
                # Разбиение - другой таргетинг (OR): предлагаем кандидатом, ждём подтверждения.
                cand = split_candidate([p for s in subs for p in s["picks"]])
                res = {"term": term, "state": "pending", "picks": [], "candidates": [cand],
                       "suggested": cand, "reason": "", "split": True, "parts": subs}
            else:
                bad = [self._classify(s) for s in subs if s["state"] not in _OK_STATES]
                res = {**self._classify(res), "parts": [self._classify(s) for s in subs], "bad_parts": bad}
        res = self._classify(res)
        self._attach_prefetch_refusals(term, res)
        res["refusals"] = sorted(self._collect)
        self._results[key] = res
        return res

    def _attach_prefetch_refusals(self, term: str, res: dict) -> None:
        """ACL-2939: пакет adinterestvalid идёт в `prefetch` до `resolve`, поэтому его отказ привязываем к термину здесь.

        Точное имя находит и поиск adinterest, так что отказ важен термину без точного итога; строка
        «подтверждённые интересы не перепроверены» - термину с подтверждённым интересом.
        """
        if "adinterestvalid" in self.refused and res["state"] not in _OK_STATES:
            self._touch("adinterestvalid")
        if self._ids_unverified:
            ids = self._cached_interest_ids([term] + split_term(term))
            if any(i in self._confirmed_ids for i in ids):
                self._touch(IDS_UNVERIFIED)

    @staticmethod
    def _classify(res: dict) -> dict:
        """unresolved с сильным кандидатом -> pending («picked X for Y?»)."""
        if res["state"] != "unresolved":
            return res
        best = res["candidates"][0] if res["candidates"] else None
        if best and best["score"] >= STRONG_SCORE:
            return {**res, "state": "pending", "suggested": best}
        return res

    # -- ACL-2925: система сама решает близкие совпадения и ненайденные термины
    def _note(self, line: str) -> None:
        if line not in self.notes:
            self.notes.append(line)

    def reset_notes(self) -> None:
        """ACL-2932: новая кампания - заметки начинаются заново (резолвер общий на аккаунт)."""
        self.notes = []
        self._touched = set()       # ACL-2939: отказы Meta, как и заметки, принадлежат одной кампании

    @staticmethod
    def _unambiguous(res: dict) -> tuple[dict | None, str]:
        """Кандидат, которого можно взять без человека, либо (None, текст для заметки).

        Берём только кандидата, равного термину после нормализации (`match_key`), и только одного
        (разные id - неоднозначно). Поведения не берём. Сходство по буквам не решает ничего.
        """
        if res.get("split") and res.get("suggested"):
            return res["suggested"], ""
        cands = [c for c in res.get("candidates") or []]
        if "passing" in res:
            # ACL-2932: решение принято в `_find` по полному набору; из обрезанного списка не выводим заново.
            passing = {(c["type"], c["id"]): c for c in res["passing"]}
        else:
            term_key, key = match_key(res["term"]), norm(res["term"])
            passing = {}
            for c in cands:
                if c["type"] == "behaviors" or not term_key:
                    continue
                if term_key == match_key(c["name"], candidate=True) or base_name(c["name"]) == key:
                    passing.setdefault((c["type"], c["id"]), c)
        if len(passing) == 1:
            return next(iter(passing.values())), ""
        if len(passing) > 1:
            return None, "several possible matches (" + ", ".join(c["name"] for c in list(passing.values())[:3]) + ")"
        if cands:
            return None, ("Meta has no match on this account (Meta offered: "
                          + ", ".join(f"{c['name']} [{c['type']}]" for c in cands[:3]) + ")")
        return None, ""

    def _remember(self, term: str, cand: dict) -> None:
        """Запомнить как кнопка Confirm; сбой записи задание не роняет (пик всё равно берём)."""
        try:
            self.store.put(term, id=cand["id"], type=cand["type"], name=cand["name"], picks=cand.get("picks"))
        except (OSError, ValueError):
            pass

    def settle(self, res: dict) -> list[dict]:
        """Итог по термину без участия человека: пики для запроса или [] (термин снят только из запроса).

        exact/confirmed - как есть; pending с однозначным кандидатом - берём и запоминаем в ConfirmedStore;
        иначе (нет кандидатов, неоднозначно, чужой вид, отказ Meta) термин убирается из запроса, ничего не
        запоминается; библиотека и черновик целы. Части «A or B» запоминаются только если принято всё целиком.
        """
        if res["state"] in _OK_STATES:
            return res["picks"]
        if "settled" in res:
            # ACL-2932: заметки у каждой кампании свои; решение из кэша повторяет свою заметку заново.
            for line in res.get("notes") or []:
                self._note(line)
            return res["settled"]
        term = res["term"]
        picks: list[dict] | None = None
        why = ""
        chosen: list[tuple[str, dict]] = []     # (термин, кандидат) к запоминанию
        bad = res.get("bad_parts")
        if bad:
            got: list[dict] | None = []
            for sub in res["parts"]:
                if sub["state"] in _OK_STATES:
                    got += sub["picks"]
                    continue
                cand, why = self._unambiguous(sub)
                if cand is None:
                    got = None
                    break
                chosen.append((sub["term"], cand))
                got += picks_of(cand)
            picks = got
        elif res["state"] in ("pending", "unresolved"):
            cand, why = self._unambiguous(res)
            if cand is not None:
                chosen.append((term, cand))
                picks = picks_of(cand)
        lines: list[str] = []
        if picks is None:
            lines.append(f"Removed '{term}': " + (why or "Meta has no match on this account"))
            picks = []
        else:
            for t, cand in chosen:
                self._remember(t, cand)
                lines.append(f"Used '{cand['name']}' for '{t}'")
        for line in lines:
            self._note(line)
        res["notes"] = lines
        res["settled"] = picks
        return picks

    # -- отчёт для Check plan
    def report(self) -> list[dict]:
        """Все термины задания: как найдены, кандидаты, что ждёт подтверждения."""
        out = []
        for r in self._results.values():
            if "settled" in r:      # ACL-2925: решено системой, человеку подтверждать нечего
                continue
            item = {k: r[k] for k in ("term", "state", "picks", "candidates", "reason", "suggested", "split")
                    if k in r}
            if r.get("bad_parts"):
                item["bad_parts"] = [{k: p[k] for k in ("term", "state", "candidates", "reason", "suggested")
                                      if k in p} for p in r["bad_parts"]]
            out.append(item)
        return out

    def needs_attention(self) -> list[dict]:
        """Термины/части, которые нельзя использовать без человека."""
        out: list[dict] = []
        for r in self._results.values():
            if r["state"] in _OK_STATES:
                continue
            out += r.get("bad_parts") or [r]
        return out
