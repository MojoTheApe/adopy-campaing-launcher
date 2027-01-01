"""ACL-3532: что может лежать в записи о публикации и единственная правка текста - ссылка.

Запись читают все вошедшие, поэтому состав задан списком `FIELDS`: чего в нём нет, в запись не попадает, а имя поля
остаётся в `omitted_fields`. Тексты рекламы и имена хранятся как есть. Одно исключение: веб-ссылка теряет путь и
параметры, в том числе закодированная или приклеенная к слову; такое поле названо в `altered_fields`.

Двойник на хабе - `deploy/acl-hub/src/build_fields.js`. Общие примеры - `deploy/acl-hub/test/build-examples.json`;
одинаковость списков и выражений проверяет `tests/test_acl3532_build_records.py`. Классы символов явные и без флагов:
`\\b`, `\\s` и регистр в Python и JS понимаются по-разному.
"""
from __future__ import annotations

import math
import re
from typing import Any

SPACE = r"\t-\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
#: Конец ссылки: пробел, кавычка, угловая скобка и знаки препинания письменностей, где пробел не ставят.
STOP = SPACE + r'"<>\u3001\u3002\uff01\uff08\uff09\uff0c\uff1a\uff1b\uff1f\u300a-\u3011\u060c\u061b\u061f'
ENC = r"%(?:25)*"
SLASH = rf"(?:[\\/]|{ENC}(?:2[Ff]|5[Cc]))"
BREAK = rf"(?:[\\/?#]|{ENC}(?:2[Ff]|5[Cc]|3[Ff]|23))"
COLON = rf"(?::|{ENC}3[Aa])"
LABEL = rf"(?:[A-Za-z0-9-]|[^\x00-\x7f{STOP}])"
LINK = (rf"([Hh][Tt][Tt][Pp][Ss]?{COLON}{SLASH}+|{COLON}{SLASH}{{2,}})"
        rf"|(?<![A-Za-z0-9])((?:{LABEL}{{1,63}}\.){{1,6}}(?:[A-Za-z]|[^\x00-\x7f{STOP}]){{2,24}})(?::[0-9]{{1,5}})?(?={BREAK})")
SITE = rf"(?:[^\\/?#%{STOP}]+|%(?!(?:25)*(?:2[Ff]|5[Cc]|3[Ff]|23)))*"
TAIL = rf"[^{STOP}]*[\\/?#=&%][^\x00-\x7f{STOP}]*(?:[!#-;=?-~])*"
LOGIN = rf"^.*(?:@|{ENC}40)"
RUN = rf"[^{STOP}]*"
ASK = rf"(?:\?|{ENC}3[Ff])"
EQUALS = rf"(?:=|{ENC}3[Dd])"
#: Знаки после ссылки остаются в тексте.
AFTER = ".,;:!?)]}'*_|"
#: Адрес без http узнаётся по www, параметрам или одному из этих окончаний: «Silver.gold/oil» - не ссылка.
ZONES = ("com net org info biz io co app online site shop store club live pro top link click xyz me ly ai tv cc gg dev page "
         "website space fun vip trade finance br mx pe cl uk ru ua jp kr tr ae de fr es pl")
ABSOLUTE = rf"^[{SPACE}]*(?:[A-Za-z]{COLON}|[\\/~]|[Ff][Ii][Ll][Ee]{COLON})"
LONE = r"[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]"

_FORM = {"$keys": r"^(?:adset_count|asset|budget|budget_type|bid_strategy|target_cpa|start_time|end_time|schedule|schedule_hand|schedule_on|page_id|pixel_id|name|name_override|ad_count|creative_id|creative_file|copy|(?:adset_[0-9]{1,3}_)?(?:name|pixel|targeting|os|age|language|languages|gender|device|os_min|destination|placements|placements_manual|start_time)|ad_[0-9]{1,3}_(?:adset|text_mode|creative_type|creative_file|creative_file_vertical|copy[2-5]?|t(?:body|head|desc)[1-5]|tname|cta|form_source|form_id|form_template))$",
         "$files": r"^(?:ad_[0-9]{1,3}_)?creative_file(?:_vertical)?$"}
