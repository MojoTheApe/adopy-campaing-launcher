"""Pre-flight audit билдера: одна таблица правил для сервера и страницы (ACL-1819).

Каждая проверка описана ОДИН раз в `RULES`: id, подпись, серьёзность, поле, подсказка,
сторона (`client` — считает страница на каждую правку; `server` — нужен кабинет Meta,
считает `/publish-plan` через создателя кампаний) и уровень редактора. Таблица уезжает
на страницу как JSON (`export_rules`), а файл `preflight_rules.json` рядом проверяется
тестом на совпадение — расхождение таблицы и страницы невозможно.

Клиентские правила — чистые функции от «входа аудита» (`AuditInput`, см. ниже); точно
такие же написаны на JS в `report.html` (`cbPreflight`), и тест паритета гоняет одни и те
же фикстуры через обе реализации. Серверные правила не повторяют логику создателя:
`server_verdicts` зовёт его же куски (`resolve_page`, `resolve_pixel`, `TargetingResolver`,
`_check_forms`, чтение файлов, `_existing_differences`) и превращает их отказы в вердикты.

Аудит ничего не пишет в Meta: клиент пробного запуска создан без права записи, а здесь
нет ни одного POST.

Вердикт: {"rule": id, "status": ok|warning|error|unknown, "detail": str, "ads": [1-based]}.
`unknown` не блокирует: проверку не удалось выполнить (валюты нет в таблице, кабинет не
ответил) — об этом сказано на строке, а решение за человеком.
"""
from __future__ import annotations

import copy
import json
import re
import struct
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

#: Серьёзность правила — потолок: правило со severity=warning никогда не блокирует.
ERROR, WARNING, OK, UNKNOWN = "error", "warning", "ok", "unknown"

#: Правила, у которых `unknown` — свойство самих данных черновика (ссылка, размеры файлов, таблица валют), а не
#: «не прочитано в Meta». Любой другой `unknown` значит, что чтение не удалось: это не вердикт (ACL-2266, кэш).
LOCAL_UNKNOWN_RULES = frozenset({"link_tracking", "media_vertical", "budget_min"})

MAX_HEADLINE = 40
MAX_PRIMARY_VISIBLE = 125
AGE_MIN, AGE_MAX = 18, 65

#: Допустимые CTA по цели кампании и месту конверсии (ACL-1767). Единый список - в
#: `write_policy` (CTA_WEBSITE / CTA_FORM): тот же набор разрешает и политика записи.
#: Ключ `<цель>_instant_form` - список для лид-формы.
from src.fb_api import write_policy as _wp  # noqa: E402
from src.keitaro import fb_query as _fq  # noqa: E402

ALLOWED_CTA = {
    "leads": _wp.CTA_WEBSITE,
    "leads_instant_form": _wp.CTA_FORM,
}
DEFAULT_OBJECTIVE = "leads"
#: Версия iOS/Android: «14» или «14.0»; старт набора: «YYYY-MM-DDTHH:MM» (ACL-1767).
_OS_MIN_RE = r"^[0-9]{1,2}(\.[0-9]{1,2})?$"
_START_RE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}$"
#: ACL-3044 (from ACL-2465): a start that has passed moves to the next quarter hour at least 5 minutes ahead.
#: One pair of numbers for the server (`creator._moved_start`), this module and the page (`consts`).
START_MOVE_MARGIN_MIN = 5
START_MOVE_STEP_MIN = 15


def moved_start_wall(now: str) -> str:
    """Ориентир сдвинутого старта для страницы: настенное `now` + 1 + 5 минут, вверх до кратного 15 (ACL-3044).

    `now` и результат - «YYYY-MM-DDTHH:MM». У `now` нет секунд, а сервер округляет их вверх: +1 минута - это
    секунды текущей минуты. Наивная арифметика (без поясов и перевода часов): это «about», точное время считает
    сервер при Publish (`creator._moved_start`). JS-двойник - `cbPreflight.movedStartWall`.
    """
    t = datetime.strptime(now, "%Y-%m-%dT%H:%M") + timedelta(minutes=START_MOVE_MARGIN_MIN + 1)
    t += timedelta(minutes=(-t.minute) % START_MOVE_STEP_MIN)
    return t.strftime("%Y-%m-%dT%H:%M")


def _wall_ok(value: str) -> bool:
    """«YYYY-MM-DDTHH:MM» и настоящая дата и время (2026-02-30 - нет). Зеркало `wallOk` на странице."""
    if not re.fullmatch(_START_RE, value or ""):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        return False
    return True


def _passed_start_text(start: str, now: str) -> str:
    """Текст warning `start_time_valid` (ACL-3044); побайтно как у страницы."""
    m = moved_start_wall(now)
    return (f"Start {start[:10]} {start[11:]} has passed; Publish moves it to the next quarter hour at least "
            f"{START_MOVE_MARGIN_MIN} minutes ahead (about {m[:10]} {m[11:]})")

#: Минимальный дневной бюджет Meta по валюте кабинета, в единицах валюты (не в центах).
#: Meta не публикует полной таблицы по валютам (Marketing API: «bid and budget are at the
#: ad account currency's minimum denomination»), документирован лишь минимум в долларах
#: для показов — $1.00 в день. Поэтому в таблице ТОЛЬКО то, что подтверждено; валюта вне
#: таблицы даёт вердикт `unknown`, а не выдуманное число. Дополнять — по справке Ads Manager.
MIN_DAILY_BUDGET: dict[str, float] = {"USD": 1.00}
MIN_DAILY_BUDGET_SOURCE = ("Meta: minimum daily budget for impressions billing is 1.00 USD; "
                           "other currencies are not listed here and stay 'unknown'.")

#: ACL-1443: те же правила бюджета при lifetime - другая подпись и подсказка.
LIFETIME_TEXT = {
    "budget_set": {"label": "Lifetime budget", "hint": "enter a lifetime budget above zero"},
    "budget_min": {"label": "Budget is at least Meta's minimum for the whole period",
                   "hint": "raise the lifetime budget to Meta's minimum for the account currency times the number of days"},
}

#: Видео: потолок длины в секундах (Meta: до 241 минуты); дольше минуты Stories/Reels обрежут.
VIDEO_MAX_SECONDS = 241 * 60
VIDEO_STORY_SECONDS = 60
#: Вертикаль: соотношение сторон w/h не больше этого — считаем вертикальным (9:16 = 0.5625).
VERTICAL_MAX_RATIO = 0.6

_LINK_RE = r"^https://[^\s/?#:]+\.[^\s/?#:]+(:\d+)?([/?#]\S*)?$"
_TRACK_RE = r"\?[^#\s]*[^=&#\s]="
#: ACL-3124: detail of the link_tracking ERROR (same text on the page).
KEITARO_NO_MACROS = "this Keitaro link has another adset_id or ad_id"

JSON_PATH = Path(__file__).with_name("preflight_rules.json")


#: Разделы карточки (ACL-1990): карточка показывает разделы с одним статусом, а не
#: двадцать строк. Порядок = порядок разделов. «meta» — сама проверка плана с Meta:
#: в нём одна строка `plan_check`, которую страница добавляет сама (правила в таблице нет).
TOPICS: list[dict[str, str]] = [
    {"id": "account", "label": "Account & access"},
    {"id": "audience", "label": "Audience & targeting"},
    {"id": "budget", "label": "Budget"},
    {"id": "destination", "label": "Link & Instant Form"},
    {"id": "creative", "label": "Creatives & texts"},
    {"id": "names", "label": "Names & duplicates"},
    {"id": "meta", "label": "Meta plan check"},
]
TOPIC_IDS = [t["id"] for t in TOPICS]

#: ACL-3042: метки строки `plan_check`. «meta» — только настоящий ответ Graph API с ошибкой;
#: «acl» — план остановили наши правила или сама проверка (Meta его не оценивала).
#: Страница берёт тексты отсюда (consts.plan_check_text); новые виды отказа меток не добавляют.
PLAN_CHECK_TEXT: dict[str, str] = {"accepted": "Meta accepted the plan", "meta": "Meta refused the plan",
                                   "acl": "Plan check stopped"}

