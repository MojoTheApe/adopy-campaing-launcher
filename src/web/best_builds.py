"""ACL-3534: лучшие билды страны для страницы: чтение, форма карточки и ответ. Сам расчёт - `best_builds` анализа.

Кампании всех людей приходят одним ограниченным чтением хаба (`GET /v1/build-history`), статистика берётся только та,
что уже в памяти, поэтому открытие страницы не запускает ни сборку отчёта, ни запрос на билд, ни вызов Meta. Хаб
молчит или старый - последняя сохранённая копия и записи этой машины, которые хаб ещё не принял, с `incomplete`.
Сборки сохранённой записи (`from_record`) и старой кампании из `publish.spec` (`from_spec`) дают один вид - `Launch`.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import threading
import time
from concurrent.futures import Future, TimeoutError as NotYet
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from src.analysis_agent import best_builds as bb
from src.analysis_agent.country_names import COUNTRY_CODES, link_country_key

log = logging.getLogger(__name__)

HISTORY_START = date(2026, 10, 30)   # раньше состав публикаций не писался; объём ответа ограничивает хаб
HASH_BYTES = 200_000_000             # столько файлов библиотеки сверяется по содержимому за одно открытие списка
FRESH_S = 600.0
RETRY_S = 60.0
DRIVE_WAIT_S = 6.0                   # столько всего ждём личный Google Drive за одно чтение
_FOLDER = "best_builds"
SIGN_IN = "Sign in again to see the best builds."

_lock = threading.Lock()
#: (человек, страна) -> (когда прочитано, срок, данные, incomplete)
_memory: dict[tuple[str, str], tuple[float, float, dict, bool]] = {}


# -- имена --------------------------------------------------------------------

_DATE_WITH_YEAR = r"(?:^|(?<=[\s_|\-+]))(?:\d{1,2}-)?(?:0?[1-9]|[12]\d|3[01])\.(?:0?[1-9]|1[0-2])\.(?:\d{4}|\d{2})(?=$|[\s_|\-])"
_DATE_SHORT = r"(?<=_)(?:0?[1-9]|[12]\d|3[01])\.(?:0[1-9]|1[0-2])(?=$|[\s_|\-])"
_DATES = re.compile(f"{_DATE_WITH_YEAR}|{_DATE_SHORT}")


def dateless(name: Any) -> str:
    """Имя без даты и «copy N», в том числе с датой вида 5.11.2026."""
    from src.web.build_records import base_name

    name = str(name or "").strip()
    out = base_name(name)
    cut = _DATES.sub("", out)
    if cut == out:
        return out
    return re.sub(r"([\s_|\-])[\s_|\-]*(?=[\s_|\-])", "", cut).strip(" _-|") or out


def _label(ad_name: str, kind: str) -> str:
    """Креатив в имени объявления: «2175 1 - Text6» -> «2175 1» (так его пишет `AdDraft.ad_name`)."""
    half = bb.norm(str(ad_name or "").split(" - ", 1)[0]).casefold()
    return f"{half}|{kind}" if half else ""


def _file_name(path: Any) -> str:
    return re.split(r"[\\/]", str(path or "").rstrip("\\/ "))[-1].strip()


# -- один вид из двух источников ------------------------------------------------

def _dicts(value: Any) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _texts(value: Any) -> list[str]:
    return [str(v) for v in value if v not in (None, "")] if isinstance(value, list) else []


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _all(value: Any) -> str:
    text = str(value or "").strip().casefold()
    return "" if text == "all" else text


def _number(value: Any) -> str:
    return re.sub(r"\.0+$", "", str(value if value is not None else "").strip())


def _groups_of(s: dict) -> list[list[str]]:
    groups = s.get("interest_groups")
    return [g for g in (_texts(g) for g in groups) if g] if isinstance(groups, list) else []


def _languages(s: dict, campaign: str = "") -> list[str]:
    out = [str(s.get("language") or campaign or "").strip(), *(x.strip() for x in _texts(s.get("languages")))]
    return list(dict.fromkeys(x for x in out if x))


def _audience(s: dict, language: str = "", unknown: bool = False) -> tuple:
    """`unknown`: язык набора не записан - такая аудитория не равна ни одной с известным языком."""
    languages = frozenset(x.casefold() for x in _languages(s, language))
    return (frozenset(frozenset(bb.norm(x).casefold() for x in g) for g in _groups_of(s)),
            _number(s.get("age_min")), _number(s.get("age_max")), _all(s.get("gender")), _all(s.get("os")),
            _number(s.get("os_min")), _all(s.get("device")),
            ("unknown", languages) if unknown else languages)


def _launch(*, campaign_id: Any, account: Any, person: Any, published: Any, name: Any, adsets: list[bb.AdSet],
            assets: tuple, restored: bool, data: dict, first: Any = None, collected: bool = False) -> bb.Launch | None:
    day = _day(published)
    if not str(campaign_id or "").isdigit() or day is None or not any(s.ads for s in adsets):
        return None
    return bb.Launch(campaign_id=str(campaign_id), account=str(account or ""), person=bb.norm(str(person or "").split("@")[0]), published=day,
                     name=str(name or ""), adsets=adsets, assets=tuple(str(a or "") for a in assets), restored=restored,
                     data=data, first=_day(first), collected=collected)


def from_record(person: str, record: dict, first: Any = None) -> bb.Launch | None:
    campaign = record.get("campaign") if isinstance(record.get("campaign"), dict) else {}
    form = record.get("form") if isinstance(record.get("form"), dict) else {}
    fields = form.get("fields") if isinstance(form.get("fields"), dict) else {}
    collected = record.get("source") == "meta"          # ACL-3559
    adsets = []
    for s in _dicts(record.get("ad_sets")):
        ads = [bb.Ad(str(a.get("name") or ""), md5=str(a.get("file_md5") or "").lower(),
                     # ACL-3559: of a collected ad only the content hash says which file it is.
                     file="" if collected else _file_name(a.get("file") or a.get("file_ref")).casefold(),
                     # A hand-made ad name ("Ad 1") says nothing about which file it shows.
                     label="" if collected else _label(a.get("name"), a.get("kind")), data=a) for a in _dicts(s.get("ads"))]
        adsets.append(bb.AdSet(str(s.get("name") or ""), _audience(s), ads, s))
    return _launch(campaign_id=campaign.get("id"), account=record.get("account_name"), person=person,
                   published=record.get("published_at"), name=campaign.get("name"), adsets=adsets,
                   assets=(fields.get("asset"), record.get("asset")), restored=False, data=record, first=first,
                   collected=collected)


def from_spec(row: dict) -> bb.Launch | None:
    """Кампания до ACL-3532: план и файлы из событий. Набор объявления известен, когда он один или в каждом по одному."""
    from src.fb_api.creator import copy_name, name_copy_number

    spec = row.get("spec") if isinstance(row.get("spec"), dict) else {}
    media = row.get("media") if isinstance(row.get("media"), dict) else {}
    planned, final = str(spec.get("campaign_name") or ""), str(row.get("name") or "")
    n = name_copy_number(final, planned)
    clear = bool(final) and (n > 0 or final == planned)
    sets, ads = _dicts(spec.get("adsets")), _dicts(spec.get("ads"))
    # Событие хранит язык кампании, он же - первого набора; свой язык второго и следующих в нём не записан.
    language = str(spec.get("language") or "")
    adsets = [bb.AdSet(copy_name(str(s.get("name") or ""), n) if clear else "", _audience(s, language, unknown=k > 0),
                       [], {**s, "language": "" if k else language, "language_unknown": k > 0}) for k, s in enumerate(sets)]
    placed = len(sets) == 1 or len(ads) == len(sets)
    for i, a in enumerate(ads):
        known = media.get(str(a.get("index"))) if isinstance(media.get(str(a.get("index"))), dict) else {}
        ad = bb.Ad(str(a.get("name") or ""), md5=str(known.get("file_md5") or "").lower(),
                   label=_label(a.get("name"), a.get("kind")), data=a, placed=placed)
        if adsets:
            adsets[i if placed and len(sets) > 1 else 0].ads.append(ad)
    code = re.split(r"[_\s]+", planned)
    return _launch(campaign_id=row.get("campaign_id"), account=row.get("account_name"), person=row.get("person") or "",
                   published=row.get("published_at"), name=final or planned, adsets=adsets,
                   assets=(code[1] if len(code) > 2 else "",), restored=True, data=row,
                   first=row.get("first_published_at"))


# -- библиотека креативов -------------------------------------------------------

class Library:
    """Файлы библиотеки по имени. `rows`: (значение для карточки, имя файла); `root` - папка, если файлы на диске."""

    def __init__(self, rows: list[tuple[str, str]], root: Any = None):
        self.root = Path(root) if root else None
        self.left: float = HASH_BYTES
        self.values = {v.replace("\\", "/").casefold(): (v, n) for v, n in rows}
        self.names: dict[str, list[tuple[str, str]]] = {}
        for value, name in rows:
            self.names.setdefault(name.casefold(), []).append((value, name))
        self._labels: dict[str, list[tuple[str, str]]] | None = None
        self._shared: dict[str, Path | None] = {}
        self._mine: dict[str, bool] = {}
        self._drive_s = DRIVE_WAIT_S

    def _path(self, value: str) -> Path | None:
        """Файл на диске. Ссылка на дополнительную папку (ACL-3517) называет один файл сама, `root` ей не нужен."""
        from src.meta_campaign_agent import creative_folders

        if not value.startswith(creative_folders.PREFIX):
            return self.root / value if self.root is not None else None
        if value not in self._shared:
            self._shared[value] = creative_folders.find(value)
        return self._shared[value]

    def for_request(self) -> "Library":
        """Те же файлы для нового запроса: ответы о внешних папках и время на Google берутся заново."""
        out = copy.copy(self)
        out._shared, out._mine, out._drive_s = {}, {}, DRIVE_WAIT_S
        return out

    def _in_my_drive(self, value: str) -> bool:
        """Есть ли именно этот файл в личном Google Drive (ACL-3521). Google не отвечает - файл не объявляется
        пропавшим: публикация всё равно сверит его сама."""
        from src.meta_campaign_agent import my_drive
        from src.meta_campaign_agent.drive_media import DriveMediaError, MediaUnavailable

        if value not in self._mine:
            if self._drive_s <= 0:
                return True
            answer: Future = Future()

            def ask() -> None:
                try:
                    answer.set_result(my_drive.exists(value))
                except BaseException as exc:  # noqa: BLE001 - its reader decides
                    answer.set_exception(exc)

            began = time.monotonic()
            threading.Thread(target=ask, name="acl-best-builds-drive", daemon=True).start()
            try:
                self._mine[value] = answer.result(self._drive_s)
                self._drive_s -= time.monotonic() - began
            except my_drive.NotConnected:
                self._mine[value] = False
            except (NotYet, MediaUnavailable):
                self._mine[value], self._drive_s = True, 0.0
            except DriveMediaError:
                self._mine[value] = False
                self._drive_s -= time.monotonic() - began
        return self._mine[value]

    def _by_label(self, label: str) -> list[tuple[str, str]]:
        if self._labels is None:
            from src.fb_ads_rpa.draft import AdDraft
            from src.fb_api.creator import IMAGE_EXT, VIDEO_EXT

            self._labels = {}
            for found in self.names.values():
                for value, name in found:
                    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
                    kind = "video" if ext in VIDEO_EXT else "image" if ext in IMAGE_EXT else ""
                    if kind:
                        self._labels.setdefault(_label(AdDraft(creative_filename=name).ad_name(), kind), []).append((value, name))
        return self._labels.get(label, [])

    def exact(self, value: str) -> tuple[str, str] | None:
        return self.values.get(value.replace("\\", "/").casefold()) if value else None

    def _same(self, value: str, md5: str, choosing: bool) -> bool | None:
        """Тот ли это файл; None - не доказать: не на диске, слишком большой или в Meta уходит его изменённая копия."""
        from src.fb_api import image_convert
        from src.fb_api.creator import video_compress_limit_mb

        path = self._path(value)
        if path is None:
            return None
        try:
            stat = path.stat()
            as_is = stat.st_size <= video_compress_limit_mb() * 1048576           # больше - видео могли сжать
            if not as_is and not choosing:
                return None
            key = (str(path), stat.st_mtime_ns, stat.st_size)
            if key not in _hashes:
                # Файл OneDrive, которого нет на диске: чтение скачало бы его.
                if stat.st_size > self.left or getattr(stat, "st_file_attributes", 0) & _ONLINE_ONLY:
                    return None
                self.left -= stat.st_size
                with path.open("rb") as fh:
                    head = fh.read(4096)
                    fh.seek(0)
                    digest = hashlib.file_digest(fh, "md5").hexdigest()
                _hashes[key] = digest, bool(image_convert.needs_conversion(str(path), head))
        except OSError:
            return None
        found, converted = _hashes[key]
        return True if found == md5 else None if converted or not as_is else False

    def proven(self, file: str, md5: str) -> tuple[str, str] | None:
        """ACL-3559: the file of this name whose content has this md5; a name alone proves nothing."""
        if not file or not md5:
            return None
        return next((f for f in self.names.get(_file_name(file).casefold(), []) if self._same(f[0], md5, True)), None)

    def find(self, value: str, file: str, label: str, md5: str = "") -> tuple[str, str] | None:
        """(значение, имя) единственного подходящего файла; два подходящих - ни одного, если хэш не назвал свой."""
        from src.meta_campaign_agent import creative_folders, my_drive

        if value.startswith(my_drive.PREFIX):               # ссылка уже содержит хэш самого файла
            return (value, _file_name(value)) if self._in_my_drive(value) else None
        if value.startswith(creative_folders.PREFIX):       # только сам этот файл: одноимённый из другой папки - не он
            path = self._path(value)
            return None if path is None or md5 and self._same(value, md5, False) is False else (value, path.name)
        exact = self.exact(value)
        name = _file_name(file or ("" if value.startswith("drive:") else value))
        named = self.names.get(name.casefold(), []) if name else self._by_label(label)
        if not md5:
            return exact or (named[0] if len(named) == 1 else None)
        left = []
        for found in dict.fromkeys([exact, *named] if exact else named):
            same = self._same(found[0], md5, len(named) > 1)
            if same:
                return found
            if same is None:
                left.append(found)
        return exact if exact in left else left[0] if len(left) == 1 else None


_ONLINE_ONLY = 0x1000 | 0x400000         # FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
#: (путь, время, размер) -> (md5, в Meta уходит преобразованная копия)
_hashes: dict[tuple[str, int, int], tuple[str, bool]] = {}


_library: dict[str, Any] = {"at": 0.0, "value": None, "drive": False}


def library() -> Library | None:
    """None - библиотека сейчас не читается: тогда о файлах ничего не утверждается."""
    from config.paths import get_creatives_root
    from src.meta_campaign_agent import creative_finder
    from src.meta_campaign_agent.drive_media import DriveMediaError
    from src.meta_campaign_agent.web_drive_library import web_library
    from src.web import drive_builder, operational_auth

    try:
        drive_builder.authorize()
        drive = web_library()
        if drive is not None:
            if _library["value"] is None or time.monotonic() - _library["at"] > FRESH_S:
                rows = [(m.selection, m.entry.name) for m in drive.discover().media]
                _library.update(at=time.monotonic(), value=Library(rows))
            return _library["value"].for_request()
        root = get_creatives_root()
        return Library(creative_finder.library_files(root), root)
    except (DriveMediaError, operational_auth.Denied, OSError):
        return None


# -- форма карточки --------------------------------------------------------------

def _prefix(k: int) -> str:
    return "" if k == 0 else f"adset_{k}_"


def _file_ref(ad: bb.Ad, saved: str = "") -> tuple[str, str, str, str]:
    data = ad.data if isinstance(ad.data, dict) else {}
    return saved or str(data.get("file_ref") or ""), str(data.get("file") or ""), ad.label, ad.md5


def _find(files: Library, x: bb.Launch, ad: bb.Ad | None, ref: tuple[str, str, str, str]) -> tuple[str, str] | None:
    """A collected ad takes a file only with proof: its stored link, or the same content under the same name."""
    if x.collected and ad is not None and not ref[0]:
        return files.proven(str(ad.data.get("file") or ""), ad.md5)
    return files.find(*ref)


def _collected_target(x: bb.Launch) -> Any:
    """ACL-3316: a collected record (ACL-3559) holds Meta's bid_amount, in minor units of the account currency.
    Ad sets with different amounts, or an unknown currency, leave the field open."""
    from src.web.meta_compositions import _money

    amounts = {(s.data.get("sent") or {}).get("bid_amount") for s in x.adsets}
    budget = (x.data.get("campaign") or {}).get("budget") or {}
    return _money(amounts.pop(), str(budget.get("currency") or "")) if len(amounts) == 1 else None


def _composed(x: bb.Launch, asset: str) -> tuple[dict, list[str]]:
    """Карточка из состава кампании: у старых кампаний формы нет, у слишком больших записей она не сохранена."""
    spec = x.data.get("spec") if x.restored else None
    missing = ["page_id", "pixel_id"]
    fields: dict[str, str] = {"asset": asset, "adset_count": str(len(x.adsets)), "page_id": "", "pixel_id": ""}
    if spec is not None:
        lifetime = spec.get("budget_type") == "lifetime"
        amount = spec.get("lifetime_budget") if lifetime else spec.get("daily_budget")
    else:
        budget = (x.data.get("campaign") or {}).get("budget") or {}
        lifetime, amount = budget.get("type") == "lifetime", budget.get("amount")
    bidding = spec if spec is not None else x.data.get("campaign") or {}
    if bidding.get("bid_strategy") == "COST_CAP":
        target = _collected_target(x) if getattr(x, "collected", False) else bidding.get("target_cpa")
        fields.update(bid_strategy="COST_CAP", target_cpa=str(target or ""))
        missing += [] if fields["target_cpa"] else ["target_cpa"]
    fields["budget_type"] = "lifetime" if lifetime else "daily"
    fields["budget"] = _number(amount) if amount else ""
    missing += [] if amount else ["budget"]
    if lifetime:
        schedule = next((s.data.get("schedule") for s in x.adsets if s.data.get("schedule")), None)
        fields.update(start_time="", end_time="", schedule=json.dumps(schedule or []), schedule_on="1" if schedule else "",
                      schedule_hand="1" if schedule else "")
        missing.append("end_time")
    shown: dict[str, str] = {}
    hints = []
    for k, s in enumerate(x.adsets):
        d, pre = s.data, _prefix(k)
        targeting = " [AND] ".join(", ".join(g) for g in _groups_of(d))
        languages = _languages(d)
        if d.get("language_unknown"):
            languages = ["", *languages]
            missing.append(f"{pre}language")
        fields.update({
            f"{pre}targeting": targeting, f"{pre}os": str(d.get("os") or "All"), f"{pre}age": _number(d.get("age_min")),
            f"{pre}language": languages[0] if languages else "", f"{pre}languages": ", ".join(languages[1:]),
            f"{pre}gender": _all(d.get("gender")), f"{pre}device": _all(d.get("device")),
            f"{pre}os_min": _number(d.get("os_min")), f"{pre}destination": str(d.get("destination") or "website"),
        })
        shown[f"{pre}targeting"] = targeting
        hints.append(targeting)
        if not targeting:
            missing.append(f"{pre}targeting")
        if _number(d.get("age_max")) not in ("", "65"):
            missing.append(f"{pre}age")               # поле карточки знает только нижнюю границу
        if d.get("placements"):
            fields[f"{pre}placements"] = json.dumps(d["placements"])
        own = dateless(s.name)
        default = dateless(x.name) if k == 0 else f"{dateless(x.name)} - Ad set {k + 1}"
        fields[f"adset_{k}_name"] = "" if own == default or _is_default(s.name, x.name, k) else own
    n = 0
    for k, s in enumerate(x.adsets):
        for ad in s.ads:
            d, pre = ad.data, f"ad_{n}_"
            half = str(ad.name).split(" - ", 1)
            fields.update({f"{pre}adset": str(k), f"{pre}text_mode": "typed", f"{pre}tname": half[1] if len(half) == 2 else "",
                           f"{pre}creative_type": "Video" if d.get("kind") == "video" else "Image", f"{pre}creative_file": "",
                           f"{pre}cta": str(d.get("cta") or d.get("button") or "LEARN_MORE")})
            for field, many, one in (("tbody", "bodies", "body"), ("thead", "titles", "title"), ("tdesc", "descriptions", "description")):
                texts = _ad_texts(d, many, one)
                fields.update({f"{pre}{field}{i}": t for i, t in enumerate(texts[:5], 1)})
            if not ad.placed:
                missing.append(f"{pre}adset")
            if d.get("vertical") or d.get("vertical_file"):
                missing.append(f"{pre}creative_file_vertical")
            if s.data.get("destination") == "instant_form":
                missing.append(f"{pre}form_id")
            n += 1
    fields["ad_count"] = str(n)
    fields["name_override"] = "" if _is_auto(x, asset) else dateless(x.name)
    return {"fields": fields, "shown": shown, "hint": hints[0] if hints else "", "hints": hints, "ads": n}, missing


def _is_default(adset: str, campaign: str, k: int) -> bool:
    from src.web.build_records import _COPY_RE

    plain = _COPY_RE.sub("", campaign)
    return _COPY_RE.sub("", adset) == (plain if k == 0 else f"{plain} - Ad set {k + 1}")


def _is_auto(x: bb.Launch, asset: str) -> bool:
    """Имя собрал билдер: «страна_ассет_ОС_тип_...»; карточка соберёт такое же, с сегодняшней датой."""
    from src.web.app import _abbrev_asset

    s = x.adsets[0]
    kind = "Video" if s.ads and s.ads[0].data.get("kind") == "video" else "Image"
    parts = x.name.split("_")
    return len(parts) >= 6 and parts[1:4] == [_abbrev_asset(asset), str(s.data.get("os") or "All"), kind]


_RECORD_TEXTS = {"bodies": "primary_texts", "titles": "headlines", "descriptions": "descriptions"}


def _ad_texts(d: dict, many: str, one: str) -> list[str]:
    return _texts(d.get(many)) or _texts(d.get(_RECORD_TEXTS[many])) or _texts([d.get(one)])


def _saved_form(x: bb.Launch) -> dict | None:
    form = x.data.get("form") if not x.restored else None
    return form if isinstance(form, dict) and isinstance(form.get("fields"), dict) and form["fields"] else None


def form_of(x: bb.Launch, asset: str, files: Library | None) -> tuple[dict, list[str]]:
    """(карточка без дат и ссылок, поля, которых нет)."""
    from src.web import build_fields

    saved = _saved_form(x)
    if saved is not None:
        form = copy.deepcopy(saved)
        fields = form["fields"]
        missing = [p.rsplit(".", 1)[1] for p in _texts(x.data.get("omitted_fields")) if p.startswith("form.fields.")]
        for key in fields:
            if re.fullmatch(r"(?:adset_\d+_)?(?:start_time|end_time)", key):
                fields[key] = ""
            elif re.fullmatch(r"name|name_override|adset_\d+_name", key):
                fields[key] = dateless(fields[key]) if fields[key] else ""
        if fields.get("budget_type") == "lifetime":
            missing.append("end_time")
    else:
        form, missing = _composed(x, asset)
        fields = form["fields"]
        if x.collected:
            missing += _texts(x.data.get("missing_fields"))
    shown = form.get("shown") if isinstance(form.get("shown"), dict) else {}
    ads = [ad for s in x.adsets for ad in s.ads]
    # Номер объявления в карточке - порядковый в кампании; у записи он сохранён (`index`), даже если создались не все.
    numbered = {(int(a.data["index"]) - 1 if saved is not None and str(a.data.get("index") or "").isdigit() else i): a
                for i, a in enumerate(ads)}
    for i in range(_count(fields.get("ad_count"), len(ads))):
        ad = numbered.get(i)
        for part, wanted in (("creative_file", True), ("creative_file_vertical", False)):
            key = f"ad_{i}_{part}"
            value = str(fields.get(key) or "")
            if not value and not wanted:
                continue
            if files is None:
                if not value:
                    missing.append(key)
                continue
            ref = _file_ref(ad, value) if ad is not None and wanted else (value, "", "", "")
            if not wanted and ad is not None:
                ref = value, str(ad.data.get("vertical_file") or ""), "", ""
            found = _find(files, x, ad, ref)
            if found is None:
                missing.append(key)
                fields[key] = ""
            elif files.exact(value) != found:
                fields[key] = found[0]
            if key in shown:
                shown[key] = fields[key]
    form = build_fields.conform({"form": form})["form"]
    return form, list(dict.fromkeys(missing))


def _count(value: Any, default: int) -> int:
    try:
        return min(max(int(value), 0), 100)
    except (TypeError, ValueError):
        return default


# -- ответ -----------------------------------------------------------------------

def _person_id(name: str) -> str:
    return hashlib.sha256(("person|" + name.casefold()).encode("utf-8")).hexdigest()[:12]


def _summary(d: dict) -> str:
    groups = [", ".join(g[:3]) + (f" +{len(g) - 3}" if len(g) > 3 else "") for g in _groups_of(d)]
    age = f"{_number(d.get('age_min'))}-{_number(d.get('age_max'))}".strip("-")
    gender, device = _all(d.get("gender")), _all(d.get("device"))
    system = " ".join(x for x in (str(d.get("os") or "") if _all(d.get("os")) else "", _number(d.get("os_min"))) if x)
    return " · ".join(x for x in (" AND ".join(groups), age, gender.capitalize(), system,
                                       f"{device.capitalize()} only" if device else "", ", ".join(_languages(d))) if x)


def _view(b: bb.Build, files: Library | None) -> dict:
    from src.analysis_agent.bi_compare import currency_code

    x = b.shown
    _form, missing = form_of(x, b.label, files)
    if x.restored:
        spec = x.data["spec"]
        kind = "lifetime" if spec.get("budget_type") == "lifetime" else "daily"      # у дневного плана вида в событии нет
        amount, currency = spec.get(f"{kind}_budget"), spec.get("currency")
    else:
        budget = (x.data.get("campaign") or {}).get("budget") or {}
        kind, amount, currency = budget.get("type"), budget.get("amount"), budget.get("currency")
    amount = float(amount) if isinstance(amount, (int, float)) and amount > 0 else None
    adsets = []
    for s, total, ad_totals in zip(x.adsets, b.adset_totals, b.ad_totals):
        ads = []
        for ad, t in zip(s.ads, ad_totals):
            d = ad.data
            found = _find(files, x, ad, _file_ref(ad)) if files is not None else None
            bodies, titles = _ad_texts(d, "bodies", "body"), _ad_texts(d, "titles", "title")
            ads.append({
                "name": ad.name, "totals": t.as_dict() if t else None, "texts_count": len(bodies),
                "text": bodies[0] if bodies else "", "headline": titles[0] if titles else "",
                "button": str(d.get("cta") or d.get("button") or ""),
                "creative": {"kind": d.get("kind") if d.get("kind") in ("image", "video") else None,
                             "name": found[1] if found else _file_name(d.get("file")) or ad.label.split("|")[0],
                             "in_library": found is not None,
                             "preview_url": "/creative-file?path=" + quote(found[0], safe="") if found else None}})
        adsets.append({"name": dateless(s.name) or dateless(x.name), "summary": _summary(s.data),
                       "totals": total.as_dict() if total else None, "ads": ads})
    return {"id": b.id, "name": dateless(x.name), "groups": b.groups, "launches": b.launches,
            "people": sorted({_person_id(p) for p in b.people}),
            "budget": {"amount": amount, "level": "campaign" if amount else None,
                       "type": kind if amount and kind in ("daily", "lifetime") else None,
                       # Только записанная с самим бюджетом: валюта статистики и USD по умолчанию сюда не идут.
                       "currency": currency_code(currency) or None if amount else None},
            "partly_restored": x.restored, "missing": missing, "totals": b.totals.as_dict(), "adsets": adsets}


# -- чтение ----------------------------------------------------------------------

def _identity() -> tuple[str, str]:
    """(email, ключ хаба) вошедшего; на Desktop ключ прежнего входа Google не годится."""
    from src.analysis_agent import connection_settings
    from src.web import user_accounts as ua, web_child

    key = ua.load_key()
    email = ua._email_of(key)
    current = web_child.web_user() or connection_settings.account_email().strip().lower()
    return (email, key) if email and current == email else ("", "")


def _copy_path(email: str, country: str):
    from src.web import user_accounts as ua

    return ua._local(_FOLDER) / (hashlib.sha256(f"{email}|{country}".encode("utf-8")).hexdigest()[:32] + ".json")


def _forget(email: str) -> None:
    for key in [k for k in _memory if k[0] == email]:
        _memory.pop(key, None)
    for path in _copy_path(email, "").parent.glob("*.json"):
        path.unlink(missing_ok=True)


def _saved_copy(email: str, country: str) -> dict:
    try:
        data = json.loads(_copy_path(email, country).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _history(email: str, key: str, country: str, asked: str, today: date) -> tuple[int, dict, bool]:
    """(статус, {records, specs, me}, неполно) страны; одно чтение хаба не чаще раза в `FRESH_S`."""
    from config import paths
    from src.web import my_buyers

    with _lock:
        known = _memory.get((email, country))
        if known and time.monotonic() - known[0] < known[1]:
            return 200, known[2], known[3]
        # В записях страна - имя, как его знает страница, в старых событиях бывает и код.
        names = list(dict.fromkeys([asked.casefold(), country.casefold(),
                                    *(n for n, code in COUNTRY_CODES.items() if code == country)]))
        query = urlencode([("country", n) for n in names[:4]]
                          + [("from", HISTORY_START.isoformat()), ("to", (today + timedelta(days=1)).isoformat())])
        status, data = my_buyers._call(my_buyers._transport(), "GET", f"/v1/build-history?{query}", key)
        if status == 401:
            _forget(email)
            return 401, {}, True
        good = status == 200 and isinstance(data, dict) and isinstance(data.get("records"), list) and isinstance(data.get("specs"), list)
        if good:
            incomplete = data.get("truncated") is True
            try:
                path = _copy_path(email, country)
                path.parent.mkdir(parents=True, exist_ok=True)
                paths._atomic_write(path, json.dumps(data, ensure_ascii=False).encode("utf-8", "replace"))
            except OSError:
                log.warning("Best builds: the copy of the Hub answer was not saved")
        else:
            data, incomplete = _saved_copy(email, country), True
        _memory[email, country] = (time.monotonic(), FRESH_S if good else RETRY_S, data, incomplete)
        return 200, data, incomplete


def _own_records(email: str) -> list[dict]:
    """Записи этой машины, которых на хабе ещё нет, - только самого человека."""
    from src.web import build_records as br

    found = [br._read(p) for p in (*br.pending(), *br._files(br.folder() / br._REFUSED))]
    return [e["record"] for e in found if e and e["owner"].lower() == email]


def _launches(data: dict, own: list[dict], email: str, country: str) -> list[bb.Launch]:
    out = []
    me = str(data.get("me") or email)
    for person, record, first in [*((r.get("person"), r.get("build"), r.get("first_published_at")) for r in _dicts(data.get("records"))),
                                  *((me, r, None) for r in own)]:
        try:
            if isinstance(record, dict) and link_country_key(record.get("country")) == country:
                out.append(from_record(str(person or ""), record, first))
        except (TypeError, ValueError, KeyError, AttributeError):
            log.debug("a build record was not read", exc_info=True)
    for row in _dicts(data.get("specs")):
        try:
            out.append(from_spec(row))
        except (TypeError, ValueError, KeyError, AttributeError):
            log.debug("a published plan was not read", exc_info=True)
    return [x for x in out if x is not None]


_ID_COLUMNS = ("Campaign ID", "campaign_id")


def rows_of(df: Any, country: str) -> list[bb.Row]:
    """Строки страны из статистики дешборда; валюта не указана - обычная валюта источника, как при сверке с BI."""
    from src.analysis_agent.bi_compare import DEFAULT_SOURCE_CURRENCY, currency_code

    names = [c for c in df["Country Final"].unique() if link_country_key(c) == country]
    part = df[df["Country Final"].isin(names)]
    part = part[part["Date"].notna()]
    ids = next((c for c in _ID_COLUMNS if c in part.columns), None)

    def text(column: str | None) -> list[str]:
        if column is None or column not in part.columns:
            return [""] * len(part)
        return ["" if v is None or v != v else str(v) for v in part[column].tolist()]

    def number(column: str) -> list[float]:
        return part[column].fillna(0).astype(float).tolist()

    return [bb.Row(d.date(), account, adset, ad, asset, int(round(leads)), int(round(ftds)), spend, currency, campaign)
            for d, account, adset, ad, asset, leads, ftds, spend, currency, campaign in zip(
                part["Date"].tolist(), text("Account Alias"), text("Adset Name"), text("Ad Title"), text("Offer"),
                number("# Leads"), number("# FTDs"), number("$ Spend"),
                [currency_code(c) or DEFAULT_SOURCE_CURRENCY for c in text("_stats_currency_code")], text(ids))]


def _today(df: Any) -> date:
    """Сегодня в поясе статистики: её дни и границы периода - одни и те же."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    zones = [z for z in df["_stats_timezone"].dropna().unique() if z] if "_stats_timezone" in df.columns else []
    try:
        return datetime.now(ZoneInfo(str(zones[0]) if len(zones) == 1 else "Asia/Jerusalem")).date()
    except (ZoneInfoNotFoundError, ValueError):
        return date.today()