_PICK = [{"id": "text", "name": "text"}]
_SCHEDULE = [{"days": ["text"], "start_minute": "text", "end_minute": "text", "timezone_type": "text"}]
#: "text" - любое простое значение, "file" - имя файла или место в библиотеке, "domain" - только сайт.
FIELDS: dict[str, Any] = {
    **dict.fromkeys(("schema_version", "build_id", "published_at", "acm_version", "app", "account_name", "ad_account_id",
                     "country", "asset", "partial", "source", "read_at"), "text"),
    "altered_fields": ["text"], "omitted_fields": ["text"], "missing_fields": ["text"],
    "planned": {"ad_sets": "text", "ads": "text"},
    "campaign": {
        **dict.fromkeys(("id", "name", "base_name", "builder_name", "objective", "bid_strategy", "target_cpa"), "text"),
        "special_ad_categories": ["text"],
        "budget": dict.fromkeys(("level", "type", "amount", "currency"), "text"),
        "sent": {**dict.fromkeys(("objective", "status", "buying_type", "daily_budget", "lifetime_budget", "bid_strategy",
                                  "bid_amount"), "text"),
                 "special_ad_categories": ["text"], "pacing_type": ["text"]},
    },
    "landing": {"domain": "domain", "variants": [{"variant": "text", "domain": "domain", "percent": "text"}]},
    "ad_sets": [{
        **dict.fromkeys(("id", "index", "name", "destination", "page_id", "pixel_id", "age_min", "age_max", "gender", "os",
                         "os_min", "device", "language", "start_time", "end_time", "time_zone"), "text"),
        "languages": ["text"], "interest_groups": [["text"]], "schedule": _SCHEDULE,
        "budget": {"type": "text", "amount": "text"},
        "placements": {"mode": "text", "facebook_positions": ["text"], "instagram_positions": ["text"]},
        "targeting": {
            "geo_locations": {"countries": ["text"], "location_types": ["text"]},
            "age_min": "text", "age_max": "text", "targeting_automation": {"advantage_audience": "text"},
            **{k: ["text"] for k in ("genders", "locales", "publisher_platforms", "facebook_positions",
                                     "instagram_positions", "user_os", "device_platforms")},
            "flexible_spec": [{k: _PICK for k in ("interests", "behaviors", "work_positions", "work_employers", "education_schools",
                "education_majors")}],
        },
        "sent": {**dict.fromkeys(("status", "optimization_goal", "billing_event", "destination_type", "start_time",
                                  "end_time", "is_dynamic_creative", "bid_amount", "bid_strategy"), "text"),
                 "promoted_object": {"page_id": "text", "pixel_id": "text", "custom_event_type": "text"},
                 "adset_schedule": _SCHEDULE},
        "ads": [{
            **dict.fromkeys(("id", "creative_id", "index", "name", "kind", "file_md5", "vertical_md5", "button", "form_id",
                             "reused"), "text"),
            **dict.fromkeys(("file", "file_ref", "vertical_file", "vertical_ref"), "file"),
            **{k: ["text"] for k in ("primary_texts", "headlines", "descriptions", "text_refs")},
            "form_template": {"id": "text", "name": "text"},
        }],
    }],
    "form": {"fields": _FORM, "shown": _FORM, "hint": "text", "hints": ["text"], "ads": "text"},
}

_LINK, _SITE, _TAIL, _LOGIN, _RUN, _ASK, _EQUALS = (
    re.compile(p, re.S) for p in (LINK, SITE, TAIL, LOGIN, RUN, ASK, EQUALS))
_SLASH, _BREAK, _ABSOLUTE = re.compile(SLASH), re.compile(BREAK), re.compile(ABSOLUTE)
_ZONES = frozenset(ZONES.split())