_TOPIC_OF = {
    "account_active": "account",
    "account_identity": "account",
    "page_ok": "account",
    "pixel_ok": "account",
    "form_active": "destination",
    "form_chosen": "destination",
    "link_https": "destination",
    "link_tracking": "destination",
    "country_set": "audience",
    "country_resolves": "audience",
    "language_resolves": "audience",
    "interests_resolve": "audience",
    "age_range": "audience",
    "media_chosen": "creative",
    "media_readable": "creative",
    "media_limits": "creative",
    "media_vertical": "creative",
    "primary_text": "creative",
    "headline": "creative",
    "headline_len": "creative",
    "feed_texts": "creative",
    "texts_stories_first": "creative",
    "primary_len": "creative",
    "cta_allowed": "creative",
    "budget_set": "budget",
    "budget_min": "budget",
    "ad_names_unique": "names",
    "existing_diffs": "names",
    # Правила из соседних задач (ACL-1896, 1776, 1771, 1774, 1767, 1768): на TEST9095 они стоят
    # вместе с этим PR, и без темы `_r()` падал KeyError — Check plan ломался целиком.
    "instagram_identity": "account",
    "form_template_privacy": "destination",
    "form_template_contacts": "destination",
    "form_terms": "destination",
    "interests_confirmed": "audience",
    "vertical_needs_main": "creative",
    "vertical_ratio": "creative",
    "texts_limit": "creative",
    "devices_consistent": "audience",
    "targeting_in_library": "audience",
    "start_time_valid": "budget",
    "end_time_valid": "budget",
    "schedule_valid": "budget",
    "adset_names_unique": "names",
    "adset_has_ads": "names",
}


def _r(rid: str, label: str, severity: str, side: str, hint: str, *, sel: str = "", level: str = "campaign",
       applies: str = "always", unit: str = "campaign") -> dict[str, Any]:
    return {"id": rid, "label": label, "severity": severity, "side": side, "hint": hint,
            "field": {"sel": sel, "level": level}, "applies": applies, "unit": unit, "topic": _TOPIC_OF.get(rid, "meta")}


#: Порядок = порядок строк в карточке. `applies`: always | website | instant_form.
RULES: list[dict[str, Any]] = [
    _r("account_active", "Ad account is active", ERROR, "server",
       "the profile has no access to the ad account, or the account is not active: check the Accounts page"),
    # ACL-3075: one account under two names (explicit name rule) whose map rows name different ad accounts.
    _r("account_identity", "One ad account in the account map", ERROR, "server",
       "this account is in the account map under two names with different ad accounts: keep one ad account "
       "in both rows (Accounts page), then press Check with Meta again"),
    _r("page_ok", "Facebook Page", ERROR, "server",
       "choose a Facebook Page in this campaign or use Automatic; Refresh pages to retry loading"),
    _r("instagram_identity", "Instagram account of the Page", ERROR, "server",
       "the ad is set for Instagram placements: in Ads Manager press 'Use Facebook Page' for this Page "
       "(or connect an Instagram account), then press Check with Meta again; or choose Manual Facebook-only placements"),
    _r("pixel_ok", "Pixel for conversions", ERROR, "server",
       "website conversions need a pixel: choose it in the Pixel field of this campaign "
       "(Automatic works only when the ad account has exactly one)", sel=".cb-pixel-select",
       applies="website"),
    _r("form_active", "Instant Form of the Page", ERROR, "server",
       "pick an ACTIVE form of this Page (Refresh forms)", sel=".cb-form-select", level="ad",
       applies="instant_form", unit="ad"),
    _r("form_chosen", "Instant Form chosen", ERROR, "client",
       "choose one of the Page's forms or a template in the ad", sel=".cb-form-select", level="ad",
       applies="instant_form", unit="ad"),
    _r("form_template_privacy", "Form template: privacy policy URL (https)", ERROR, "client",
       "the template needs a privacy policy URL that starts with https://", sel=".cb-form-template-select",
       level="ad", applies="instant_form", unit="ad"),
    _r("form_template_contacts", "Form template: a contact field", ERROR, "client",
       "the template needs at least one contact field (name, email or phone)",
       sel=".cb-form-template-select", level="ad", applies="instant_form", unit="ad"),
    _r("form_terms", "Lead Ads terms accepted on the Page", ERROR, "server",
       "accept the Lead Ads terms for this Page in Meta (the robot never accepts them), then check again",
       applies="instant_form"),
    _r("country_set", "Country", ERROR, "client", "pick the country in the account",
       sel="", level="campaign"),
    _r("country_resolves", "Country found in Meta targeting", ERROR, "server",
       "Meta found no exact match for the country: check its name or ISO code"),
    _r("language_resolves", "Language found in Meta targeting", WARNING, "server",
       "Meta has no match for the language: the ad set runs without it; "
       "pick the language from the list to restrict the audience",
       sel='[name$="_language"]', level="adset"),
    _r("interests_resolve", "Detailed targeting found in Meta", ERROR, "server",
       "Meta found no exact match for some terms: pick one of the candidates or fix the term in the library",
       sel=".cb-targeting-search", level="adset"),
    _r("interests_confirmed", "Detailed targeting picks confirmed", ERROR, "server",
       "Meta has only a near match for some terms: Confirm the pick in Check with Meta (it is remembered)",
       sel=".cb-targeting-search", level="adset"),
    _r("targeting_in_library", "Targeting is in the Target library", WARNING, "client",
       "not in the Target library, so the build runs without detailed targeting: pick a target from the list "
       "or add this one in Target library", sel=".cb-targeting-search", level="adset"),
    _r("link_https", "Link https://", ERROR, "client", "enter the website URL, starting with https://",
       sel='input[name="tracking_link"]', level="campaign", applies="website"),
    _r("link_tracking", "Tracking parameters in the link", ERROR, "client",
       "a Keitaro link needs adset_id={{adset.id}} and ad_id={{ad.id}}; other links: no ?key=value parameters,"
       " clicks may not be attributed",
       sel='input[name="tracking_link"]', level="campaign", applies="website"),
    _r("media_chosen", "Media chosen", ERROR, "client", "choose a file in each ad",
       sel=".cb-creative-search", level="ad", unit="ad"),
    _r("media_readable", "Media file exists and is readable", ERROR, "server",
       "the file is missing, empty or unreadable: choose another file",
       sel=".cb-creative-search", level="ad", unit="ad"),
    _r("media_limits", "Media within Meta limits", ERROR, "server",
       "file type, size (image 30 MB, video 4096 MB) or video length is over the limit",
       sel=".cb-creative-search", level="ad", unit="ad"),
    _r("media_vertical", "Vertical file for Stories and Reels", WARNING, "server",
       "no 9:16 or square Stories / Reels file: without one Facebook crops the picture itself",
       sel=".cb-creative-search", level="ad", unit="ad"),
    _r("vertical_needs_main", "Main file next to the Stories / Reels file", ERROR, "client",
       "choose the main (1:1 or 4:5) file too, or clear the Stories / Reels file",
       sel=".cb-creative-search", level="ad", unit="ad"),
    _r("vertical_ratio", "Aspect ratios: main 1:1 or 4:5, Stories / Reels 9:16 or 1:1", WARNING, "server",
       "other ratios publish; Meta crops or pads them per placement. Use a 1:1 or 4:5 main file and a 9:16 or 1:1 "
       "Stories / Reels file, both images or both videos (an image with a video is an error)",
       sel=".cb-vertical-search", level="ad", unit="ad"),
    _r("texts_limit", "Up to 5 texts per field", ERROR, "client",
       "an ad takes up to 5 primary texts, 5 headlines and 5 descriptions: remove the extra ones",
       sel=".cb-adtitle-search", level="ad", unit="ad"),
    _r("primary_text", "Primary text", WARNING, "client",
       "no primary text: the ad runs without it (fine for a headline-only or text-free ad)",
       sel=".cb-adtitle-search", level="ad", unit="ad"),
    _r("headline", "Headline", WARNING, "client",
       "no headline: the ad runs without it (fine for a primary-text-only or text-free ad)",
       sel=".cb-adtitle-search", level="ad", unit="ad"),
    _r("headline_len", "Headline up to 40 characters", WARNING, "client",
       "a longer headline may be cut off", sel=".cb-adtitle-search", level="ad", unit="ad"),
    # ACL-3121: never an error. A Website ad with several texts and no headline goes out like Ads Manager sends it.
    _r("feed_texts", "Instant Form ad without a headline", WARNING, "client",
       "Instant Form ad with several texts and a Stories / Reels file has no headline: the ad goes out with no "
       "headline (Meta shows none). Add a headline if the ad needs one",
       sel=".cb-adtitle-search", level="ad", unit="ad"),
    _r("texts_stories_first", "Some placements show only the first texts", WARNING, "client",
       "Stories / Reels show only primary text 1 and headline 1; the other texts go to Feed placements. With only "
       "Feed or only Stories / Reels placements selected, the ad goes with primary text 1, headline 1 and "
       "description 1",
       sel=".cb-adtitle-search", level="ad", unit="ad"),
    _r("primary_len", "Text visible in full (up to 125)", WARNING, "client",
       "after 125 characters the text is folded behind 'See more'",
       sel=".cb-adtitle-search", level="ad", unit="ad"),
    _r("cta_allowed", "CTA allowed for the objective", ERROR, "client",
       "choose a call to action that the objective accepts", sel="", level="ad", unit="ad"),
    _r("budget_set", "Daily budget", ERROR, "client", "enter a daily budget above zero",
       sel='[name$="_budget"]', level="campaign"),
    _r("budget_min", "Budget is at least Meta's minimum", ERROR, "server",
       "raise the daily budget to Meta's minimum for the account currency",
       sel='[name$="_budget"]', level="campaign"),
    _r("age_range", "Age 18-65", ERROR, "client", "age must be between 18 and 65, and min not above max",
       sel='[name$="_age"]', level="adset"),
    _r("devices_consistent", "Devices and OS version fit together", ERROR, "client",
       "iOS and Android are mobile only (not desktop only), and a minimum version needs iOS or Android "
       "and looks like 14 or 14.0", sel='[name$="_os"]', level="adset"),
    _r("start_time_valid", "Start time", ERROR, "client",
       "enter the start as date and time; a start that has passed is moved to the next quarter hour "
       "at least 5 minutes ahead",
       sel='[name$="_start_time"]', level="adset"),
    _r("end_time_valid", "End time (lifetime budget)", ERROR, "client",
       "a lifetime budget needs an end date and time after the start, not in the past (ad account time zone)",
       sel='[name$="_end_time"]', level="campaign"),
    _r("schedule_valid", "Ad schedule", ERROR, "client",
       "a schedule needs a lifetime budget and at least one selected hour",
       sel='[name$="_schedule"]', level="campaign"),
    _r("ad_names_unique", "Ad names are unique", WARNING, "client",
       "ads with the same creative file and the same text get '2', '3'... added to their names",
       sel=".cb-adtitle-search", level="ad", unit="ad"),
    _r("adset_names_unique", "Ad set names are unique", WARNING, "client",
       "ad sets with the same name get '2', '3'... added to the later names",
       sel=".cb-adset-name", level="adset"),
    _r("adset_has_ads", "Every ad set has an ad", ERROR, "client",
       "add an ad to the ad set or remove the ad set", sel="", level="ad"),
    _r("existing_diffs", "Campaign name is free, or gets a copy 1, copy 2 counter", ERROR, "server",
       "if a campaign with this name is already on the ad account, the robot publishes a copy named "
       "'NAME copy 1', 'NAME copy 2' ... (the campaign and its ad sets); an error only when the name is "
       "too long or the copy number cannot be told: rename the campaign"),
]
RULE_BY_ID = {r["id"]: r for r in RULES}
CLIENT_IDS = [r["id"] for r in RULES if r["side"] == "client"]
SERVER_IDS = [r["id"] for r in RULES if r["side"] == "server"]