def _load(country: str) -> tuple[int, dict, bb.Ranking | None]:
    from src.web import cache
    from src.web.app import _abbrev_asset

    email, key = _identity()
    if not key:
        return 401, {"error": SIGN_IN}, None
    country = str(country or "").strip()
    code = link_country_key(country)
    if not code:
        return 400, {"error": "Choose a country."}, None
    df = cache.loaded_statistics()
    today = _today(df) if df is not None else date.today()
    first, last = bb.period(today)
    head = {"state": "ok", "incomplete": False, "country": country,
            "period": {"from": first.isoformat(), "to": last.isoformat()}, "country_cr": None, "people": [], "assets": []}
    status, data, head["incomplete"] = _history(email, key, code, country, today)
    if status == 401:
        return 401, {"error": SIGN_IN}, None
    if df is None or df.empty:
        return 200, {**head, "state": "stats_unavailable"}, None
    ranking = bb.rank(_launches(data, _own_records(email), email, code), rows_of(df, code), today, country=code,
                      code_of=_abbrev_asset)
    head["country_cr"] = ranking.country_cr
    return 200, head, ranking


def read(country: str) -> tuple[int, dict]:
    status, out, ranking = _load(country)
    if ranking is None:
        return status, out
    files = library() if ranking.assets else None
    people: dict[str, str] = {}
    for place in ranking.assets:
        for b in place["builds"] + place["early"]:
            for name in b.people:
                people.setdefault(_person_id(name), name)
        out["assets"].append({"asset": place["asset"], "label": place["label"] or "Unknown asset", "ftds": place["ftds"],
                              "builds": [_view(b, files) for b in place["builds"]],
                              "early": [_view(b, files) for b in place["early"]]})
    out["people"] = sorted(({"id": i, "name": n} for i, n in people.items()), key=lambda p: (p["name"].casefold(), p["id"]))
    return 200, out


def read_form(country: str, build_id: str) -> tuple[int, dict]:
    status, out, ranking = _load(country)
    if status != 200:
        return status, out
    if ranking is None:
        return 503, {"error": "Statistics are not loaded yet. Open the build again in a minute."}
    build = ranking.find(str(build_id or ""))
    if build is None:
        return 404, {"error": "This build is no longer in the list. Refresh the page."}
    files = library()
    if files is not None:
        files.left = float("inf")               # один билд: его файлы сверяются все
    form, missing = form_of(build.shown, build.label, files)
    return 200, {"id": build.id, "form": form, "missing": missing}