def cut_links(text: str, hosts: frozenset[str] = frozenset()) -> str:
    """Тот же текст, где у веб-ссылок остался только сайт. `hosts` - сайты кампании: их узнаём и без http."""
    out: list[str] = []
    done = at = 0
    run_end = ask_at = -1                        # отрезок без пробелов и последний «?», после которого есть «=»
    while (m := _LINK.search(text, at)) is not None:
        begin = at = m.end()
        if m.group(1):
            whole = _SITE.match(text, begin).group(0)
            begin = at = begin + len(whole)
            host = _LOGIN.sub("", whole)
        else:
            whole = host = m.group(0)
            name = m.group(2).lower()
            if begin >= run_end:
                run_end = _RUN.match(text, begin).end()
                last = max((e.start() for e in _EQUALS.finditer(text, begin, run_end)), default=-1)
                ask_at = max((q.start() for q in _ASK.finditer(text, begin, run_end) if q.start() < last), default=-1)
            if not (name.startswith("www.") or name in hosts or name.rsplit(".", 1)[1] in _ZONES or ask_at >= begin):
                continue
        rest = _TAIL.match(text, begin).group(0) if _BREAK.match(text, begin) else ""
        path = rest.rstrip(AFTER)
        if not path or _SLASH.fullmatch(path):
            path = ""                            # «https://site/» - пути нет, текст прежний
            if host == whole:
                continue
        out += [text[done:m.start()], m.group(1) or "", host, rest[len(path):] if path else ""]
        done = at = begin + (len(rest) if path else 0)
    return "".join(out) + text[done:] if out else text


def clean_text(text: str, hosts: frozenset[str] = frozenset()) -> str:
    # Половинка символа (обрезанный эмодзи) не кодируется в UTF-8 и сорвала бы всю запись.
    text = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return cut_links(text, hosts)


def clean_file(text: str, hosts: frozenset[str] = frozenset()) -> str:
    if _ABSOLUTE.search(text):
        text = [p for p in _SLASH.split(text) if p][-1:]
        text = text[0] if text else ""
    return clean_text(text, hosts)


def clean_domain(text: str) -> str:
    text = clean_text(text)
    m = _LINK.match(text)
    if m and m.group(1):
        text = text[m.end():]
    return _LOGIN.sub("", _BREAK.split(text, maxsplit=1)[0])


def conform(record: dict, hosts: frozenset[str] = frozenset()) -> dict:
    """Запись по списку `FIELDS`. Всё изменённое и всё пропущенное названо в самой записи."""
    altered: list[str] = []
    omitted: list[str] = []

    def scalar(value: Any, kind: str, path: str) -> Any:
        if isinstance(value, float) and not math.isfinite(value):
            altered.append(path)
            return None
        if not isinstance(value, str):
            return value
        clean = (clean_file(value, hosts) if kind == "file" else clean_domain(value) if kind == "domain"
                 else clean_text(value, hosts))
        if clean != value:
            altered.append(path)
        return clean

    def walk(value: Any, spec: Any, path: str) -> Any:
        if value is None:
            return None
        if isinstance(spec, list) and isinstance(value, (list, tuple)):
            return [walk(v, spec[0], f"{path}[{i}]") for i, v in enumerate(value)]
        if isinstance(spec, dict) and isinstance(value, dict):
            out = {}
            for key, item in value.items():
                key = str(key)
                where = f"{path}.{key}" if path else key
                kind = spec.get(key) if "$keys" not in spec else (
                    "file" if re.fullmatch(spec["$files"], key) else "text" if re.fullmatch(spec["$keys"], key) else None)
                if kind is None:
                    omitted.append(clean_text(where)[:200])
                else:
                    out[key] = walk(item, kind, where)
            return out
        if isinstance(spec, str) and isinstance(value, (str, bool, int, float)):
            return scalar(value, spec, path)
        omitted.append(clean_text(path)[:200])
        return None

    out = walk({k: v for k, v in record.items() if k not in ("altered_fields", "omitted_fields")}, FIELDS, "")
    for name, new in (("altered_fields", altered), ("omitted_fields", omitted)):
        out[name] = list(dict.fromkeys([*(record.get(name) or []), *new]))
    return out