def export_rules() -> dict[str, Any]:
    """Всё, что нужно странице: правила и константы (без логики)."""
    return {
        "version": 1,
        "rules": RULES,
        "topics": TOPICS,
        "consts": {"max_headline": MAX_HEADLINE, "max_primary_visible": MAX_PRIMARY_VISIBLE,
                   "age_min": AGE_MIN, "age_max": AGE_MAX, "allowed_cta": {k: list(v) for k, v in ALLOWED_CTA.items()},
                   "default_objective": DEFAULT_OBJECTIVE, "link_re": _LINK_RE, "track_re": _TRACK_RE,
                   # ACL-3124: the Facebook query a Keitaro link must carry (publish adds the missing pairs).
                   "fb_query": _fq.FB_QUERY, "fb_pairs": [list(p) for p in _fq.FB_PAIRS],
                   "tracker_re": _fq.TRACKER_RE, "keitaro_no_macros": KEITARO_NO_MACROS,
                   "os_min_re": _OS_MIN_RE, "os_versions": {k: list(v) for k, v in _wp.OS_VERSIONS.items()},
                   "start_re": _START_RE, "max_texts": MAX_TEXTS,
                   # ACL-1443: подписи правил бюджета при lifetime (страница подставляет их вместо daily).
                   "lifetime_text": LIFETIME_TEXT,
                   # ACL-3044: прошедший старт - ближайшая четверть часа не раньше now + 5 минут.
                   "start_move_margin_min": START_MOVE_MARGIN_MIN, "start_move_step_min": START_MOVE_STEP_MIN,
                   # ACL-3042: метки строки «Meta plan check».
                   "plan_check_text": PLAN_CHECK_TEXT},
    }


