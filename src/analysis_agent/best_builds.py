"""ACL-3534: лучшие билды страны - чистый расчёт, без чтения, сети и часов.

Билд - одна страна, один ассет, те же креативы и та же аудитория (интересы, возраст, пол, ОС, устройство, языки).
Плейсменты, тексты, бюджет и место конверсии билд не делят. `rank` получает запуски (`Launch`) и строки статистики
(`Row`) страны и складывает все запуски билда по аккаунтам и людям.

Запуск находит свои строки по id кампании, если он есть в строках, иначе по аккаунту, итоговому имени набора и датам.
Строки без id добавляются к строкам с id по тем же правилам имени. Имя, которое подходит двум кампаниям или встречается в статистике раньше публикации, не отдаётся никому. Число, которого
статистика не знает, - None, а не ноль.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable, Iterable

from src.analysis_agent.account_names import account_key

PERIOD_DAYS = 30
SKIP_LAST_DAYS = 2           # сегодня и вчера: депозиты ещё доходят
STABLE_FTDS = STABLE_WEEKS = 3
NEW_DAYS, NEW_FTDS = 14, 2
HIGH_CR_LEADS, HIGH_CR_FTDS = 30, 3
HIGH_CR_TENTHS = 13          # CR от 1,3 средней по стране; сравнение в целых числах
UNKNOWN = frozenset({"", "-", "nan", "none", "unknown", "__na__"})


@dataclass(frozen=True)
class Row:
    day: date
    account: str
    adset: str
    ad: str = ""
    asset: str = ""
    leads: int = 0
    ftds: int = 0
    spend: float = 0.0
    currency: str = ""
    campaign_id: str = ""


@dataclass
class Ad:
    name: str
    #: Что известно о файле, от точного к общему: md5, имя файла, имя креатива в имени объявления.
    md5: str = ""
    file: str = ""
    label: str = ""
    data: Any = None
    #: В каком наборе объявление, известно точно (у восстановленной кампании - не всегда).
    placed: bool = True


@dataclass
class AdSet:
    name: str
    audience: Any
    ads: list[Ad] = field(default_factory=list)
    data: Any = None


@dataclass
class Launch:
    campaign_id: str
    account: str
    person: str
    published: date
    name: str
    adsets: list[AdSet]
    #: Ассет, как его записала публикация: полное имя и/или код; решает статистика, это - запасное.
    assets: tuple[str, ...] = ()
    restored: bool = False
    data: Any = None
    #: День первой публикации, если кампанию потом дозаливали; `published` - день этого состава.
    first: date | None = None
    #: ACL-3559: read from Meta, not saved by ACM: any ACM composition of the campaign stands instead.
    collected: bool = False


@dataclass
class Totals:
    ftds: int | None = None
    leads: int | None = None
    spend: float | None = None
    currencies: frozenset = frozenset()

    def as_dict(self) -> dict:
        def per(a: float | None, b: int | None) -> float | None:
            return round(a / b, 2) if a is not None and b else None

        cr = round(100 * self.ftds / self.leads, 2) if self.ftds is not None and self.leads else None
        return {"ftds": self.ftds, "leads": self.leads,
                "spend": None if self.spend is None else round(self.spend, 2),
                "cpa": per(self.spend, self.ftds), "cpl": per(self.spend, self.leads), "cr": cr}

    @property
    def cpa(self) -> float:
        return self.spend / self.ftds if self.spend is not None and self.ftds else float("inf")


@dataclass
class Build:
    id: str
    asset: str
    label: str
    groups: list[str]
    launches: int
    people: list[str]
    totals: Totals
    shown: Launch
    adset_totals: list[Totals | None]
    ad_totals: list[list[Totals | None]]


@dataclass
class Ranking:
    first: date
    last: date
    country_cr: float | None
    assets: list[dict]           # {"asset", "label", "ftds", "builds", "early"}

    def find(self, build_id: str) -> Build | None:
        return next((b for a in self.assets for b in a["builds"] + a["early"] if b.id == build_id), None)


def period(today: date) -> tuple[date, date]:
    """30 дней до сегодня включительно, без последних двух: обе границы входят."""
    return today - timedelta(days=PERIOD_DAYS - 1), today - timedelta(days=SKIP_LAST_DAYS)


def norm(name: Any) -> str:
    return " ".join(str(name or "").split())


def known(name: Any) -> bool:
    return norm(name).casefold() not in UNKNOWN


def _week(day: date) -> int:
    return day.toordinal() // 7          # неделя с воскресенья, как в календаре дешборда


def _sum(rows: Iterable[Row], first: date, last: date) -> Totals | None:
    """Итог за период; None - в периоде строк нет. Расход неизвестен, когда лиды есть, а расхода не было ни разу."""
    rows = list(rows)
    inside = [r for r in rows if first <= r.day <= last]
    if not inside:
        return None
    ftds, leads = sum(r.ftds for r in inside), sum(r.leads for r in inside)
    spent = [r for r in rows if r.spend]
    unknown = ((ftds or leads) and not spent) or len({r.currency for r in spent}) > 1
    return Totals(ftds, leads, None if unknown else sum(r.spend for r in inside),
                  frozenset(r.currency for r in inside if r.spend))


def _add(parts: Iterable[Totals | None]) -> Totals | None:
    parts = [p for p in parts if p is not None]
    if not parts:
        return None
    currencies = frozenset().union(*(p.currencies for p in parts))       # деньги в разных валютах не складываются
    return Totals(sum(p.ftds or 0 for p in parts), sum(p.leads or 0 for p in parts),
                  None if len(currencies) > 1 or any(p.spend is None for p in parts) else sum(p.spend for p in parts), currencies)


# -- чей файл -----------------------------------------------------------------

def _creative_keys(launches: list[Launch]) -> Callable[[Ad], tuple]:
    """Ключ файла объявления. Без md5 - по имени, если это имя у всех одно и то же."""
    exact: dict[tuple, set[tuple]] = defaultdict(set)
    ads = [ad for x in launches for s in x.adsets for ad in s.ads]
    nameless = {id(ad): (x.campaign_id, str(n)) for x in launches
                for n, ad in enumerate(a for s in x.adsets for a in s.ads)}
    for ad in ads:
        if ad.md5:
            exact["file", ad.file].add(("md5", ad.md5))
            exact["label", ad.label].add(("md5", ad.md5))
    for ad in ads:
        if ad.file and not ad.md5:
            found = exact["file", ad.file]
            exact["label", ad.label].add(next(iter(found)) if len(found) == 1 else ("file", ad.file))

    def key(ad: Ad) -> tuple:
        if ad.md5:
            return "md5", ad.md5
        name = ("file", ad.file) if ad.file else ("label", ad.label)
        if not name[1]:
            return "ad", *nameless[id(ad)]       # ни файла, ни имени: не равен никакому другому
        found = exact.get(name) or set()
        return next(iter(found)) if len(found) == 1 else name

    return key


# -- статистика запуска -------------------------------------------------------

class _Matcher:
    def __init__(self, launches: list[Launch], rows: list[Row]):
        self.by_name: dict[tuple[str, str], list[Row]] = defaultdict(list)
        self.by_id: dict[str, list[Row]] = defaultdict(list)
        self.account = {a: account_key(a) for a in {*(r.account for r in rows), *(x.account for x in launches)}}
        for r in rows:
            if r.campaign_id:
                self.by_id[r.campaign_id].append(r)
            elif known(r.adset):
                self.by_name[self.account[r.account], norm(r.adset)].append(r)
        self.owners: dict[tuple[str, str], set[str]] = defaultdict(set)
        for x in launches:
            for s in x.adsets:
                self.owners[self.account[x.account], norm(s.name)].add(x.campaign_id)

    def rows(self, x: Launch) -> dict[str, list[Row]] | None:
        """{имя набора: строки} или None, когда чьи строки - не ясно."""
        out: dict[str, list[Row]] = {norm(s.name): [] for s in x.adsets}
        begins = x.published - timedelta(days=1)     # день запаса: публикация в UTC, статистика - в поясе источника
        with_id = x.campaign_id in self.by_id
        for name in list(out):
            key = self.account[x.account], name
            nameless = self.by_name.get(key, [])
            # Свои строки уже найдены по id: строки без id важны, только если они могли бы быть его.
            if with_id and not any(r.day >= begins for r in nameless):
                continue
            if not known(name) or len(self.owners[key]) > 1 or any(r.day < begins for r in nameless):
                return None
            out[name] = list(nameless)
        for r in self.by_id.get(x.campaign_id, ()):
            if known(r.adset):
                out.setdefault(norm(r.adset), []).append(r)
        return out


def _weigh(rows: Iterable[Row]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = defaultdict(lambda: [0, 0, 0.0])
    for r in rows:
        if known(r.asset):
            w = out[norm(r.asset)]
            w[0] += r.ftds
            w[1] += r.leads
            w[2] += r.spend
    return out


def _asset_of(x: Launch, rows: list[Row], names: dict[str, str], by_code: dict[str, set[str]]) -> str:
    """Ассет запуска: по его же строкам, иначе по карточке или коду - если он подходит одному ассету страны."""
    weights = _weigh(rows)
    if weights:
        return max(weights, key=lambda a: (*weights[a], a))
    for said in filter(known, x.assets):
        exact = names.get(norm(said).casefold())
        if exact:
            return exact
        found = by_code.get(norm(said).casefold()) or set()
        if len(found) == 1:
            return next(iter(found))
    return next((norm(a) for a in x.assets if known(a)), "")


# -- билды --------------------------------------------------------------------

def _bidding(x: Launch) -> tuple[str, ...]:
    """ACL-3316: Target CPA - другой билд (сумма не в счёт). Без стратегии или Highest volume - ключ и id прежние."""
    data = x.data if isinstance(x.data, dict) else {}
    part = data.get("spec" if x.restored else "campaign")
    return ("COST_CAP",) if isinstance(part, dict) and part.get("bid_strategy") == "COST_CAP" else ()


def _ad_account(x: Launch) -> str:
    data = x.data if isinstance(x.data, dict) else {}
    return str(data.get("ad_account_id") or account_key(x.account))


def _own_claims(launches: list[Launch], rows: Iterable[Row]) -> list[Launch]:
    """ACL-3559: the Hub cannot tell which ad account a collected campaign belongs to. A collected record stands only
    when its account is the one of the campaign's statistics; where that is unclear, no record of them is used.
    Dates sent by a client decide nothing here."""
    seen: dict[str, set[str]] = defaultdict(set)          # campaign -> accounts in its statistics
    for r in rows:
        if r.campaign_id:
            seen[r.campaign_id].add(account_key(r.account))
    trusted = {x.campaign_id for x in launches if not x.collected}
    claims: dict[str, set[str]] = defaultdict(set)        # campaign -> ad accounts whose record may stand

    def fits(x: Launch) -> bool:
        return x.campaign_id not in seen or account_key(x.account) in seen[x.campaign_id]

    for x in launches:
        if x.collected and fits(x):
            claims[x.campaign_id].add(_ad_account(x))
    return [x for x in launches if not x.collected
            or (x.campaign_id not in trusted and fits(x) and len(claims[x.campaign_id]) == 1)]


def merge(launches: Iterable[Launch], rows: Iterable[Row] = ()) -> list[Launch]:
    """Одна кампания - один запуск: запись ACM главнее восстановленной, та - собранной из Meta, из двух равных - поздняя."""
    out: dict[str, Launch] = {}
    kept = _own_claims(list(launches), rows)
    for x in sorted(kept, key=lambda x: (0 if x.collected else 1 if x.restored else 2, x.published)):
        was = out.get(x.campaign_id)
        x.published = min(x.published, x.first or x.published, was.published if was else x.published)
        out[x.campaign_id] = x
    return list(out.values())


def _groups(totals: Totals, weeks: int, fresh: bool, country: Totals) -> list[str]:
    ftds, leads = totals.ftds or 0, totals.leads or 0
    out = []
    if ftds >= STABLE_FTDS and weeks >= STABLE_WEEKS:
        out.append("stable")
    if fresh and ftds >= NEW_FTDS:
        out.append("new")
    if (leads >= HIGH_CR_LEADS and ftds >= HIGH_CR_FTDS and country.leads and country.ftds
            and 10 * ftds * country.leads >= HIGH_CR_TENTHS * country.ftds * leads):
        out.append("high_cr")
    return out


def _details(shown: Launch, all_: list[tuple[Launch, dict[str, list[Row]]]], first: date, last: date,
             ) -> tuple[list[Totals | None], list[list[Totals | None]]]:
    """Итоги наборов и объявлений показанного состава по всем запускам билда; не различить - None."""
    sets: list[Totals | None] = []
    ads: list[list[Totals | None]] = []
    for s in shown.adsets:
        parts: list[list[Row]] | None = []
        for x, rows in all_:
            same = [o for o in x.adsets if o.audience == s.audience]
            if len(same) != 1 or sum(norm(o.name) == norm(same[0].name) for o in x.adsets) != 1:
                parts = None
                break
            parts.append(rows[norm(same[0].name)])
        sets.append(None if parts is None else _add(_sum(p, first, last) for p in parts))
        names = [norm(ad.name).casefold() for ad in s.ads]
        ads.append([None if parts is None or not ad.placed or names.count(name) > 1 or not known(name) else
                    _add(_sum([r for r in p if norm(r.ad).casefold() == name], first, last) for p in parts)
                    for ad, name in zip(s.ads, names)])
    return sets, ads


def rank(launches: Iterable[Launch], rows: Iterable[Row], today: date, *, country: str = "",
         code_of: Callable[[str], str] | None = None) -> Ranking:
    first, last = period(today)
    rows = [r for r in rows if r.day <= today]
    launches = merge(launches, rows)
    total = _sum(rows, first, last) or Totals()

    names = {a.casefold(): a for a in sorted({norm(r.asset) for r in rows if known(r.asset)}, reverse=True)}
    by_code: dict[str, set[str]] = defaultdict(set)
    for name in names.values():
        by_code[(code_of(name) if code_of else name).casefold()].add(name)

    creative = _creative_keys(launches)
    matcher = _Matcher(launches, rows)
    found: dict[tuple, list[tuple[Launch, dict[str, list[Row]]]]] = defaultdict(list)
    unclear: dict[tuple, date] = {}
    labels: dict[str, str] = {}
    for x in launches:
        matched = matcher.rows(x)
        flat = [r for part in (matched or {}).values() for r in part]
        label = _asset_of(x, flat, names, by_code)
        asset = label.casefold()
        labels.setdefault(asset, names.get(asset, label))
        key = (asset, frozenset(creative(ad) for s in x.adsets for ad in s.ads), frozenset(s.audience for s in x.adsets), *_bidding(x))
        if matched is None:
            unclear[key] = min(x.published, unclear.get(key, x.published))
        elif flat:
            found[key].append((x, matched))

    by_asset: dict[str, dict] = {}
    for key, all_ in found.items():
        flat = [[r for part in m.values() for r in part] for _x, m in all_]
        sums = [_sum(f, first, last) for f in flat]
        live = [(x, m, t) for (x, m), t in zip(all_, sums) if t is not None]
        totals = _add(sums)
        if totals is None or not (totals.ftds or 0) > 0:
            continue
        # Первый расход; у запуска, чей расход статистике неизвестен, - день публикации.
        began = min([min((r.day for r in f if r.spend > 0), default=x.published) for (x, _m), f in zip(all_, flat)]
                    + ([unclear[key]] if key in unclear else []))
        weeks = {_week(r.day) for f in flat for r in f if r.ftds > 0 and first <= r.day <= last}
        groups = _groups(totals, len(weeks), began >= today - timedelta(days=NEW_DAYS), total)
        mixed = len(totals.currencies) > 1               # CPA в разных валютах не сравнить
        shown = min(live, key=lambda v: (-(v[2].ftds or 0), 0 if mixed else v[2].cpa, -v[0].published.toordinal(), v[0].campaign_id))[0]
        asset = key[0]
        sets, ads = _details(shown, [(x, m) for x, m, _t in live], first, last)
        build = Build(_build_id(country, key), asset, labels[asset], groups, len(live),
                      sorted({x.person for x, _m, _t in live if x.person}), totals, shown, sets, ads)
        place = by_asset.setdefault(asset, {"asset": asset, "label": labels[asset], "ftds": 0, "builds": [], "early": []})
        place["ftds"] += totals.ftds
        place["builds" if groups or totals.ftds >= 3 else "early"].append(build)
    for place in by_asset.values():
        for part in ("builds", "early"):
            place[part].sort(key=lambda b: (len(b.groups) < 2, b.totals.cpa, -b.totals.ftds, b.id))
    return Ranking(first, last, total.as_dict()["cr"],
                   sorted(by_asset.values(), key=lambda a: (-a["ftds"], a["label"].casefold())))


def _plain(value: Any) -> str:
    """Порядок внутри множеств на id не влияет."""
    if isinstance(value, frozenset):
        return "{" + ",".join(sorted(map(_plain, value))) + "}"
    if isinstance(value, tuple):
        return "(" + ",".join(map(_plain, value)) + ")"
    return repr(value)


def _build_id(country: str, key: tuple) -> str:
    return hashlib.sha256((country.casefold() + "|" + _plain(key)).encode("utf-8", "replace")).hexdigest()[:24]