def export_json() -> str:
    return json.dumps(export_rules(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def load_json() -> dict[str, Any]:
    return json.loads(JSON_PATH.read_text(encoding="utf-8"))


# ───────────────────────── клиентские правила ─────────────────────────
#
# Вход аудита (одна кампания; ACL-1768: наборы - `ad_sets`, плоский вход = один набор):
#   {"destination": "website"|"instant_form", "objective": "leads", "link": str, "country": str,
#    "budget": number|None, "age_min": int, "age_max": int,
#    "ads": [{"name": str, "file": str, "form_id": str, "template": {"privacy_url": str, "contact_fields": [str]}|None, "body": str, "headline": str, "cta": str,
#             ACL-1774 (необязательные): "bodies": [str], "headlines": [str], "descriptions": [str],
#             ACL-3279 (необязательные): "body_fields": [str], "headline_fields": [str] - по полям 1-5 с пустыми,
#             только для номера строки в заметках о длине,
#             "vertical_file": str, ACL-3080: "typed": bool (тексты набраны в карточке, режим Type)}],
#    ACL-3080 (необязательный, набор): "placement_one_group": bool - ручные площадки только Feed или только
#    Stories / Reels (у ленты не будет второго правила).
#    ACL-3047 (необязательный, набор): "placement_auto": bool - площадки Advantage+ (`mode == "advantage_plus"`;
#    пусто = прежний полный ручной список, не auto). С auto или одной группой вертикальный файл не уходит.
#    Набор (необязательное): "targeting_missing": str - выбранный таргет, которого нет в Target library.
#    ACL-1767 (необязательные): "os": "All"|"iOS"|"Android", "device": ""|"mobile"|"desktop",
#    "os_min": str, "start_time": "YYYY-MM-DDTHH:MM", "now": "YYYY-MM-DDTHH:MM" (часы страницы)}
#    ACL-1443 (необязательные, уровень кампании): "budget_type": "daily"|"lifetime" (нет = daily),
#    "start_time"/"end_time": "YYYY-MM-DDTHH:MM" (при lifetime; пояс команды, ACL-1448; "now" - в том же поясе), "schedule": [{"days","start_minute","end_minute"}]

def _multi_text(a: dict) -> bool:
    """Больше одного разного текста/заголовка/описания (Meta: это Dynamic Creative, идёт отдельным набором (Dynamic Creative, ACL-1774))."""
    return any(len(_distinct(a.get(k))) > 1 for k in ("bodies", "headlines", "descriptions"))


def _vertical_used(a: dict, st: dict) -> bool:
    """ACL-3047: вертикальный файл реально уходит в Meta (`creator._drop_unused_pair_file`).

    С площадками Advantage+ или ручными одной группы лишний файл пары снимается - объявление однофайловое.
    `vertical_needs_main` читает сырое поле: вертикальный файл без основного - по-прежнему ошибка.
    """
    return bool(_s(a.get("vertical_file"))) and not st.get("placement_auto") and not st.get("placement_one_group")


def _feed_missing_text(a: dict, st: dict) -> bool:
    """Instant Form: несколько текстов с вертикальным файлом, а заголовка нет (уходит один пустой заголовок).

    ACL-3121: Website больше не блокируется (ни с вертикальным файлом, ни в наборе из 2+ объявлений) - лента уходит
    с одним пустым заголовком с обеими метками, как Ads Manager (HAR ACL-2584). Instant Form - прежнее предупреждение.
    ACL-2474: без основного текста, но с заголовком Meta принимает (живой прогон 08.11) - это предупреждение `primary_text`.
    """
    if _dest_of(st) != "instant_form" or not (_multi_text(a) and _vertical_used(a, st)):
        return False
    has_title = bool(_s(a.get("headline"))) or bool(_distinct(a.get("headlines")))
    return not has_title


def _stories_first(a: dict, st: dict) -> bool:
    """ACL-3080 (Q4): часть площадок покажет только первые тексты.

    Несколько текстов И размеченная лента (вертикальный файл, Instant Form или Website-набор из 2+ объявлений):
    Stories / Reels берут текст 1 и заголовок 1, а при ручных площадках одной группы объявление уходит только
    с первыми текстами (`creator._first_texts_only`). Одно Website-объявление в наборе - Dynamic Creative, без заметки.
    """
    if not _multi_text(a):
        return False
    return _vertical_used(a, st) or _dest_of(st) == "instant_form" or len(st.get("ads") or []) > 1


def _feed_texts_verdict(inp: dict) -> dict[str, Any]:
    """ACL-2584: Instant Form без заголовка с несколькими текстами - предупреждение (один пустой заголовок, HAR).

    ACL-3121: Website - никогда (ни ошибки, ни предупреждения); единственная заметка там - серая `texts_stories_first`.
    """
    ads = [n for _si, n, st, ad in _numbered(inp) if _feed_missing_text(ad, st)]
    if not ads:
        return _v("feed_texts", OK)
    return _v("feed_texts", WARNING, "Ad " + ", ".join(map(str, ads)), ads)


def _s(v: Any) -> str:
    return str(v if v is not None else "").strip()


def _v(rule: str, status: str, detail: str = "", ads: list[int] | None = None,
       sets: list[int] | None = None) -> dict[str, Any]:
    out = {"rule": rule, "status": status, "detail": detail, "ads": list(ads or [])}
    if sets:
        # ACL-1768: у кампании с несколькими наборами - какие наборы (1-based); иначе ключа нет.
        out["sets"] = list(sets)
    return out


#: Сколько текстов каждого вида допускает одно объявление (ACL-1774; справочник Graph).
MAX_TEXTS = _wp.ASSET_FEED_MAX_TEXTS


def _distinct(items: Any) -> list[str]:
    """Непустые тексты без повторов (пробелы не в счёт) — как на сервере (`creator._unique`)."""
    out: list[str] = []
    seen: set[str] = set()
    for x in items if isinstance(items, list) else []:
        key = "".join(_s(x).split())
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def applies(rule: dict[str, Any], destination: str) -> bool:
    a = rule["applies"]
    return a == "always" or a == destination


def audit_sets(inp: dict[str, Any]) -> list[dict[str, Any]]:
    """Наборы входа аудита. Старый плоский вход (без `ad_sets`) - один набор (ACL-1768)."""
    given = inp.get("ad_sets")
    if isinstance(given, list) and given:
        return given
    flat = {k: inp.get(k) for k in ("name", "destination", "age_min", "age_max", "os", "device", "os_min",
                                     "start_time", "targeting_missing", "ads")}
    return [flat]


def _dest_of(a_set: dict[str, Any]) -> str:
    return "instant_form" if _s(a_set.get("destination")) == "instant_form" else "website"


def campaign_dests(inp: dict[str, Any]) -> set[str]:
    """Какие места конверсии есть среди наборов: по ним правила показываются или нет."""
    return {_dest_of(x) for x in audit_sets(inp)}


def _numbered(inp: dict[str, Any]) -> list[tuple[int, int, dict[str, Any], dict[str, Any]]]:
    """(номер набора 1-based, сквозной номер объявления 1-based, набор, объявление)."""
    out = []
    n = 0
    for si, st in enumerate(audit_sets(inp), start=1):
        first: dict[str, Any] | None = None  # ACL-2406: Ad 1 of each ad set
        for ad in st.get("ads") or []:
            n += 1
            if first is None:
                first = ad
            else:
                ad = shared_headline_ad(ad, first)
            out.append((si, n, st, ad))
    return out


def shared_headline_ad(ad: dict[str, Any], first: dict[str, Any]) -> dict[str, Any]:
    """ACL-2406: объявление 2+ берёт заголовок и описание у объявления 1 (свои поля не читаются).

    Зеркало `sharedHeadlineAd` в report.html. Ad 1 задаёт их по Primary text 1; у объявления 2+
    остаются только его тексты (`bodies`, `body`).
    """
    out = dict(ad)
    out["shared_headline"] = True
    if first.get("typed"):
        # ACL-3080: Ad 1 в режиме Type отдаёт ВСЕ свои заголовки и описания (как `share_first_headline`).
        out["headlines"] = [_s(x) for x in (first.get("headlines") or []) if _s(x)]
        out["descriptions"] = [_s(x) for x in (first.get("descriptions") or []) if _s(x)]
        out["headline"] = out["headlines"][0] if out["headlines"] else ""
        return out
    head = _s(first.get("headline"))
    out["headline"] = head
    out["headlines"] = [head] if head else []
    out["descriptions"] = list(first.get("descriptions") or [])[:1]
    return out


def _per_ad(rule: str, inp: dict, bad, status: str = ERROR, only_dest: str = "") -> dict[str, Any]:
    ads = [n for _si, n, st, ad in _numbered(inp)
           if (not only_dest or _dest_of(st) == only_dest) and bad(ad, st)]
    return _v(rule, status if ads else OK, ("Ad " + ", ".join(map(str, ads))) if ads else "", ads)


def _lines(a: dict[str, Any], many: str, one: str) -> list[str]:
    """ACL-3123: the text lines that go to Meta (`bodies`/`headlines`); an input without a list uses `body`/`headline`.

    ACL-3279: `body_fields`/`headline_fields` keep blank fields in place, so a line number is the field number."""
    vals = a.get(one + "_fields") or a.get(many)
    return [_s(x) for x in vals] if isinstance(vals, list) and vals else [_s(a.get(one))]


def _per_ad_lines(rule: str, inp: dict, lines_of, limit: int, noun: str, status: str = WARNING) -> dict[str, Any]:
    """ACL-3123: like `_per_ad`, but names the long lines: "Ad 1: primary text 2, 4; Ad 2".

    Line 1 alone keeps the old detail ("Ad 1, 2"). Mirror of `perAdLines` on the page."""
    bad: list[tuple[int, list[int]]] = []
    for _si, n, st, ad in _numbered(inp):
        lines = lines_of(ad, st)
        long = [k for k, line in enumerate(lines or [], start=1) if len(line) > limit]
        if long:
            bad.append((n, long))
    if not bad:
        return _v(rule, OK)
    ads = [n for n, _ in bad]
    if all(long == [1] for _, long in bad):
        return _v(rule, status, "Ad " + ", ".join(map(str, ads)), ads)
    parts = [f"Ad {n}" if long == [1] else f"Ad {n}: {noun} " + ", ".join(map(str, long)) for n, long in bad]
    return _v(rule, status, "; ".join(parts), ads)


def _per_set(rule: str, inp: dict, check) -> dict[str, Any]:
    """Правило уровня набора: `check(набор)` -> код ошибки или пустая строка."""
    bad: list[tuple[int, str]] = []
    for si, st in enumerate(audit_sets(inp), start=1):
        code = check(st)
        if code:
            bad.append((si, code))
    if not bad:
        return _v(rule, OK)
    if len(audit_sets(inp)) == 1:
        return _v(rule, ERROR, bad[0][1])
    return _v(rule, ERROR, "Ad set " + ", ".join(str(i) for i, _ in bad), sets=[i for i, _ in bad])


def _per_set_graded(rule: str, inp: dict, check) -> dict[str, Any]:
    """Правило уровня набора с ошибкой ИЛИ предупреждением (ACL-3044): `check(набор)` -> "" | (статус, текст).

    Есть ошибка - ERROR как у `_per_set` (один набор - код; несколько - «Ad set …» и `sets`).
    Иначе есть предупреждение - WARNING: один набор - текст; несколько - «Ad set N: текст; …» и `sets`.
    Зеркало `perSetGraded` на странице.
    """
    sets = audit_sets(inp)
    graded = [(si, check(st)) for si, st in enumerate(sets, start=1)]
    errors = [(si, g[1]) for si, g in graded if g and g[0] == ERROR]
    warns = [(si, g[1]) for si, g in graded if g and g[0] == WARNING]
    if errors:
        if len(sets) == 1:
            return _v(rule, ERROR, errors[0][1])
        return _v(rule, ERROR, "Ad set " + ", ".join(str(i) for i, _ in errors), sets=[i for i, _ in errors])
    if warns:
        if len(sets) == 1:
            return _v(rule, WARNING, warns[0][1])
        return _v(rule, WARNING, "; ".join(f"Ad set {i}: {t}" for i, t in warns), sets=[i for i, _ in warns])
    return _v(rule, OK)


def unique_adset_names(names: list[str]) -> list[tuple[str, int]]:
    """ACL-3049: имена наборов кампании без повторов, как у объявлений (ACL-2538) и кампаний (ACL-2250).

    Повтор (без учёта регистра, пробелы по краям не в счёт; пустое имя - тоже имя) у более позднего набора
    получает " 2", " 3"...; номер не занимает имя, которое уже есть у другого набора. Возвращает
    (итоговое имя, номер первого набора с таким именем - 0, если набор не переименован). Номера 1-based.
    Зеркало `uniqueAdsetNames` на странице; сервер (`creator.plan_from_draft`) зовёт эту же функцию.
    """
    clean = [str(n or "").strip() for n in names]
    first: dict[str, int] = {}
    for i, nm in enumerate(clean, start=1):
        first.setdefault(nm.casefold(), i)
    used = {nm.casefold() for nm in clean}
    counts: dict[str, int] = {}
    out: list[tuple[str, int]] = []
    for i, nm in enumerate(clean, start=1):
        key = nm.casefold()
        if first[key] == i:
            out.append((nm, 0))
            continue
        n = counts.get(key, 1)
        while True:
            n += 1
            cand = f"{nm} {n}".strip()
            if cand.casefold() not in used:
                break
        counts[key] = n
        used.add(cand.casefold())
        out.append((cand, first[key]))
    return out


def adset_rename_note(index: int, new_name: str, first: int, *, future: bool = True) -> str:
    """Одна фраза для страницы (будущее время) и сервера (прошедшее): сверка не расходится."""
    return (f"Ad set {index} {'will be named' if future else 'named'} '{new_name}' "
            f"because Ad set {first} has the same name")


def evaluate_client(inp: dict[str, Any]) -> list[dict[str, Any]]:
    """Клиентские вердикты в порядке таблицы. Зеркало `cbPreflight.evaluate` в report.html.

    ACL-1768: правила уровня набора считаются на КАЖДЫЙ набор (`inp["ad_sets"]`); плоский
    вход прежней формы - один набор, вердикты те же.
    """
    sets = audit_sets(inp)
    dests = campaign_dests(inp)
    out: list[dict[str, Any]] = []
    lifetime = _s(inp.get("budget_type")).lower() == "lifetime"
    start_value = _s(inp.get("start_time")) if lifetime else ""
    link = _s(inp.get("link"))
    link_ok = bool(re.match(_LINK_RE, link, re.I))
    for rule in RULES:
        if rule["side"] != "client" or not (rule["applies"] == "always" or rule["applies"] in dests):
            continue
        rid = rule["id"]
        if rid == "form_chosen":
            out.append(_per_ad(rid, inp, lambda a, st: not _s(a.get("form_id")) and not a.get("template"), only_dest="instant_form"))
        elif rid == "form_template_privacy":
            out.append(_per_ad(rid, inp, lambda a, st: bool(a.get("template"))
                               and not re.match(_LINK_RE, _s((a.get("template") or {}).get("privacy_url")), re.I),
                               only_dest="instant_form"))
        elif rid == "form_template_contacts":
            out.append(_per_ad(rid, inp, lambda a, st: bool(a.get("template"))
                               and not (a.get("template") or {}).get("contact_fields"),
                               only_dest="instant_form"))
        elif rid == "country_set":
            out.append(_v(rid, OK if _s(inp.get("country")) else ERROR))
        elif rid == "link_https":
            if not link:
                out.append(_v(rid, ERROR, "empty"))
            elif not link_ok:
                out.append(_v(rid, ERROR, "not_https"))
            else:
                out.append(_v(rid, OK))
        elif rid == "link_tracking":
            if not link_ok:
                out.append(_v(rid, UNKNOWN, "no_valid_link"))
            elif _fq.is_keitaro_link(link):
                # ACL-3124: publish adds the missing pairs itself; only a foreign adset_id / ad_id blocks.
                fixed = _fq.with_fb_query(link)
                out.append(_v(rid, OK) if _fq.has_fb_macros(fixed) else _v(rid, ERROR, KEITARO_NO_MACROS))
            else:
                out.append(_v(rid, OK if re.search(_TRACK_RE, link) else WARNING))
        elif rid == "media_chosen":
            out.append(_per_ad(rid, inp, lambda a, st: not _s(a.get("file"))))
        elif rid == "vertical_needs_main":
            out.append(_per_ad(rid, inp, lambda a, st: bool(_s(a.get("vertical_file"))) and not _s(a.get("file"))))
        elif rid == "texts_limit":
            out.append(_per_ad(rid, inp, lambda a, st: any(
                len(_distinct(a.get(k))) > MAX_TEXTS for k in ("bodies", "headlines", "descriptions"))))
        elif rid == "primary_text":
            out.append(_per_ad(rid, inp, lambda a, st: not _s(a.get("body")), WARNING))
        elif rid == "headline":
            out.append(_per_ad(rid, inp, lambda a, st: not a.get("shared_headline") and not _s(a.get("headline")), WARNING))
        elif rid == "headline_len":
            out.append(_per_ad_lines(rid, inp, lambda a, st: [] if a.get("shared_headline") else _lines(
                a, "headlines", "headline"), MAX_HEADLINE, "headline"))
        elif rid == "feed_texts":
            out.append(_feed_texts_verdict(inp))
        elif rid == "texts_stories_first":
            out.append(_per_ad(rid, inp, _stories_first, WARNING))
        elif rid == "primary_len":
            out.append(_per_ad_lines(rid, inp, lambda a, st: _lines(a, "bodies", "body"), MAX_PRIMARY_VISIBLE,
                                     "primary text"))
        elif rid == "cta_allowed":
            objective = _s(inp.get("objective")).lower() or DEFAULT_OBJECTIVE

            def cta_bad(a, st, objective=objective):
                key = objective + ("_instant_form" if _dest_of(st) == "instant_form" else "")
                return (_s(a.get("cta")) or "LEARN_MORE") not in ALLOWED_CTA.get(key, ())
            out.append(_per_ad(rid, inp, cta_bad))
        elif rid == "budget_set":
            b = inp.get("budget")
            try:
                good = b is not None and b != "" and float(b) > 0
            except (TypeError, ValueError):
                good = False
            out.append(_v(rid, OK if good else ERROR, "" if good or not lifetime else "lifetime"))
        elif rid == "end_time_valid":
            def end_bad():
                if not lifetime:
                    return ""
                end, now = _s(inp.get("end_time")), _s(inp.get("now"))
                if not end:
                    return "required"
                if not re.fullmatch(_START_RE, end):
                    return "format"
                if start_value and re.fullmatch(_START_RE, start_value) and end <= start_value:
                    return "before_start"
                if re.fullmatch(_START_RE, now) and end[:10] < now[:10]:
                    return "past"
                # ACL-3044: прошедший старт уйдёт сдвинутым; конец не позже сдвинутого - ошибка.
                # Конец, уже прошедший (до минуты), называется `past`, как на сервере (R7).
                if start_value and re.fullmatch(_START_RE, start_value) and _wall_ok(now) and start_value <= now:
                    if end <= now:
                        return "past"
                    if end <= moved_start_wall(now):
                        return "before_moved_start"
                return ""
            code = end_bad()
            out.append(_v(rid, ERROR if code else OK, code))
        elif rid == "schedule_valid":
            code = ""
            raw = inp.get("schedule")
            if raw:
                if not lifetime:
                    code = "needs_lifetime"
                elif not isinstance(raw, list) or all(isinstance(w, dict) and not w.get("days") for w in raw):
                    code = "empty"
                elif any(_wp.schedule_window_problem(w, with_tz=False) for w in raw):
                    code = "bad_window"
            out.append(_v(rid, ERROR if code else OK, code))
        elif rid == "age_range":
            def age_bad(st):
                try:
                    lo, hi = int(st.get("age_min")), int(st.get("age_max"))
                    return "" if AGE_MIN <= lo <= AGE_MAX and AGE_MIN <= hi <= AGE_MAX and lo <= hi else "range"
                except (TypeError, ValueError):
                    return "range"
            out.append(_per_set(rid, inp, age_bad))
        elif rid == "devices_consistent":
            def dev_bad(st):
                os_ = _s(st.get("os")).lower() or "all"
                dev, ver = _s(st.get("device")).lower(), _s(st.get("os_min"))
                mobile = os_ in ("ios", "android")
                if mobile and dev == "desktop":
                    return "mobile_os_desktop"
                if ver and not mobile:
                    return "version_needs_os"
                if ver and not (re.fullmatch(_OS_MIN_RE, ver) and _wp.os_version_ok(os_, ver)):
                    return "bad_version"
                return ""
            out.append(_per_set(rid, inp, dev_bad))
        elif rid == "start_time_valid":
            now = _s(inp.get("now"))

            def start_bad(st, now=now):
                # ACL-1443: при lifetime старт общий на кампанию и обязателен; он главнее старта набора.
                stt = (start_value or _s(st.get("start_time"))) if lifetime else _s(st.get("start_time"))
                if not stt:
                    return (ERROR, "required") if lifetime else ""
                if not re.fullmatch(_START_RE, stt):
                    return (ERROR, "format")
                # ACL-3044: прошедший (до минуты, как `<=` сервера) старт не ошибка: Publish сдвинет его вперёд.
                if _wall_ok(now) and stt <= now:
                    return (WARNING, _passed_start_text(stt, now))
                return ""
            out.append(_per_set_graded(rid, inp, start_bad))
        elif rid == "ad_names_unique":
            # ACL-2538: the same file + same text twice is not an error: the creator names the
            # later ads "Name 2", "Name 3"... (inside a set), so this is a note, not a block.
            later: list[int] = []
            notes: list[str] = []
            for si, st in enumerate(sets, start=1):
                first: dict[str, int] = {}
                counts: dict[str, int] = {}
                for s1, n, _s2, ad in _numbered(inp):
                    if s1 != si:
                        continue
                    nm = _s(ad.get("name"))
                    if not nm:
                        continue
                    if nm not in first:
                        first[nm] = n
                        continue
                    counts[nm] = counts.get(nm, 1) + 1
                    later.append(n)
                    notes.append(f"Ad {n} will be named '{nm} {counts[nm]}' because Ad {first[nm]} has the "
                                 "same creative and text")
            out.append(_v(rid, WARNING if later else OK, "; ".join(notes), later))
        elif rid == "adset_names_unique":
            # ACL-3049: повтор имени набора - не ошибка: сервер назовёт поздние "Имя 2", "Имя 3"...
            fallback = _s(inp.get("campaign_name")) or "Ad set"
            renamed = unique_adset_names([_s(st.get("name")) or fallback for st in sets])
            later = [i for i, (_n, f) in enumerate(renamed, start=1) if f]
            notes = [adset_rename_note(i, n, f) for i, (n, f) in enumerate(renamed, start=1) if f]
            out.append(_v(rid, WARNING if later else OK, "; ".join(notes), sets=later))
        elif rid == "targeting_in_library":
            lost = [(si, _s(st.get("targeting_missing"))) for si, st in enumerate(sets, start=1)
                    if _s(st.get("targeting_missing"))]
            if not lost:
                out.append(_v(rid, OK))
            elif len(sets) == 1:
                out.append(_v(rid, WARNING, lost[0][1]))
            else:
                out.append(_v(rid, WARNING, "; ".join(f"Ad set {si}: {name}" for si, name in lost),
                              sets=[si for si, _n in lost]))
        elif rid == "adset_has_ads":
            empty = [i + 1 for i, st in enumerate(sets) if not (st.get("ads") or [])]
            out.append(_v(rid, ERROR if empty else OK, ("Ad set " + ", ".join(map(str, empty))) if empty else "",
                          sets=empty))
    return out


# ───────────────────────── размеры медиа (без декодера) ─────────────────────────

def image_size(data: bytes) -> tuple[int, int] | None:
    """Ширина и высота PNG/GIF/JPEG по заголовку; иначе None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        w, h = struct.unpack("<HH", data[6:10])
        return w, h
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + length
    return None


def _boxes(data: bytes, start: int, end: int):
    i = start
    while i + 8 <= end:
        size, kind = struct.unpack(">I4s", data[i:i + 8])
        head = 8
        if size == 1 and i + 16 <= end:
            size = struct.unpack(">Q", data[i + 8:i + 16])[0]
            head = 16
        elif size == 0:
            size = end - i
        if size < head:
            return
        yield kind, i + head, min(i + size, end)
        i += size


def video_info(data: bytes) -> dict[str, float] | None:
    """Длина (с) и размеры кадра mp4/mov по moov/mvhd и trak/tkhd; иначе None."""
    info: dict[str, float] = {}
    for kind, a, b in _boxes(data, 0, len(data)):
        if kind != b"moov":
            continue
        for k2, a2, b2 in _boxes(data, a, b):
            if k2 == b"mvhd" and b2 - a2 >= 20:
                ver = data[a2]
                if ver == 1 and b2 - a2 >= 32:
                    scale, dur = struct.unpack(">IQ", data[a2 + 20:a2 + 32])
                else:
                    scale, dur = struct.unpack(">II", data[a2 + 12:a2 + 20])
                if scale:
                    info["seconds"] = dur / scale
            elif k2 == b"trak":
                for k3, a3, b3 in _boxes(data, a2, b2):
                    if k3 == b"tkhd" and b3 - a3 >= 84 and "width" not in info:
                        off = 88 if data[a3] == 1 else 76
                        if a3 + off + 8 <= b3:
                            w, h = struct.unpack(">II", data[a3 + off:a3 + off + 8])
                            if w and h:
                                w, h = w >> 16, h >> 16
                                # Матрица поворота: a, b — первые два числа 16.16. Поворот на
                                # 90/270 градусов (a = 0, |b| = 1) меняет ширину и высоту местами.
                                mo = a3 + (52 if data[a3] == 1 else 40)
                                a, b = struct.unpack(">ii", data[mo:mo + 8])
                                if a == 0 and abs(b) == 0x10000:
                                    w, h = h, w
                                info["width"], info["height"] = w, h
    return info or None


# ───────────────────────── серверные правила ─────────────────────────

def min_budget_for(currency: str) -> float | None:
    return MIN_DAILY_BUDGET.get((currency or "").strip().upper())


def _lifetime_min(put, creator: Any, plan: Any, facts: Any, minimum: float | None) -> None:
    days = creator.lifetime_days(plan)
    if minimum is None:
        put("budget_min", UNKNOWN, f"Meta's minimum for {facts.currency or 'this currency'} is not in our table")
    elif days is None:
        put("budget_min", UNKNOWN, "Not checked: the start and end time are needed to count the days")
    elif float(plan.lifetime_budget) < minimum * days:
        put("budget_min", ERROR, f"{plan.lifetime_budget:g} {facts.currency} is below the minimum "
                                 f"{minimum:g} {facts.currency} a day x {days} day{'s' if days != 1 else ''} "
                                 f"= {minimum * days:g} {facts.currency}")
    else:
        put("budget_min", OK)


def _item_text(item: dict) -> str:
    """Термин без находки: имя и кандидаты (или честное «кандидатов нет»)."""
    rows = item.get("candidates") or []
    cands = ("candidates: " + ", ".join(f"{c['name']} [{c['type']}]" for c in rows[:5])
             if rows else "no candidates")
    return f"'{item['term']}' not found ({cands})" + (f" - {item['reason']}" if item.get("reason") else "")


def server_verdicts(creator: Any, plan: Any, *, existing: list[dict] | None = None,
                    existing_checked: bool = False, files: dict[str, bytes] | None = None,
                    renamed: str = "", name_error: str = "") -> list[dict[str, Any]]:
    """Серверные вердикты кампании. Только чтения: ни одного POST (клиент без права записи).

    Каждая проверка независима — отказ одной не гасит остальные. Остановка Graph
    (лимит, блокировка) обрывает дальнейшие чтения: остальные вердикты `unknown`.
    """
    from src.fb_api import creator as cr
    from src.fb_api.graph import GraphError, GraphStop

    plan = copy.deepcopy(plan)
    dest = "instant_form" if plan.ad_sets and all(s.instant for s in plan.ad_sets) else "website"
    out: dict[str, dict[str, Any]] = {}
    state = {"stopped": ""}

    def put(rid: str, status: str, detail: str = "", ads: list[int] | None = None) -> None:
        out[rid] = _v(rid, status, detail, ads)

    def guarded(rid: str, fn) -> None:
        if state["stopped"]:
            put(rid, UNKNOWN, "Not checked: " + state["stopped"])
            return
        try:
            fn()
        except cr.PlanError as exc:
            put(rid, ERROR, str(exc))
        except GraphStop as exc:
            state["stopped"] = str(exc) or "Graph API stopped"
            put(rid, UNKNOWN, "Not checked: " + state["stopped"])
        except GraphError as exc:
            put(rid, UNKNOWN, f"Meta did not answer: {exc}")

    facts = creator.facts
    # ACL-3043: ограниченный / на проверке / неизвестный статус - предупреждение; закрытый сюда не доходит.
    status_note = getattr(facts, "status_note", "") or ""
    put("account_active", WARNING if status_note else OK, status_note)
    # ACL-3075: the account map's verdict (warning or error) is set by publish_api, not here.
    put("account_identity", OK)
    guarded("page_ok", lambda: (cr.resolve_page(plan, facts), creator.check_profile_page(plan),
                                put("page_ok", WARNING if cr.needs_manual_page(plan) else OK,
                                    cr.MANUAL_PAGE_NOTICE if cr.needs_manual_page(plan) else "")))

    def instagram() -> None:
        # ACL-1896: Instagram-площадки без аккаунта у Страницы Meta отвергает уже после создания кампании.
        # Сервер - единственный судья: ему нужны данные Meta. Отказ чтения - не «можно».
        if not plan.page_id or not cr.plan_has_instagram_placements(plan):
            put("instagram_identity", OK, "not needed")
            return
        got = creator.instagram_identity(plan)
        if got.status == "found":
            put("instagram_identity", OK, f"Instagram account {got.ig_id} ({got.source})")
        else:
            # «Нет аккаунта» и «Meta не подтвердила» одинаково блокируют: молча пропускать нельзя.
            put("instagram_identity", ERROR, got.message)
    if out.get("page_ok", {}).get("status") == OK:
        guarded("instagram_identity", instagram)
    else:
        put("instagram_identity", UNKNOWN, "Not checked: the Facebook Page is not settled")
    if any(not s.instant for s in plan.ad_sets):
        guarded("pixel_ok", lambda: (cr.resolve_pixel(plan, facts), put("pixel_ok", OK)))

    def forms() -> None:
        if getattr(creator, "_page_forms", None) is not None:
            put("form_active", OK)
            return
        creator._check_forms(plan)
        put("form_active", OK)
    if any(s.instant for s in plan.ad_sets):
        guarded("form_active", forms)

    def terms() -> None:
        # Условия Lead Ads (ACL-1776): нужны только если форму придётся создать. Только чтение.
        steps = getattr(creator, "_form_steps", None)
        templated = any(a.form_template for s in plan.ad_sets for a in s.ads)
        if not templated or (steps and all(st.action == "reuse" for st in steps.values())):
            put("form_terms", OK, "not needed")
            return
        from src.fb_api import forms as _forms

        got = _forms.page_terms_accepted(creator.client, plan.page_id)
        if got is False:
            put("form_terms", ERROR, _forms.MSG_TERMS)
        elif got is None:
            put("form_terms", UNKNOWN, "The Page's Lead Ads terms could not be read; Meta will tell when the form is created")
        else:
            put("form_terms", OK)
    if any(s.instant for s in plan.ad_sets):
        guarded("form_terms", terms)

    resolver = creator.resolver
    guarded("country_resolves", lambda: (resolver.country(plan.country), put("country_resolves", OK)))

    def languages() -> None:
        # ACL-3048: язык без совпадения снимается с заметкой о наборе (как в targeting_for) - warning;
        # нормализованно равное имя берётся само - ok со строкой info. Язык кампании проверяется
        # по каждому набору, чтобы заметка называла набор. Ошибка Graph - unknown (guarded).
        for s in plan.ad_sets:
            resolver.locale(s.language or plan.language, s.name, drop=True)   # ACL-1768: свой язык набора
            for extra in s.languages:   # ACL-1767: дополнительные языки
                resolver.locale(extra, s.name, drop=True)
        nf = getattr(resolver, "language_notes_list", None)
        notes = list(nf()) if nf else []
        removed = any("removed language '" in n for n in notes)
        put("language_resolves", WARNING if removed else OK, "; ".join(notes))
    guarded("language_resolves", languages)

    def interests() -> None:
        for s in plan.ad_sets:
            if s.interest_groups:
                resolver.interests(s.interest_groups, s.name)
        put_resolved()
        put("interests_confirmed", OK)

    def put_resolved() -> None:
        # ACL-1920: необязательный поиск, в котором Meta отказала, - предупреждение с названием поиска.
        fn = getattr(resolver, "targeting_warnings", None)
        warns = list(fn()) if fn else []
        # ACL-2925: что система решила сама (взяла близкое / убрала термин) - строки info, статус ok.
        nf = getattr(resolver, "targeting_notes", None)
        notes = list(nf()) if nf else []
        put("interests_resolve", WARNING if warns else OK, " ".join(warns + (["; ".join(notes)] if notes else [])))

    def interests_guard() -> None:
        # ACL-1771: непонятый термин — ошибка с кандидатами; близкое совпадение — ошибка с Confirm.
        try:
            interests()
        except cr.TargetingUnresolved as exc:
            lost = [i for i in exc.items if i.get("state") not in ("pending", "unknown")]
            asks = [i for i in exc.items if i.get("state") == "pending"]
            unknown = any(i.get("state") == "unknown" for i in exc.items)
            if lost:
                # Уже найденные «не найдено» показываем даже когда другой термин не успели проверить.
                put("interests_resolve", ERROR,
                    "Detailed targeting not found by Meta: " + "; ".join(_item_text(i) for i in lost)
                    + (". " + cr._tr.UNKNOWN_MESSAGE if unknown else ""))
                out["interests_resolve"]["items"] = lost
            elif unknown:
                # Бюджет чтений вышел: не угадываем. Блокирует план (plan_error), человек жмёт Check plan снова.
                put("interests_resolve", UNKNOWN, cr._tr.UNKNOWN_MESSAGE)
            else:
                put_resolved()
            if asks:
                put("interests_confirmed", ERROR,
                    "; ".join(f"picked '{i['suggested']['name']}' [{i['suggested']['type']}] for '{i['term']}'?"
                              for i in asks))
                out["interests_confirmed"]["items"] = asks
                out["interests_confirmed"]["action"] = "confirm"
            else:
                put("interests_confirmed", OK)

    if state["stopped"]:
        for rid in ("interests_resolve", "interests_confirmed"):
            put(rid, UNKNOWN, "Not checked: " + state["stopped"])
    else:
        try:
            interests_guard()
        except cr.PlanError as exc:
            put("interests_resolve", ERROR, str(exc))
            put("interests_confirmed", OK)
        except GraphStop as exc:
            state["stopped"] = str(exc) or "Graph API stopped"
            for rid in ("interests_resolve", "interests_confirmed"):
                put(rid, UNKNOWN, "Not checked: " + state["stopped"])
        except GraphError as exc:
            for rid in ("interests_resolve", "interests_confirmed"):
                put(rid, UNKNOWN, f"Meta did not answer: {exc}")

    # Файлы: читаем с диска как создатель (или берём уже прочитанные).
    readable: list[int] = []
    problems: dict[str, list[tuple[int, str]]] = {"media_readable": [], "media_limits": []}
    ratio_bad: list[tuple[int, str]] = []
    kind_bad: list[tuple[int, str]] = []        # ACL-3047: картинка + видео - ошибка, соотношения - предупреждение
    vertical_bad: list[int] = []
    vertical_unknown: list[int] = []
    long_video: list[int] = []
    for s in plan.ad_sets:
        for ad in s.ads:
            ext = Path(ad.path).suffix.lower()
            if ext not in cr.IMAGE_EXT and ext not in cr.VIDEO_EXT and ext not in cr._imgconv.CONVERTIBLE_EXT:
                problems["media_limits"].append((ad.index, f"Ad {ad.index}: file type {ext or '(none)'} is not an image or video Meta accepts"))
            try:
                data = (files or {}).get(ad.path)
                if data is None:
                    data = creator.load_media(ad.path, ad.kind)
            except OSError as exc:
                problems["media_readable"].append((ad.index, f"Ad {ad.index}: creative file cannot be read ({exc})"))
                continue
            if not data:
                problems["media_readable"].append((ad.index, f"Ad {ad.index}: creative file is empty"))
                continue
            limit = cr.video_limit_bytes() if ad.kind == "video" else cr.IMAGE_MAX_BYTES
            if len(data) > limit:
                problems["media_limits"].append((ad.index, f"Ad {ad.index}: file is larger than {limit // (1024 * 1024)} MB"))
            readable.append(ad.index)
            size = None
            if ad.vertical_path:
                # ACL-1774: пара файлов — читаем вертикальный, сверяем соотношения и вид.
                try:
                    vdata = (files or {}).get(ad.vertical_path)
                    if vdata is None:
                        vdata = creator.load_media(ad.vertical_path, ad.vertical_kind)
                except OSError as exc:
                    problems["media_readable"].append((ad.index, f"Ad {ad.index}: Stories / Reels file cannot be read ({exc})"))
                    vdata = b""
                vlimit = cr.video_limit_bytes() if ad.vertical_kind == "video" else cr.IMAGE_MAX_BYTES
                if vdata and len(vdata) > vlimit:
                    problems["media_limits"].append((ad.index, f"Ad {ad.index}: Stories / Reels file is larger than {vlimit // (1024 * 1024)} MB"))
                if vdata and ad.vertical_kind != ad.kind:
                    kind_bad.append((ad.index, f"Ad {ad.index}: the main file is {ad.kind} and the Stories / Reels file is {ad.vertical_kind}"))
                elif vdata:
                    ratio_bad += [(ad.index, m) for m in cr.pair_problems(ad.index, ad.kind, data, vdata)]
            if ad.kind == "video":
                vi = video_info(data)
                if vi and vi.get("seconds", 0) > VIDEO_MAX_SECONDS:
                    problems["media_limits"].append((ad.index, f"Ad {ad.index}: video is longer than 241 minutes"))
                elif vi and vi.get("seconds", 0) > VIDEO_STORY_SECONDS:
                    long_video.append(ad.index)
                if vi and vi.get("width") and vi.get("height"):
                    size = (int(vi["width"]), int(vi["height"]))
            else:
                size = image_size(data)
            selected = cr.placement_targeting(s.placements)
            uses_vertical = not selected or any(p in selected.get("facebook_positions", []) for p in cr.VERTICAL_FACEBOOK) or any(p in selected.get("instagram_positions", []) for p in cr.VERTICAL_INSTAGRAM)
            if ad.vertical_path or not uses_vertical:
                pass                      # вертикальный файл есть: «обрежет сама» не про это объявление
            elif size and size[1]:
                if size[0] / size[1] > VERTICAL_MAX_RATIO:
                    vertical_bad.append(ad.index)
            else:
                vertical_unknown.append(ad.index)
    if kind_bad:
        put("vertical_ratio", ERROR, "; ".join(m for _, m in kind_bad), sorted({i for i, _ in kind_bad}))
    elif ratio_bad:
        # ACL-3047: соотношения и нечитаемый размер - предупреждение, пара публикуется (заметка на объявлении).
        put("vertical_ratio", WARNING, "; ".join(m for _, m in ratio_bad), sorted({i for i, _ in ratio_bad}))
    else:
        put("vertical_ratio", OK)
    for rid in ("media_readable", "media_limits"):
        if problems[rid]:
            put(rid, ERROR, "; ".join(m for _, m in problems[rid]), [i for i, _ in problems[rid]])
        else:
            put(rid, OK)
    if long_video and "media_limits" in out and out["media_limits"]["status"] == OK:
        out["media_limits"] = _v("media_limits", WARNING,
                                 "Ad " + ", ".join(map(str, long_video)) + ": video is over 60 s; Stories and Reels may cut it",
                                 long_video)
    if vertical_bad:
        put("media_vertical", WARNING, "Ad " + ", ".join(map(str, vertical_bad)), vertical_bad)
    elif vertical_unknown:
        put("media_vertical", UNKNOWN, "Ad " + ", ".join(map(str, vertical_unknown)) + ": size not readable", vertical_unknown)
    else:
        put("media_vertical", OK)

    # Бюджет против минимума валюты кабинета.
    # ACL-2443: минимум кабинета из факта относится только к lifetime; дневной бюджет проверяется по таблице валюты.
    fact_minor = getattr(facts, "min_daily_budget", None)
    minimum = (cr.minor_to_major(fact_minor, facts.currency)
               if (fact_minor and plan.lifetime) else min_budget_for(facts.currency))
    if plan.lifetime:
        # ACL-1443: минимум дня x число суток срока (Meta: 5 суток при $5 в день - не меньше $25).
        guarded("budget_min", lambda: _lifetime_min(put, creator, plan, facts, minimum))
    elif minimum is None:
        put("budget_min", UNKNOWN, f"Meta's minimum for {facts.currency or 'this currency'} is not in our table")
    elif float(plan.daily_budget) < minimum:
        put("budget_min", ERROR, f"{plan.daily_budget:g} {facts.currency} is below the minimum {minimum:g} {facts.currency}")
    else:
        put("budget_min", OK)

    if name_error:
        # ACL-2250: имя слишком длинное, номер копии не определить или квитанция недоступна - стоп до записи.
        put("existing_diffs", ERROR, name_error)
    elif not existing_checked:
        put("existing_diffs", UNKNOWN, "Not checked: fix the errors above first")
    elif renamed:
        # ACL-2250: имя уже на кабинете - робот опубликует копию со счётчиком, это не блокирует публикацию.
        put("existing_diffs", WARNING, renamed)
    else:
        put("existing_diffs", OK)

    return [out[r["id"]] for r in RULES if r["side"] == "server" and r["id"] in out]


# ───────────────────────── итог ─────────────────────────

def summarize(verdicts: list[dict[str, Any]]) -> dict[str, int]:
    """Счётчики для значка: блокирует только `error`."""
    n = {ERROR: 0, WARNING: 0, OK: 0, UNKNOWN: 0}
    for v in verdicts:
        n[v["status"]] = n.get(v["status"], 0) + 1
    return n


def blocks(verdicts: list[dict[str, Any]]) -> bool:
    """Гейт Publish: любое `error`. `warning` и `unknown` не блокируют."""
    return any(v["status"] == ERROR for v in verdicts)
