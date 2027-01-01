"""Закрытый список записей в Graph API (ACL-1761).

Решение владельца: кампании через API создаются ТОЛЬКО на паузе (PAUSED);
включает их человек в Ads Manager. Запись разрешена лишь в шесть рёбер
проверенного кабинета `act_X` и лишь с ключами из списка ниже. Тот же список
вшивается в помощник страницы (`token_capture`) — две линии, одна политика.

Отдельная узкая цепочка для форм (ACL-1776, `check_form_create`): ровно
`POST /{page_id}/leadgen_forms` на Страницу плана, ключи из явного списка,
`tos_accepted` и любое упоминание условий - никогда, DELETE и прочие рёбра
Страницы - никогда. С цепочкой `act_X` она не пересекается.

ACL-2114: единственное исключение из «только PAUSED» - `status=ACTIVE` у набора объявлений и объявления
(`adsets`, `ads`), и только когда вызывающий передал `children_active=True`: кампания-родитель
подтверждена чтением как PAUSED (под паузой кампании ничего не показывается). Кампания, креатив,
вложенные статусы и любая другая запись с ACTIVE по-прежнему отказ.

В обычных записях никогда: DELETE, ACTIVE (кроме случая выше), `effective_status`/`configured_status`,
`execution_options`, согласие с условиями, создание форм лидов, запись куда-то,
кроме `/act_X/<ребро>`.

ACL-2105: отдельный `page_validation`/`InPageGraph.validate_page` не создаёт объектов:
он сам строит фиксированный creative с `validate_only` для закреплённого кабинета.
Этот запрос не проходит через обычную `check`; запрет `execution_options` ниже
сохранён для всех обычных записей и их параметров.

Единственное исключение для форм (ACL-1775): `lead_gen_form_id` ссылается на
УЖЕ СУЩЕСТВУЮЩУЮ форму Страницы и допустим ровно в одном месте — креатив
(`adcreatives`) → `object_story_spec.{link_data|video_data}.call_to_action.value`
— и только когда набор объявлений того же плана создан с `destination_type=ON_AD`
(вызывающий передаёт `on_ad=True`). Везде в другом месте ключ по-прежнему
запрещён.
ACL-2528: второе допустимое место - кнопка ленты ассетов Instant Form
(`asset_feed_spec.call_to_actions[0].value`), при тех же условиях.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any

#: Ребро → ключи, которые можно передать. Ничего сверх.
EDGE_KEYS: dict[str, frozenset[str]] = {
    "campaigns": frozenset({"name", "objective", "status", "special_ad_categories", "buying_type",
                            "daily_budget", "lifetime_budget", "pacing_type", "bid_strategy", "adlabels"}),
    "adsets": frozenset({"name", "campaign_id", "status", "optimization_goal", "billing_event",
                         "destination_type", "promoted_object", "targeting", "start_time",
                         "end_time", "adset_schedule", "adlabels", "is_dynamic_creative", "bid_amount"}),
    "adcreatives": frozenset({"name", "object_story_spec", "degrees_of_freedom_spec", "adlabels",
                              "contextual_multi_ads", "asset_feed_spec"}),
    "ads": frozenset({"name", "adset_id", "creative", "status", "adlabels"}),
    "adimages": frozenset(),
    "advideos": frozenset({"name", "title"}),
}
#: Рёбра, где статус обязателен и равен PAUSED.
PAUSED_REQUIRED = frozenset({"campaigns", "adsets", "ads"})
#: ACL-2114: ребра, где ACTIVE допустим при `children_active` (родитель-кампания подтверждена чтением
#: как PAUSED: созданная этим запуском или найденная с прошлого). Кампания - никогда ACTIVE; прочие записи - тоже.
CHILD_EDGES = frozenset({"adsets", "ads"})
ACTIVE = "ACTIVE"
#: Поле файла (multipart) — только у загрузок.
FILE_FIELDS = {"adimages": "filename", "advideos": "source"}
#: Ключи, которых не должно быть нигде, на любой глубине.
FORBIDDEN_ANYWHERE = frozenset({"effective_status", "configured_status", "execution_options",
                                "access_token", "method", "_method", "batch",
                                "suppress_http_code", "lead_gen_form_id", "tos_accepted",
                                "instagram_actor_id"})
PAUSED = "PAUSED"

#: Загрузка большого видео кусками (ACL-1891): `POST /act_X/advideos` с `upload_phase`.
#: Справочник Graph «Ad Account / Advideos» (POST, chunked upload): `upload_phase` = start | transfer |
#: finish (| cancel - не даём), `file_size`, `upload_session_id`, `start_offset`, `video_file_chunk`.
#: Ровно три фазы с ЗАКРЫТЫМ набором ключей на фазу; всё прочее - отказ.
UPLOAD_PHASES = ("start", "transfer", "finish")
#: 17.10 живой Doc120 (файл 247 МБ): Meta отказала в start с подкодом 1363049
#: «A waterfall ID is required when the caller is a Facebook App» — токен Ads Manager
#: считается приложением. `waterfall_id` — наш случайный id одной загрузки (32 hex),
#: один и тот же во всех трёх фазах, как у загрузчика Ads Manager.
UPLOAD_WATERFALL_RE = re.compile(r"[0-9a-f]{32}", re.ASCII)
UPLOAD_KEYS = {
    "start": frozenset({"upload_phase", "file_size", "waterfall_id"}),
    "transfer": frozenset({"upload_phase", "upload_session_id", "start_offset", "waterfall_id"}),
    "finish": frozenset({"upload_phase", "upload_session_id", "title", "name", "waterfall_id"}),
}
#: Файл фазы transfer (multipart); у start и finish файла нет.
UPLOAD_CHUNK_FIELD = "video_file_chunk"
#: ACL-2629: потолок куска на пути воркера (байты идут бинарно через CDP Fetch в Web Worker профиля,
#: страница их не декодирует): 64 МБ. Сам размер куска всё равно задаёт Meta (start/end_offset).
UPLOAD_CHUNK_MAX = 64 * 1024 * 1024
#: Потолок куска на СТАРОМ пути (base64 через Runtime.evaluate, atob в странице): прежние 8 МБ.
UPLOAD_STAGED_CHUNK_MAX = 8 * 1024 * 1024
#: Один запрос воркера к Python за частью куска: часть лежит в памяти воркера целиком, поэтому небольшая.
UPLOAD_PIECE_MAX = 8 * 1024 * 1024
#: Потолок файла на пути воркера: лимит Meta (4 ГБ).
UPLOAD_FILE_MAX = 4 * 1024 * 1024 * 1024
#: Потолок файла на старом пути (с ffmpeg-сжатием, ACL-2000): безопасный для профиля и бюджета вызовов.
UPLOAD_FILE_STAGED_MAX = 1536 * 1024 * 1024
#: Токен выдачи частей воркеру и путь, который перехватывает Python (CDP Fetch); тот же в помощнике страницы.
SERVE_PREFIX = "/__acl_upload/"
SERVE_TOKEN_RE = re.compile(r"[a-z0-9]{16,40}", re.ASCII)
UPLOAD_ID_RE = re.compile(r"^[0-9]{5,25}$")
UPLOAD_NUMBER_RE = re.compile(r"^[0-9]{1,13}$")

#: ACL-2639: the upload protocol of Ads Manager itself ("file API", recorded live 15.11 on a profile). The documented
#: `video_ads` protocol is refused for the Ads Manager token ((#10) Permission Denied), so it is not used.
#:   1. POST /act_<id>/advideos upload_phase=start, file_size, file_extension, waterfall_id, supports_chunking,
#:      supports_file_api, partition offsets (0 .. file_size) -> video_id, upload_session_id;
#:   2. the bytes go to the resumable service of the page (NOT Graph): GET/POST
#:      https://<rupload-...up>.facebook.com/fb_video/<waterfall_id>-0-<file_size>?fb_dtsg_ag=...&__a=1 with the session
#:      cookies (`credentials: include`), headers `offset`, `X-Entity-Length`, `X-Entity-Type`; the answer to the last
#:      POST carries the file handle; GET answers {offset} (how many bytes Meta holds - the resume point);
#:   3. POST advideos upload_phase=transfer ... fbuploader_video_file_chunk=<handle> (both offsets == file_size);
#:   4. POST advideos upload_phase=finish, upload_session_id, video_id, title (the ACL tag name).
#: The advideos shapes of this protocol are told from the chunked ones by their marker keys.
FILE_API_MARKERS = ("supports_file_api", "fbuploader_video_file_chunk", "video_id")
FILE_API_KEYS = {
    "start": frozenset({"upload_phase", "file_size", "file_extension", "waterfall_id", "supports_chunking",
                        "supports_file_api", "partition_start_offset", "partition_end_offset"}),
    "transfer": frozenset({"upload_phase", "upload_session_id", "video_id", "start_offset", "end_offset",
                           "partition_start_offset", "partition_end_offset", "fbuploader_video_file_chunk"}),
    "finish": frozenset({"upload_phase", "upload_session_id", "video_id", "title"}),
}
#: Opaque file handle from the answer to the last rupload POST: `N:<base64 name>:<mime>:<id>:e:<expiry>:<signature>`.
FILE_HANDLE_RE = re.compile(r"^[0-9]{1,3}:[A-Za-z0-9+/=_-]*:[^:\s]{1,100}:[A-Za-z0-9_.-]{1,100}:e:[0-9]{1,20}"
                            r"(?::[A-Za-z0-9_.+/=-]{1,300}){1,6}$", re.ASCII)
FILE_HANDLE_MAX = 1000


def file_handle(body: Any) -> str:
    """The file handle in the answer of the last rupload POST, '' if none. Prefers the string field `h`; otherwise any
    string value (of the answer or of one nested object) that has exactly the handle shape."""
    if not isinstance(body, dict):
        return ""
    h = body.get("h")
    if isinstance(h, str) and len(h) <= FILE_HANDLE_MAX and FILE_HANDLE_RE.fullmatch(h):
        return h
    for v in body.values():
        for x in (list(v.values()) if isinstance(v, dict) else [v]):
            if isinstance(x, str) and len(x) <= FILE_HANDLE_MAX and FILE_HANDLE_RE.fullmatch(x):
                return x
    return ""


#: One rupload POST carries the whole remainder of the file (Ads Manager sends a partition in one POST), so the cap is
#: the file limit; a resume sends the rest from the offset the service reports.
RUPLOAD_SEGMENT_MAX = UPLOAD_FILE_MAX
#: The resumable service of the page (`AdsVideoUploadConfig`): `rupload-<place>.up` + facebook.com, nothing else.
RUPLOAD_NAME_RE = re.compile(r"^rupload-[a-z0-9-]{1,30}\.up$", re.ASCII)
RUPLOAD_DOMAIN = "facebook.com"
#: The generic upload host (live 15.11: answers GET/POST like the regional one): used when the page's regional service is
#: not known (its config module loads a few seconds after the page). `rupload.up.facebook.com` does not exist.
RUPLOAD_GENERIC_HOST = "rupload.facebook.com"
_RUPLOAD_REGIONAL_HOST_RE = re.compile(r"^rupload-[a-z0-9-]{1,30}\.up\.facebook\.com$", re.ASCII)


def rupload_host_ok(host: Any) -> bool:
    """The only hosts a service request may go to: the page's regional `rupload-<x>.up.facebook.com` or exactly the
    generic `rupload.facebook.com`."""
    return isinstance(host, str) and (host == RUPLOAD_GENERIC_HOST or bool(_RUPLOAD_REGIONAL_HOST_RE.fullmatch(host)))
RUPLOAD_PATH_RE = re.compile(r"^/fb_video/[0-9a-f]{32}-0-[0-9]{1,13}$", re.ASCII)
RUPLOAD_METHODS = ("GET", "POST")
RUPLOAD_QUERY_KEYS = ("fb_dtsg_ag", "__a")
RUPLOAD_HEADERS = ("offset", "X-Entity-Length", "X-Entity-Type")
RUPLOAD_TYPE = "application/octet-stream"
RUPLOAD_BODY_FIELD = "rupload_body"
#: Without a streaming request body the page builds one Blob of the checked pieces: only up to this size.
RUPLOAD_BLOB_SAFE = 256 * 1024 * 1024
#: The session token of the upload page (`DTSGInitData.async_get_token`): a secret, never logged or sent to Python.
RUPLOAD_DTSG_RE = re.compile(r"^[A-Za-z0-9_:-]{20,100}$", re.ASCII)

#: ACL-2639: the tag name of an ad video (`creator.video_title`); the only title an upload may finish with.
VIDEO_TITLE_RE = re.compile(r"^acl-[A-Za-z0-9_-]{1,64}-[0-9a-f]{12}$", re.ASCII)


def rupload_service_ok(name: Any, domain: Any) -> bool:
    return isinstance(name, str) and bool(RUPLOAD_NAME_RE.fullmatch(name)) and domain == RUPLOAD_DOMAIN


def rupload_path(waterfall: str, size: int) -> str:
    return f"/fb_video/{waterfall}-0-{size}"


RUPLOAD_HOST_KINDS = ("generic", "regional")


def check_rupload(method: str, path: str, *, query: dict | None = None, headers: dict | None = None,
                  files: dict | None = None, host_kind: str | None = None) -> None:
    """ACL-2639: one request to the resumable service: GET (offset) or POST (bytes of one segment) of THIS upload's
    path, only the known query keys and headers, the body only a served window of the file."""
    if host_kind is not None and host_kind not in RUPLOAD_HOST_KINDS:
        raise WriteRefused("write refused: host_kind must be generic or regional")
    if method not in RUPLOAD_METHODS:
        raise WriteRefused(f"write refused: upload service method {method!r} (only GET and POST)")
    if not RUPLOAD_PATH_RE.fullmatch(path or ""):
        raise WriteRefused("write refused: path must be /fb_video/<waterfall>-0-<size>")
    extra = sorted(set(query or {}) - set(RUPLOAD_QUERY_KEYS))
    if extra:
        raise WriteRefused(f"write refused: query key {extra[0]!r} is not allowed on the upload service")
    headers = dict(headers or {})
    files = dict(files or {})
    if method == "GET":
        if headers or files:
            raise WriteRefused("write refused: an upload service read takes no headers and no body")
        return
    if set(headers) != set(RUPLOAD_HEADERS):
        raise WriteRefused("write refused: the upload needs exactly the headers offset, X-Entity-Length, X-Entity-Type")
    total = int(path.rsplit("-", 1)[1])
    off, length = _digits(headers["offset"]), _digits(headers["X-Entity-Length"])
    if not total or total > UPLOAD_FILE_MAX or length != total:
        raise WriteRefused("write refused: X-Entity-Length must be the size in the path, within the video limit")
    if off is None or off >= total:
        raise WriteRefused("write refused: offset must be a number inside the file")
    if headers["X-Entity-Type"] != RUPLOAD_TYPE:
        raise WriteRefused("write refused: X-Entity-Type must be application/octet-stream")
    if set(files) != {RUPLOAD_BODY_FIELD} or not isinstance(files[RUPLOAD_BODY_FIELD], ServedChunk):
        raise WriteRefused(f"write refused: the upload needs exactly the served body {RUPLOAD_BODY_FIELD!r}")
    body = files[RUPLOAD_BODY_FIELD]
    if not 0 < len(body) <= RUPLOAD_SEGMENT_MAX:
        raise WriteRefused(f"write refused: one upload request carries 1..{RUPLOAD_SEGMENT_MAX} bytes")
    if body.offset != off or off + len(body) > total:
        raise WriteRefused("write refused: the served body must start at offset and end inside the file")


#: Ключ существующей формы лидов: разрешён только в `_without_lead_form` (ACL-1775).
LEAD_FORM_KEY = "lead_gen_form_id"
#: Форматы креатива, в `call_to_action.value` которых форма может стоять.
LEAD_FORM_FORMATS = ("link_data", "video_data")
#: ACL-2528: ссылка-заглушка Instant Form в ленте ассетов (та же, что `creator.INSTANT_FORM_LINK`; тест сверяет).
LEAD_FEED_LINK = "https://fb.me/"
#: Instagram-идентичность креатива (ACL-1896): ОДНО числовое поле, и только прямым ключом
#: `object_story_spec`. Справочник Meta: `object_story_spec.instagram_user_id` - строка из цифр.
#: Старое `instagram_actor_id` не разрешено нигде.
INSTAGRAM_KEY = "instagram_user_id"
INSTAGRAM_ID_RE = re.compile(r"^[0-9]{5,25}$")
#: Id формы — только цифры; всё прочее не форма.
LEAD_FORM_ID_RE = re.compile(r"^[0-9]{5,25}$")
#: Ключи, которые Graph читает как JSON. Строку в них Graph разберёт сам —
#: поэтому и мы разбираем её до проверок статуса (ревью, minor 1).
JSON_KEYS = frozenset({"special_ad_categories", "adlabels", "promoted_object", "targeting",
                       "object_story_spec", "creative", "degrees_of_freedom_spec",
                       "contextual_multi_ads", "asset_feed_spec"})
#: Ключи-«статусы», которые не про показ объявления: участие в улучшениях
#: Advantage+ creative. Разрешено только выключить (OPT_OUT), никогда — включить.
OPT_OUT_KEYS = frozenset({"enroll_status"})
OPT_OUT = "OPT_OUT"
#: Функции Advantage+ creative, которые можно ВЫКЛЮЧИТЬ (ревью R5-M1). Ключ
#: `degrees_of_freedom_spec` открыт ровно для одного: ровно
#: {"creative_features_spec": {<функция>: {"enroll_status": "OPT_OUT"}}}.
#: `text_optimizations` — в справочнике Graph «Ad Creative Features Spec».
#: Отдельного документированного ключа «text generation» там нет — не гадаем.
DOF_FEATURES = frozenset({"text_optimizations"})

#: Multi-advertiser ads (ACL-1767): ключ креатива, который можно только ВЫКЛЮЧИТЬ — ровно
#: {"enroll_status": "OPT_OUT"}. Включить его (OPT_IN) политика не даёт никогда.
MULTI_ADS_KEY = "contextual_multi_ads"

#: Кнопки (call_to_action.type), которые билдер может отправить для цели Leads (ACL-1767).
#: Имена — из справочника Graph «Ad Creative Link Data Call To Action» (enum проверен);
#: какие из них принимает именно цель OUTCOME_LEADS, Meta не публикует списком — берём
#: те, что предлагает Ads Manager для лидов; лишнее Meta отвергнет известной ошибкой #100.
#: BOOK_NOW, ORDER_NOW, REQUEST_TIME убраны (ревью ACL-1767): в справочнике Meta они есть в enum,
#: но для сайта с целью Leads нигде не документированы.
CTA_WEBSITE = ("LEARN_MORE", "SIGN_UP", "APPLY_NOW", "GET_QUOTE", "SUBSCRIBE", "CONTACT_US",
               "DOWNLOAD", "GET_OFFER")
#: Для Instant Form (link_data + lead_gen_form_id) Meta документирует РОВНО шесть кнопок
#: (Marketing API, Lead Ads: «call_to_action must be one of …»). Остальные из списка сайта
#: (CONTACT_US, GET_OFFER, BOOK_NOW, REQUEST_TIME, ORDER_NOW) для формы не предлагаются и
#: не подменяются другими: Meta отвергла бы их, а молчаливая замена меняла бы смысл кнопки.
#: Седьмая, SEE_DETAILS (ACL-2056), в документации Meta НЕТ: значение взято с живых объявлений
#: байеров (D71, 2026-10-21). Стоит последней, чтобы LEARN_MORE оставалась кнопкой по умолчанию;
#: в CTA_WEBSITE её нет. Принимает ли её API, подтверждает живая проверка до main.
CTA_FORM = ("LEARN_MORE", "SIGN_UP", "APPLY_NOW", "GET_QUOTE", "SUBSCRIBE", "DOWNLOAD", "SEE_DETAILS")
CTA_TYPES = frozenset(CTA_WEBSITE) | frozenset(CTA_FORM)

#: Тексты и вертикальный файл (ACL-1774): ключ креатива `asset_feed_spec` с ЗАКРЫТОЙ схемой.
#: Справочник Graph «Ad Asset Feed Spec» / «Asset Feed Options»: до 5 bodies (1024 знака),
#: до 5 titles и descriptions (255), для правил кастомизации нужно минимум два правила.
#: Допустимо ровно то, что шлёт создатель: тексты, ОДНА или ДВЕ картинки/видео с метками,
#: ссылка сайта, кнопка, формат и (при двух файлах) ровно два правила по площадкам.
ASSET_FEED_KEY = "asset_feed_spec"
ASSET_FEED_MAX_TEXTS = 5
#: Живой прогон 2026-10-14 (Doc120): Meta отказала (100/1885878) на ленте с 3 bodies и двумя правилами
#: площадок - правило применяет по ОДНОМУ ассету каждого типа. Решение владельца 2026-10-20: до 5 текстов
#: идут как Dynamic Creative (`is_dynamic_creative: true` на наборе, лента БЕЗ правил, один файл), а
#: вертикальный файл с правилами площадок - только с одним текстом каждого вида.
ASSET_FEED_TEXTS_WITH_RULES = 1
#: Ключ набора, включающий Dynamic Creative: только значение True.
DYNAMIC_KEY = "is_dynamic_creative"
#: ACL-2584: лента Instant Form с несколькими текстами - форма Ads Manager (HAR владельца 2026-11-11, вариант A2):
#: `optimization_type: PLACEMENT`, ДВА правила площадок, ВСЕ тексты несут метку основного правила, первый ещё и метку
#: вертикального (Stories/Reels/Status берут первый текст). Набор НЕ Dynamic Creative, поэтому объявлений в наборе
#: сколько позволит Meta. Один файл, обе метки на нём; метки по виду ассета: `acl_<вид>_main|vertical`.
INSTANT_OPTIMIZATION_KEY = "optimization_type"
INSTANT_OPTIMIZATION = "PLACEMENT"
#: вид ассета -> (короткое имя метки, ключ метки в правиле)
INSTANT_ASSET_KINDS = {"bodies": ("body", "body_label"), "titles": ("title", "title_label"),
                       "descriptions": ("description", "description_label"),
                       "link_urls": ("link", "link_url_label"),
                       "images": ("image", "image_label"), "videos": ("video", "video_label")}
#: Площадки вертикального правила (Stories и Reels); основное правило не несёт ни одной из них.
INSTANT_VERTICAL_POSITIONS = {"facebook_positions": ("story", "facebook_reels"),
                              "instagram_positions": ("story", "reels")}


def instant_labels(kind: str) -> tuple[str, str]:
    """(метка основного правила, метка вертикального) для вида ассета ленты Instant Form."""
    short = INSTANT_ASSET_KINDS[kind][0]
    return f"acl_{short}_main", f"acl_{short}_vertical"


ASSET_FEED_TEXT_MAX = {"bodies": 1024, "titles": 255, "descriptions": 255}
ASSET_FEED_MAX_MEDIA = 2
ASSET_FEED_FORMATS = ("SINGLE_IMAGE", "SINGLE_VIDEO")
#: Метки файлов: только наши (`acl_main`, `acl_vertical`), чужие имена в Graph не попадают.
ASSET_LABEL_RE = re.compile(r"^acl_[a-z0-9_]{1,30}$")
IMAGE_HASH_RE = re.compile(r"^[0-9a-f]{32}$")
VIDEO_ID_RE = re.compile(r"^[0-9]{5,25}$")
#: Площадки правил — подмножество ручного списка создателя (ACL-1761).
RULE_PLATFORMS = frozenset({"facebook", "instagram"})
RULE_FACEBOOK_POSITIONS = frozenset({"feed", "story", "facebook_reels", "instream_video"})
RULE_INSTAGRAM_POSITIONS = frozenset({"stream", "story", "reels"})

#: Ключи `targeting`, которые создатель вообще отправляет (ACL-1767: закрытый список).
TARGETING_KEYS = frozenset({"geo_locations", "age_min", "age_max", "genders", "locales",
                            "flexible_spec", "targeting_automation", "publisher_platforms",
                            "facebook_positions", "instagram_positions", "device_platforms",
                            "user_os"})
#: genders: 1 — мужчины, 2 — женщины (Graph «Targeting»); «все» = ключа нет.
GENDER_VALUES = frozenset({1, 2})
#: device_platforms: Graph «Targeting» — mobile, desktop.
DEVICE_PLATFORMS = frozenset({"mobile", "desktop"})
#: user_os: «iOS» / «Android» или с минимальной версией «iOS_ver_14.0_and_above».
#: Минимальные версии ОС, которые Meta перечисляет в справочнике таргетинга (user_os,
#: «iOS_ver_14.0_and_above»). Статический список: вне него отказ ДО записи, а не ошибка #100
#: после создания кампании. Ключ - ОС в нижнем регистре; значения - «N.M».
OS_VERSIONS = {
    "ios": ["2.0", "3.0"] + [f"{v}.0" for v in range(4, 19)],
    "android": ["2.0", "2.1", "2.2", "2.3", "3.0", "3.1", "3.2", "4.0", "4.1", "4.2", "4.3", "4.4",
                "5.0", "5.1", "6.0", "7.0", "7.1"] + [f"{v}.0" for v in range(8, 17)],
}


def os_version_ok(os_name: str, ver: str) -> bool:
    """«14» или «14.0» из списка версий этой ОС."""
    ver = str(ver or "").strip()
    ver = ver if "." in ver else ver + ".0"
    return ver in OS_VERSIONS.get(str(os_name or "").strip().lower(), [])


USER_OS_RE = re.compile(r"^(iOS|Android)(_ver_[0-9]{1,2}(\.[0-9]{1,2})?_and_above)?$")

_PATH_RE = re.compile(r"/(act_\d{5,})/([a-z_]+)\Z")


class WriteRefused(ValueError):
    """Запись не прошла политику; к Meta ничего не ушло."""


def policy_for_page(act: str, page: str = "") -> dict:
    """Та же политика для помощника страницы (JSON-сериализуемая)."""
    return {
        "act": act,
        "edges": {k: sorted(v) for k, v in EDGE_KEYS.items()},
        "paused_required": sorted(PAUSED_REQUIRED),
        "child_edges": sorted(CHILD_EDGES),
        "files": dict(FILE_FIELDS),
        "upload": {"phases": list(UPLOAD_PHASES), "keys": {k: sorted(v) for k, v in UPLOAD_KEYS.items()},
                   "chunk_field": UPLOAD_CHUNK_FIELD, "chunk_max": UPLOAD_STAGED_CHUNK_MAX,
                   "served_chunk_max": UPLOAD_CHUNK_MAX, "piece_max": UPLOAD_PIECE_MAX,
                   "serve_prefix": SERVE_PREFIX, "serve_token_re": SERVE_TOKEN_RE.pattern,
                   "file_max": UPLOAD_FILE_MAX, "id_re": UPLOAD_ID_RE.pattern,
                   "number_re": UPLOAD_NUMBER_RE.pattern},
        "video_title_re": VIDEO_TITLE_RE.pattern,
        "file_api": {"markers": list(FILE_API_MARKERS), "keys": {k: sorted(v) for k, v in FILE_API_KEYS.items()},
                     "handle_re": FILE_HANDLE_RE.pattern, "handle_max": FILE_HANDLE_MAX},
        "rupload": {"name_re": RUPLOAD_NAME_RE.pattern, "domain": RUPLOAD_DOMAIN, "generic_host": RUPLOAD_GENERIC_HOST, "path_re": RUPLOAD_PATH_RE.pattern,
                    "methods": list(RUPLOAD_METHODS), "query_keys": list(RUPLOAD_QUERY_KEYS),
                    "headers": list(RUPLOAD_HEADERS), "type": RUPLOAD_TYPE, "field": RUPLOAD_BODY_FIELD,
                    "segment_max": RUPLOAD_SEGMENT_MAX, "blob_safe": RUPLOAD_BLOB_SAFE, "dtsg_re": RUPLOAD_DTSG_RE.pattern},
        "forbidden": sorted(FORBIDDEN_ANYWHERE),
        "json_keys": sorted(JSON_KEYS),
        "opt_out_keys": sorted(OPT_OUT_KEYS),
        "dof_features": sorted(DOF_FEATURES),
        "multi_ads_key": MULTI_ADS_KEY,
        "asset_feed": {"key": ASSET_FEED_KEY, "form_link": LEAD_FEED_LINK, "max_texts": ASSET_FEED_MAX_TEXTS, "max_texts_with_rules": ASSET_FEED_TEXTS_WITH_RULES,
                       "dynamic_key": DYNAMIC_KEY,
                       "text_max": dict(ASSET_FEED_TEXT_MAX), "max_media": ASSET_FEED_MAX_MEDIA,
                       "formats": list(ASSET_FEED_FORMATS), "label_re": ASSET_LABEL_RE.pattern,
                       "hash_re": IMAGE_HASH_RE.pattern, "video_id_re": VIDEO_ID_RE.pattern,
                       "instant": {"optimization_key": INSTANT_OPTIMIZATION_KEY,
                                   "optimization": INSTANT_OPTIMIZATION,
                                   "kinds": {k: {"labels": list(instant_labels(k)), "rule_key": v[1]}
                                             for k, v in INSTANT_ASSET_KINDS.items()},
                                   "vertical_positions": {k: list(v) for k, v in INSTANT_VERTICAL_POSITIONS.items()}},
                       "platforms": sorted(RULE_PLATFORMS),
                       "facebook_positions": sorted(RULE_FACEBOOK_POSITIONS),
                       "instagram_positions": sorted(RULE_INSTAGRAM_POSITIONS)},
        "cta_types": sorted(CTA_TYPES),
        "cta_website": list(CTA_WEBSITE),
        "cta_form": list(CTA_FORM),
        "targeting": {"keys": sorted(TARGETING_KEYS), "genders": sorted(GENDER_VALUES),
                      "devices": sorted(DEVICE_PLATFORMS), "user_os_re": USER_OS_RE.pattern},
        "instagram": {"key": INSTAGRAM_KEY, "id_re": INSTAGRAM_ID_RE.pattern},
        "lead_form": {"key": LEAD_FORM_KEY, "edge": "adcreatives",
                      "formats": list(LEAD_FORM_FORMATS), "id_re": LEAD_FORM_ID_RE.pattern,
                      "feed_key": "call_to_actions"},
        "form_create": policy_for_form_create(page),
        # ACL-2571: the same narrow upload as the form-photo session, in the creation session too, so the
        # picture of a shared template reaches the campaign's Page from inside its profile. Needs the Page.
        "form_photo": policy_for_form_photo(page),
    }


def _parsed(value: Any, where: str) -> Any:
    """Значение JSON-ключа верхнего уровня: строку Graph разберёт сам — разбираем и мы.

    Только для `JSON_KEYS` верхнего уровня (ревью R2-B1): строки ВНУТРИ
    разобранного объекта — обычный текст («[TEST] Camp», «{Free} gift»), Graph
    их не разбирает, и мы не трогаем.
    """
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError as exc:
            raise WriteRefused(f"write refused: {where} is not valid JSON") from exc
    return value


def _walk(value: Any, where: str, depth: int = 0) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            low = str(key).lower()
            if low in FORBIDDEN_ANYWHERE:
                raise WriteRefused(f"write refused: key {key!r} is not allowed ({where})")
            if low in ("degrees_of_freedom_spec", MULTI_ADS_KEY, ASSET_FEED_KEY) and depth > 0:
                # Ревью R6: только на верхнем уровне креатива, где его проверяет `_check_dof`.
                raise WriteRefused(f"write refused: {key} is only allowed at the top ({where})")
            if low in OPT_OUT_KEYS:
                if item != OPT_OUT:
                    raise WriteRefused(f"write refused: {key} may only be OPT_OUT ({where})")
            elif "status" in low and item != PAUSED:
                raise WriteRefused(f"write refused: {key} must be PAUSED ({where})")
            _walk(item, where, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _walk(item, where, depth + 1)


def _check_dof(value: Any) -> None:
    """Ровно {"creative_features_spec": {<функция из списка>: {"enroll_status": "OPT_OUT"}}}."""
    if not (isinstance(value, dict) and set(value) == {"creative_features_spec"}):
        raise WriteRefused("write refused: degrees_of_freedom_spec may only opt features out")
    spec = value["creative_features_spec"]
    if not (isinstance(spec, dict) and spec):
        raise WriteRefused("write refused: creative_features_spec must list the features to opt out")
    for feature, item in spec.items():
        if feature not in DOF_FEATURES:
            raise WriteRefused(f"write refused: creative feature {feature!r} is not on the opt-out list")
        if not (isinstance(item, dict) and item == {"enroll_status": OPT_OUT}):
            raise WriteRefused(f"write refused: creative feature {feature!r} must be exactly OPT_OUT")


def _check_multi_ads(value: Any) -> None:
    """Ровно {"enroll_status": "OPT_OUT"}: Multi-advertiser ads можно только выключить (ACL-1767)."""
    if value != {"enroll_status": OPT_OUT} or not isinstance(value, dict):
        raise WriteRefused("write refused: contextual_multi_ads may only be exactly OPT_OUT")


def _is_text_list(items: Any, kind: str, *, required: bool, limit_count: int = ASSET_FEED_MAX_TEXTS) -> bool:
    if not isinstance(items, list) or len(items) > limit_count or (required and not items):
        return False
    limit = ASSET_FEED_TEXT_MAX[kind]
    return all(isinstance(x, dict) and set(x) == {"text"} and isinstance(x["text"], str)
               and x["text"].strip() != "" and len(x["text"]) <= limit for x in items)


def _labels_of(item: dict) -> list[str] | None:
    """Метки файла: нет ключа - пусто; иначе ровно одна наша метка."""
    if "adlabels" not in item:
        return []
    raw = item["adlabels"]
    if not (isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], dict)
            and set(raw[0]) == {"name"} and isinstance(raw[0]["name"], str)
            and ASSET_LABEL_RE.fullmatch(raw[0]["name"])):
        return None
    return [raw[0]["name"]]


def _check_feed_form_button(spec: dict, ctas: Any, refuse: Any) -> None:
    """ACL-2528: кнопка ленты Instant Form: ровно один `{type, value}`, форма - числовой id, ссылка - заглушка."""
    items = spec["call_to_actions"]
    if not (isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict)
            and set(items[0]) == {"type", "value"}):
        refuse("call_to_actions must hold exactly one {type, value} button")
    button = items[0]
    if not (isinstance(ctas, list) and len(ctas) == 1 and button["type"] == ctas[0]):
        refuse("call_to_actions button type must equal call_to_action_types")
    value = button["value"]
    if not (isinstance(value, dict) and LEAD_FORM_KEY in value and set(value) <= {LEAD_FORM_KEY, "link"}):
        refuse("call_to_actions value may hold only lead_gen_form_id and the form link")
    if not (isinstance(value[LEAD_FORM_KEY], str) and LEAD_FORM_ID_RE.fullmatch(value[LEAD_FORM_KEY])):
        refuse("lead_gen_form_id must be the numeric id of a Page form")
    if "link" in value and value["link"] != LEAD_FEED_LINK:
        refuse("call_to_actions link must be the Instant Form placeholder link")


def _check_customization_spec(cs: Any, refuse: Any) -> None:
    """Площадки одного правила: непустой объект из трёх известных ключей со списками известных значений."""
    if not (isinstance(cs, dict) and cs and set(cs) <= {"publisher_platforms", "facebook_positions",
                                                       "instagram_positions"}):
        refuse("customization_spec keys are not allowed")
    for key, allowed_values in (("publisher_platforms", RULE_PLATFORMS),
                                ("facebook_positions", RULE_FACEBOOK_POSITIONS),
                                ("instagram_positions", RULE_INSTAGRAM_POSITIONS)):
        if key in cs and not (isinstance(cs[key], list) and cs[key]
                              and all(isinstance(x, str) and x in allowed_values for x in cs[key])):
            refuse(f"{key} value is not allowed")


def _instant_labelled_list(spec: dict, kind: str, refuse: Any, *, texts: bool, files: bool = False) -> list:
    """Список ассетов размеченной ленты: у каждого ровно наши метки (первый - обе, остальные - основную).

    ACL-2611: `files` - список файлов (1-2): один файл несёт обе метки, два - основной метку основного правила,
    вертикальный метку вертикального.
    """
    items = spec.get(kind)
    main, vertical = instant_labels(kind)
    cap = ASSET_FEED_MAX_TEXTS if texts else (ASSET_FEED_MAX_MEDIA if files else 1)
    if not (isinstance(items, list) and 1 <= len(items) <= cap):
        refuse(f"{kind} must hold 1-{cap} items")
    for n, item in enumerate(items):
        want = [main, vertical] if n == 0 else [main]
        if files and len(items) == 2:
            want = [main] if n == 0 else [vertical]
        if not isinstance(item, dict):
            refuse(f"{kind} item must be an object")
        labels = item.get("adlabels")
        if not (isinstance(labels, list) and labels == [{"name": x} for x in want]):
            refuse(f"{kind} item {n + 1} must carry exactly the labels {want}")
    return items


def _has_labelled_text(spec: dict, kind: str) -> bool:
    items = spec.get(kind)
    return isinstance(items, list) and any(isinstance(x, dict) and "adlabels" in x for x in items)


def _check_labelled_file_item(media: Any, media_kind: str, refuse: Any) -> None:
    """Один файл размеченной ленты: точный набор ключей, id по шаблону, https-миниатюра."""
    if media_kind == "images":
        ok = set(media) == {"hash", "adlabels"} and isinstance(media["hash"], str)             and bool(IMAGE_HASH_RE.fullmatch(media["hash"]))
    else:
        thumb = media.get("thumbnail_url")
        ok = set(media) == {"video_id", "thumbnail_url", "adlabels"}             and isinstance(media["video_id"], str) and bool(VIDEO_ID_RE.fullmatch(media["video_id"]))             and isinstance(thumb, str) and thumb.startswith("https://")
    if not ok:
        refuse(f"{media_kind} item is not allowed")


def _check_website_labelled_feed(spec: dict, media_kind: str, refuse: Any) -> None:
    """ACL-2611: Website, несколько текстов + вертикальный файл - размеченная лента (форма Ads Manager, ACL-2584).

    ACL-3080 (Q3): или один файл с обеими метками (набор из 2+ объявлений вместо Dynamic Creative; так у Instant Form
    ACL-2584 принято вживую, у Website - ждёт PAUSED-приёмки владельца).
    Два файла (основной и вертикальный) с метками, тексты 1-5 непустых: все с основной меткой, первый ещё с
    вертикальной; ссылка https с обеими метками; два правила, каждое называет метки всех видов ассета.
    ACL-3121: без заголовка - ровно один пустой (`""`) с обеими метками, как Ads Manager отправил объявление без
    заголовка (HAR ACL-2584, у Instant Form принят); любые другие пустые тексты - отказ.
    """
    present = [k for k in ("bodies", "titles", "descriptions") if k in spec] + ["link_urls", media_kind]
    if "titles" not in spec:
        refuse("titles must be present: 1-5 non-empty texts, or exactly one empty text when the ad has no headline")
    for kind in ("bodies", "titles", "descriptions"):
        if kind not in spec:
            continue
        limit = ASSET_FEED_TEXT_MAX[kind]
        items = _instant_labelled_list(spec, kind, refuse, texts=True)
        # ACL-3121 (as ACL-2584): the ONE empty text allowed is a lone title "" (no headline, as Ads Manager sent it).
        no_headline = kind == "titles" and len(items) == 1
        for item in items:
            text = item.get("text")
            if set(item) != {"text", "adlabels"} or not isinstance(text, str)                     or not (text.strip() or (no_headline and text == "")):
                refuse(f"{kind} must hold non-empty texts with labels only")
            if len(text) > limit:
                refuse(f"{kind} text is {len(text)} characters long, the limit is {limit}")
    files = _instant_labelled_list(spec, media_kind, refuse, texts=False, files=True)
    if len(files) not in (1, 2):
        refuse(f"{media_kind} must hold one file with both labels, or the main and the Stories/Reels file")
    for item in files:
        _check_labelled_file_item(item, media_kind, refuse)
    link = _instant_labelled_list(spec, "link_urls", refuse, texts=False)[0]
    if set(link) != {"website_url", "adlabels"} or not (isinstance(link["website_url"], str)
                                                         and link["website_url"].startswith("https://")):
        refuse("link_urls must hold one https website_url")
    ctas = spec.get("call_to_action_types")
    if not (isinstance(ctas, list) and len(ctas) == 1 and ctas[0] in CTA_WEBSITE):
        refuse("call_to_action_types must hold one allowed button")
    want = "SINGLE_IMAGE" if media_kind == "images" else "SINGLE_VIDEO"
    if spec.get("ad_formats") != [want]:
        refuse(f"ad_formats must be exactly [{want!r}]")
    if spec.get(INSTANT_OPTIMIZATION_KEY) != INSTANT_OPTIMIZATION:
        # ACL-2845 (live 20.11): without it Meta treats Arabic texts as a language asset feed (2490266).
        refuse(f"a labelled Website feed needs {INSTANT_OPTIMIZATION_KEY} {INSTANT_OPTIMIZATION}")
    rules = spec.get("asset_customization_rules")
    if not (isinstance(rules, list) and len(rules) == 2):
        refuse("a labelled feed needs exactly two rules")
    for n, rule in enumerate(rules):
        label_keys = {INSTANT_ASSET_KINDS[k][1]: instant_labels(k)[n] for k in present}
        if not (isinstance(rule, dict) and set(rule) == {"customization_spec"} | set(label_keys)):
            refuse("rule keys are not allowed")
        for key, name in label_keys.items():
            if rule[key] != {"name": name}:
                refuse(f"rule {key} must name {name!r}")
        if n == 0:
            # Live 19.11: the main rule is the empty catch-all (default rule), like Ads Manager and the Instant Form.
            if rule["customization_spec"] != {}:
                refuse("the main rule must be the empty catch-all")
            continue
        _check_customization_spec(rule["customization_spec"], refuse)


def _check_instant_feed(spec: dict, refuse: Any) -> None:
    """ACL-2584: ЕДИНСТВЕННАЯ форма ленты Instant Form (вариант A2 из Ads Manager); всё иное - отказ.

    Рядом с `object_story_spec` (проверен выше): тексты с метками, один файл с двумя метками, ссылка-заглушка формы
    с двумя метками, кнопка формы, `optimization_type: PLACEMENT` и ровно два правила: основное (все тексты) и
    вертикальное (первый текст). Заголовок: 1-5 непустых текстов либо ровно один пустой (`""`) с обеими метками -
    так Ads Manager отправил объявление без заголовка (HAR владельца); любые другие пустые тексты - отказ.
    """
    allowed = {"bodies", "titles", "descriptions", "images", "videos", "link_urls", "call_to_action_types",
               "call_to_actions", "ad_formats", "optimization_type", "asset_customization_rules"}
    extra = sorted(set(spec) - allowed)
    if extra:
        refuse(f"key {extra[0]!r} is not allowed")
    if spec.get(INSTANT_OPTIMIZATION_KEY) != INSTANT_OPTIMIZATION:
        refuse(f"an Instant Form feed needs {INSTANT_OPTIMIZATION_KEY} {INSTANT_OPTIMIZATION}")
    has_images, has_videos = bool(spec.get("images")), bool(spec.get("videos"))
    if has_images == has_videos or ("images" in spec and "videos" in spec):
        refuse("needs either images or videos")
    media_kind = "images" if has_images else "videos"
    if "titles" not in spec:
        refuse("titles must be present: 1-5 non-empty texts, or exactly one empty text when the ad has no headline")
    present = [k for k in ("bodies", "titles", "descriptions") if k in spec] + ["link_urls", media_kind]
    for kind in ("bodies", "titles", "descriptions"):
        if kind not in spec:
            continue
        items = _instant_labelled_list(spec, kind, refuse, texts=True)
        limit = ASSET_FEED_TEXT_MAX[kind]
        # ACL-2584: the ONE empty text allowed is a lone title "" (no headline, as Ads Manager sent it).
        no_headline = kind == "titles" and len(items) == 1
        for item in items:
            text = item.get("text")
            if set(item) != {"text", "adlabels"} or not isinstance(text, str)                     or not (text.strip() or (no_headline and text == "")):
                refuse(f"{kind} must hold non-empty texts with labels only")
            if len(text) > limit:
                refuse(f"{kind} text is {len(text)} characters long, the limit is {limit}")
    for media in _instant_labelled_list(spec, media_kind, refuse, texts=False, files=True):
        if media_kind == "images":
            ok = set(media) == {"hash", "adlabels"} and isinstance(media["hash"], str) \
                and bool(IMAGE_HASH_RE.fullmatch(media["hash"]))
        else:
            thumb = media.get("thumbnail_url")
            ok = set(media) == {"video_id", "thumbnail_url", "adlabels"} \
                and isinstance(media["video_id"], str) and bool(VIDEO_ID_RE.fullmatch(media["video_id"])) \
                and isinstance(thumb, str) and thumb.startswith("https://")
        if not ok:
            refuse(f"{media_kind} item is not allowed")
    link = _instant_labelled_list(spec, "link_urls", refuse, texts=False)[0]
    if set(link) != {"website_url", "adlabels"} or link["website_url"] != LEAD_FEED_LINK:
        refuse("link_urls must hold the Instant Form placeholder link")
    ctas = spec.get("call_to_action_types")
    if not (isinstance(ctas, list) and len(ctas) == 1 and ctas[0] in CTA_FORM):
        refuse("call_to_action_types must hold one allowed button")
    if "call_to_actions" not in spec:
        refuse("an Instant Form feed needs the form button")
    _check_feed_form_button(spec, ctas, refuse)
    want = "SINGLE_IMAGE" if media_kind == "images" else "SINGLE_VIDEO"
    if spec.get("ad_formats") != [want]:
        refuse(f"ad_formats must be exactly [{want!r}]")
    rules = spec.get("asset_customization_rules")
    if not (isinstance(rules, list) and len(rules) == 2):
        refuse("an Instant Form feed needs exactly two rules (main and Stories/Reels)")
    for n, rule in enumerate(rules):
        # Порядок: основное правило, затем вертикальное (как в Ads Manager).
        label_keys = {INSTANT_ASSET_KINDS[k][1]: instant_labels(k)[n] for k in present}
        if not (isinstance(rule, dict) and set(rule) == {"customization_spec"} | set(label_keys)):
            refuse("rule keys are not allowed")
        for key, name in label_keys.items():
            if rule[key] != {"name": name}:
                refuse(f"rule {key} must name {name!r}")
        cs = rule["customization_spec"]
        if n == 0:
            if cs != {}:
                # ACL-2584: only the empty catch-all keeps the several-text editor of Ads Manager.
                refuse("the main rule must be the empty catch-all")
            continue
        _check_customization_spec(cs, refuse)
        if not (cs.get("facebook_positions") or cs.get("instagram_positions")):
            # Platforms alone would make the two rules overlap completely.
            refuse("a rule with publisher_platforms needs position lists")
        for key, vertical in INSTANT_VERTICAL_POSITIONS.items():
            values = cs.get(key) or []
            inside = [x for x in values if x in vertical]
            if (n == 1 and len(inside) != len(values)) or (n == 0 and inside):
                refuse(f"{key} of the {'Stories/Reels' if n else 'main'} rule are not allowed")


def _check_asset_feed(spec: Any, creative: dict, on_ad: bool = False) -> None:
    """Закрытая схема `asset_feed_spec` (ACL-1774); всё сверх неё - отказ.

    Рядом допустим `object_story_spec` со Страницей и проверенной Instagram-идентичностью: формат объявления
    (`link_data`/`video_data`) вместе с лентой ассетов Meta не принимает, и мы его не даём.
    Форма лидов (ACL-2528) допустима только при `on_ad` и только в кнопке ленты `call_to_actions[0].value`;
    лента Instant Form - один файл, без правил площадок, ссылка - заглушка формы, кнопка - из списка формы.
    """
    def refuse(why: str) -> None:
        raise WriteRefused(f"write refused: asset_feed_spec {why}")

    if not isinstance(spec, dict):
        refuse("must be an object")
    if not on_ad:
        allowed = {"bodies", "titles", "descriptions", "images", "videos", "link_urls",
                   "call_to_action_types", "ad_formats", "asset_customization_rules", INSTANT_OPTIMIZATION_KEY}
        extra = sorted(set(spec) - allowed)
        if extra:
            refuse(f"key {extra[0]!r} is not allowed")
    story = creative.get("object_story_spec")
    if not (isinstance(story, dict) and set(story) <= {"page_id", INSTAGRAM_KEY}
            and isinstance(story.get("page_id"), str)):
        refuse("needs object_story_spec with page_id and optional Instagram identity only")
    if on_ad:
        _check_instant_feed(spec, refuse)  # ACL-2584: the only Instant Form feed shape; the rest is Website
        return
    has_images, has_videos = bool(spec.get("images")), bool(spec.get("videos"))
    if has_images == has_videos or ("images" in spec and "videos" in spec):
        refuse("needs either images or videos")
    kind = "images" if has_images else "videos"
    media = spec[kind]
    if not (isinstance(media, list) and 1 <= len(media) <= ASSET_FEED_MAX_MEDIA):
        refuse(f"{kind} must hold 1-{ASSET_FEED_MAX_MEDIA} files")
    if any(_has_labelled_text(spec, k) for k in ("bodies", "titles", "descriptions")):
        # ACL-2611: тексты с метками правил + два файла; ACL-3080 (BC-1): или один файл с обеими метками.
        _check_website_labelled_feed(spec, kind, refuse)
        return
    if INSTANT_OPTIMIZATION_KEY in spec:
        refuse(f"key {INSTANT_OPTIMIZATION_KEY!r} is not allowed")  # ACL-2845: only the labelled Website feed sends it
    cap = ASSET_FEED_TEXTS_WITH_RULES if len(media) > 1 else ASSET_FEED_MAX_TEXTS
    for kind_name in ("bodies", "titles", "descriptions"):
        # Длина - отдельная причина: «1-N текстов» скрыла бы её (ACL-1774).
        limit = ASSET_FEED_TEXT_MAX[kind_name]
        for x in spec.get(kind_name) or []:
            if isinstance(x, dict) and isinstance(x.get("text"), str) and len(x["text"]) > limit:
                refuse(f"{kind_name} text is {len(x['text'])} characters long, the limit is {limit}")
    # ACL-2474: Meta принял ленту без основного текста, но с заголовком (живой прогон 08.11, job 893dd606), поэтому
    # `bodies` можно не давать вовсе. `titles` обязателен.
    # ACL-3030: без заголовка - ровно один пустой (`[{"text": ""}]`), как Ads Manager шлёт и Meta принял у Instant
    # Form (ACL-2584); любые другие пустые тексты - отказ.
    if "bodies" in spec and not _is_text_list(spec["bodies"], "bodies", required=True, limit_count=cap):
        refuse(f"bodies must hold 1-{cap} non-empty texts, or be left out")
    if spec.get("titles") != [{"text": ""}] and not _is_text_list(spec.get("titles"), "titles", required=True,
                                                                  limit_count=cap):
        refuse(f"titles must hold 1-{cap} non-empty texts, or exactly one empty text when the ad has no headline")
    if "descriptions" in spec and not _is_text_list(spec["descriptions"], "descriptions", required=True,
                                                    limit_count=cap):
        refuse(f"descriptions must hold 1-{cap} non-empty texts")
    names: list[str] = []
    for item in media:
        if not isinstance(item, dict):
            refuse(f"{kind} item must be an object")
        if kind == "images":
            ok = set(item) <= {"hash", "adlabels"} and isinstance(item.get("hash"), str) \
                and bool(IMAGE_HASH_RE.fullmatch(item["hash"]))
        else:
            thumb = item.get("thumbnail_url")
            ok = set(item) <= {"video_id", "thumbnail_url", "adlabels"} \
                and isinstance(item.get("video_id"), str) and bool(VIDEO_ID_RE.fullmatch(item["video_id"])) \
                and isinstance(thumb, str) and thumb.startswith("https://")
        labels = _labels_of(item) if ok else None
        if not ok or labels is None:
            refuse(f"{kind} item is not allowed")
        names += labels
    if len(set(names)) != len(names):
        refuse("file labels must differ")
    if "link_urls" in spec:
        links = spec["link_urls"]
        if not (isinstance(links, list) and len(links) == 1 and isinstance(links[0], dict)
                and set(links[0]) == {"website_url"} and isinstance(links[0]["website_url"], str)
                and links[0]["website_url"].startswith("https://")):
            refuse("link_urls must hold one https website_url")
    ctas = spec.get("call_to_action_types")
    if not (isinstance(ctas, list) and len(ctas) == 1 and ctas[0] in CTA_WEBSITE):
        refuse("call_to_action_types must hold one allowed button")
    want = "SINGLE_IMAGE" if kind == "images" else "SINGLE_VIDEO"
    if spec.get("ad_formats") != [want]:
        refuse(f"ad_formats must be exactly [{want!r}]")
    rules = spec.get("asset_customization_rules")
    if len(media) == 1:
        if "asset_customization_rules" in spec:
            refuse("rules need two files")
        if names:
            refuse("a single file takes no label")
        return
    # Два файла: метки обязательны и ровно два правила (Meta требует минимум два).
    if len(names) != 2:
        refuse("two files need a label each")
    if not (isinstance(rules, list) and len(rules) == 2):
        refuse("two files need exactly two rules")
    label_key = "image_label" if kind == "images" else "video_label"
    used: list[str] = []
    for rule in rules:
        if not (isinstance(rule, dict) and set(rule) == {"customization_spec", label_key}):
            refuse("rule keys are not allowed")
        lab = rule[label_key]
        if not (isinstance(lab, dict) and set(lab) == {"name"} and lab["name"] in names):
            refuse("rule label must name one of the files")
        used.append(lab["name"])
        _check_customization_spec(rule["customization_spec"], refuse)
    if sorted(used) != sorted(names):
        refuse("each file needs its own rule")


def _check_cta(spec: Any, on_ad: bool = False) -> None:
    """Тип кнопки — из списка; всё прочее Graph отвергнет, мы не даём и отправить (ACL-1767)."""
    if not isinstance(spec, dict):
        return
    # Назначение известно, когда вызывающий сказал `on_ad` (Instant Form): тогда список формы,
    # без «Order now». Иначе - список сайта (он шире и включает список формы).
    allowed = CTA_FORM if on_ad else CTA_WEBSITE
    for fmt in LEAD_FORM_FORMATS:
        data = spec.get(fmt)
        if not isinstance(data, dict) or "call_to_action" not in data:
            continue
        cta = data["call_to_action"]      # null тоже отказ, как в слое страницы
        if not (isinstance(cta, dict) and cta.get("type") in allowed):
            raise WriteRefused("write refused: call_to_action.type is not on the allowed list")


def _check_targeting(t: Any) -> None:
    """Закрытый список ключей таргетинга и допустимые значения новых полей (ACL-1767)."""
    if not isinstance(t, dict):
        raise WriteRefused("write refused: targeting must be an object")
    extra = sorted(set(t) - TARGETING_KEYS)
    if extra:
        raise WriteRefused(f"write refused: targeting key {extra[0]!r} is not allowed")
    if "genders" in t:
        g = t["genders"]
        if not (isinstance(g, list) and g and all(type(x) is int and x in GENDER_VALUES for x in g)):
            raise WriteRefused("write refused: targeting.genders may hold only 1 and 2")
    if "device_platforms" in t:
        d = t["device_platforms"]
        if not (isinstance(d, list) and d and all(x in DEVICE_PLATFORMS for x in d)):
            raise WriteRefused("write refused: targeting.device_platforms may hold only mobile and desktop")
    if "user_os" in t:
        o = t["user_os"]
        if not (isinstance(o, list) and o and all(isinstance(x, str) and USER_OS_RE.fullmatch(x) for x in o)):
            raise WriteRefused("write refused: targeting.user_os value is not allowed")
    if "locales" in t:
        loc = t["locales"]
        if not (isinstance(loc, list) and loc and all(type(x) is int and x > 0 for x in loc)):
            raise WriteRefused("write refused: targeting.locales must be a list of numeric ids")


def _without_lead_form(edge: str, checked: dict, on_ad: bool) -> dict:
    """Копия параметров БЕЗ разрешённых `lead_gen_form_id` (ACL-1775, ACL-2528).

    Разрешённые места, и значение там - ровно {lead_gen_form_id: "<цифры>"} (в ленте допустима ещё заглушка `link`):
    1. креатив → object_story_spec → link_data|video_data → call_to_action → value;
    2. креатив → asset_feed_spec → call_to_actions[0] → value (лента Instant Form, ACL-2528).
    Ключ в любом другом месте остаётся в копии, и `_walk` его отвергнет.
    Без `on_ad` (набор объявлений плана не ON_AD) форма не допускается и там.
    """
    if edge != "adcreatives":
        return checked
    out = checked

    def verify(value: dict, extra: frozenset[str]) -> None:
        if not on_ad:
            raise WriteRefused("write refused: lead_gen_form_id is allowed only when the ad set "
                               "of the same plan is ON_AD")
        form = value[LEAD_FORM_KEY]
        if not (isinstance(form, str) and LEAD_FORM_ID_RE.fullmatch(form)):
            raise WriteRefused("write refused: lead_gen_form_id must be the numeric id of a Page form")
        if not set(value) <= {LEAD_FORM_KEY} | extra:
            raise WriteRefused("write refused: call_to_action.value may hold only lead_gen_form_id "
                               "next to an Instant Form")

    spec = checked.get("object_story_spec")
    if isinstance(spec, dict):
        for fmt in LEAD_FORM_FORMATS:
            data = spec.get(fmt)
            cta = data.get("call_to_action") if isinstance(data, dict) else None
            value = cta.get("value") if isinstance(cta, dict) else None
            if not (isinstance(value, dict) and LEAD_FORM_KEY in value):
                continue
            verify(value, frozenset())
            out = copy.deepcopy(checked)
            del out["object_story_spec"][fmt]["call_to_action"]["value"][LEAD_FORM_KEY]
            break
    feed = checked.get(ASSET_FEED_KEY)
    buttons = feed.get("call_to_actions") if isinstance(feed, dict) else None
    if isinstance(buttons, list) and len(buttons) == 1 and isinstance(buttons[0], dict):
        value = buttons[0].get("value")
        if isinstance(value, dict) and LEAD_FORM_KEY in value:
            verify(value, frozenset({"link"}))
            if out is checked:
                out = copy.deepcopy(checked)
            del out[ASSET_FEED_KEY]["call_to_actions"][0]["value"][LEAD_FORM_KEY]
    return out


def _count_key(value: Any, key: str) -> int:
    if isinstance(value, dict):
        return sum((1 if k == key else 0) + _count_key(v, key) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return sum(_count_key(v, key) for v in value)
    return 0


def _check_instagram(edge: str, checked: dict) -> None:
    """`instagram_user_id` - ровно один раз, прямым ключом object_story_spec креатива, строка из цифр (ACL-1896)."""
    seen = _count_key(checked, INSTAGRAM_KEY)
    if not seen:
        return
    story = checked.get("object_story_spec") if edge == "adcreatives" else None
    value = story.get(INSTAGRAM_KEY) if isinstance(story, dict) else None
    if seen != 1 or not isinstance(story, dict) or INSTAGRAM_KEY not in story:
        raise WriteRefused(f"write refused: {INSTAGRAM_KEY} is allowed only in object_story_spec of a creative")
    if not (isinstance(value, str) and INSTAGRAM_ID_RE.fullmatch(value)):
        raise WriteRefused(f"write refused: {INSTAGRAM_KEY} must be the numeric id of an Instagram account")

class ServedChunk:
    """ACL-2629: a window [offset, offset+length) of a file on disk, handed to the page's Web Worker piece by
    piece instead of being copied into the page (the old staged path). Holds no bytes itself.

    `source` must offer `read_range(offset, n)` (`creator.LargeFile`). `len()` is the chunk length, so the
    chunk-size checks apply to it exactly as to bytes.
    """

    def __init__(self, source: Any, offset: int, length: int):
        if not (isinstance(offset, int) and isinstance(length, int)) or offset < 0 or length < 1:
            raise ValueError("a served chunk needs a non-negative offset and a positive length")
        self.source = source
        self.offset = offset
        self.length = length

    def __len__(self) -> int:
        return self.length

    def read(self, rel: int, n: int) -> bytes:
        """Bytes [rel, rel+n) of the chunk; never outside the window."""
        if rel < 0 or n < 0 or rel + n > self.length:
            raise ValueError("read outside the served chunk")
        return self.source.read_range(self.offset + rel, n) if n else b""

    def pieces(self, piece: int) -> list[tuple[int, int]]:
        """[(rel_offset, length)] covering the chunk in pieces of at most `piece` bytes."""
        piece = max(1, min(int(piece), UPLOAD_PIECE_MAX))
        return [(o, min(piece, self.length - o)) for o in range(0, self.length, piece)]

    def piece_hashes(self, piece: int) -> list[str]:
        import hashlib

        return [hashlib.sha256(self.read(o, n)).hexdigest() for o, n in self.pieces(piece)]


def _digits(value: Any) -> int | None:
    """Целое из int или строки цифр (не bool, не float); иначе None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and UPLOAD_NUMBER_RE.fullmatch(value):
        return int(value)
    return None


def _check_upload(params: dict, files: dict) -> None:
    """Фазы загрузки видео кусками (ACL-1891): имя фазы, числа, id сессии, размер куска."""
    phase = params.get("upload_phase")
    if not (isinstance(phase, str) and phase in UPLOAD_PHASES):
        raise WriteRefused("write refused: upload_phase must be start, transfer or finish")
    extra = sorted(set(params) - UPLOAD_KEYS[phase])
    if extra:
        raise WriteRefused(f"write refused: key {extra[0]!r} is not allowed in upload phase {phase}")
    if "waterfall_id" in params and not (isinstance(params["waterfall_id"], str)
                                         and UPLOAD_WATERFALL_RE.fullmatch(params["waterfall_id"])):
        raise WriteRefused("write refused: waterfall_id must be 32 lowercase hex characters")
    if phase == "start":
        size = _digits(params.get("file_size"))
        if not size or size > UPLOAD_FILE_MAX:
            raise WriteRefused("write refused: file_size must be a positive size within the video limit")
    else:
        sid = params.get("upload_session_id")
        if not (isinstance(sid, str) and UPLOAD_ID_RE.fullmatch(sid)):
            raise WriteRefused("write refused: upload_session_id must be the numeric id Meta returned")
    if phase == "transfer":
        off = _digits(params.get("start_offset"))
        if off is None or off >= UPLOAD_FILE_MAX:
            raise WriteRefused("write refused: start_offset must be a number inside the video limit")
    if phase == "finish":
        for key in ("title", "name"):
            if key in params and not (isinstance(params[key], str) and 0 < len(params[key]) <= 200):
                raise WriteRefused(f"write refused: {key} must be a short text")
    if phase == "transfer":
        if set(files) != {UPLOAD_CHUNK_FIELD}:
            raise WriteRefused(f"write refused: transfer needs exactly the file field {UPLOAD_CHUNK_FIELD!r}")
        chunk = files[UPLOAD_CHUNK_FIELD]
        if isinstance(chunk, ServedChunk):
            # ACL-2629: the bytes are read from the file by the controller and served to the worker piece by piece.
            if not 0 < len(chunk) <= UPLOAD_CHUNK_MAX:
                raise WriteRefused(f"write refused: a chunk must be 1..{UPLOAD_CHUNK_MAX} bytes")
            if chunk.offset != _digits(params.get("start_offset")):
                raise WriteRefused("write refused: the served chunk must start at start_offset")
        elif not isinstance(chunk, (bytes, bytearray)) or not 0 < len(chunk) <= UPLOAD_STAGED_CHUNK_MAX:
            raise WriteRefused(f"write refused: a chunk must be 1..{UPLOAD_STAGED_CHUNK_MAX} bytes")
    elif files:
        raise WriteRefused(f"write refused: upload phase {phase} takes no file")


def _is_file_api(params: dict) -> bool:
    return any(k in params for k in FILE_API_MARKERS)


def _check_file_api(params: dict, files: dict) -> None:
    """ACL-2639: the advideos phases of the Ads Manager file-API upload: closed keys per phase, exact values."""
    phase = params.get("upload_phase")
    if not (isinstance(phase, str) and phase in FILE_API_KEYS):
        raise WriteRefused("write refused: upload_phase must be start, transfer or finish")
    extra = sorted(set(params) - FILE_API_KEYS[phase])
    missing = sorted(FILE_API_KEYS[phase] - set(params))
    if extra or missing:
        raise WriteRefused(f"write refused: key {(extra or missing)[0]!r} is "
                           f"{'not allowed' if extra else 'required'} in upload phase {phase}")
    if files:
        raise WriteRefused(f"write refused: upload phase {phase} takes no file")
    if phase == "start":
        size = _digits(params["file_size"])
        if not size or size > UPLOAD_FILE_MAX or not isinstance(params["file_size"], str):
            raise WriteRefused("write refused: file_size must be a positive size within the video limit")
        if not (isinstance(params["waterfall_id"], str) and UPLOAD_WATERFALL_RE.fullmatch(params["waterfall_id"])):
            raise WriteRefused("write refused: waterfall_id must be 32 lowercase hex characters")
        if (params["file_extension"] != "mp4" or params["supports_chunking"] != "true"
                or params["supports_file_api"] != "true" or params["partition_start_offset"] != "0"
                or params["partition_end_offset"] != params["file_size"]):
            raise WriteRefused("write refused: the start of an upload must be one whole-file mp4 partition")
        return
    for key in ("upload_session_id", "video_id"):
        v = params[key]
        if not (isinstance(v, str) and UPLOAD_ID_RE.fullmatch(v)):
            raise WriteRefused(f"write refused: {key} must be the numeric id Meta returned")
    if phase == "transfer":
        end = _digits(params["end_offset"])
        if (params["start_offset"] != "0" or params["partition_start_offset"] != "0" or not end
                or end > UPLOAD_FILE_MAX or not isinstance(params["end_offset"], str)
                or params["partition_end_offset"] != params["end_offset"]):
            raise WriteRefused("write refused: the transfer must cover one whole-file partition from 0")
        h = params["fbuploader_video_file_chunk"]
        if not (isinstance(h, str) and len(h) <= FILE_HANDLE_MAX and FILE_HANDLE_RE.fullmatch(h)):
            raise WriteRefused("write refused: fbuploader_video_file_chunk must be the file handle of the upload")
    else:
        t = params["title"]
        if not (isinstance(t, str) and VIDEO_TITLE_RE.fullmatch(t)):
            raise WriteRefused("write refused: the video title must be its ACL tag name")


# ───────────────────────── lifetime-бюджет и расписание (ACL-1443) ─────────────────────────

#: `pacing_type` кампании: обычный показ или показ по расписанию (живое чтение Meta, 07.11.2026).
PACING_VALUES = (("standard",), ("day_parting",))
#: Окно `adset_schedule`: ровно эти ключи (с поясом кабинета). 0 = воскресенье.
SCHEDULE_KEYS = frozenset({"days", "start_minute", "end_minute", "timezone_type"})
SCHEDULE_TZ = "ADVERTISER"
#: Момент времени с явным смещением: «2026-11-10T09:00:00-0500».
_ISO_OFFSET_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{4}", re.ASCII)


def _int_only(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def schedule_window_problem(w: Any, *, with_tz: bool = True) -> str:
    """Одно окно расписания: пустая строка, если всё верно; иначе причина (English).

    Минуты кратны 60 (граница часа), 0..1440, start < end; дни - непустое множество 0..6.
    `with_tz=False` - окно плана (пояс добавляет бэкенд при записи).
    """
    keys = set(SCHEDULE_KEYS) if with_tz else set(SCHEDULE_KEYS) - {"timezone_type"}
    if not isinstance(w, dict) or set(w) != keys:
        return "each schedule window needs exactly days, start_minute and end_minute"
    days = w["days"]
    if (not isinstance(days, list) or not days or len(set(days)) != len(days)
            or any(not _int_only(d) or not 0 <= d <= 6 for d in days)):
        return "schedule days must be a non-empty list of different numbers 0-6 (0 = Sunday)"
    a, b = w["start_minute"], w["end_minute"]
    if not (_int_only(a) and _int_only(b)) or not 0 <= a < b <= 1440:
        return "schedule minutes must be whole numbers with 0 <= start < end <= 1440"
    if a % 60 or b % 60:
        return "schedule windows must start and end on a full hour"
    if with_tz and w["timezone_type"] != SCHEDULE_TZ:
        return "schedule windows must use the ad account time zone"
    return ""


def schedule_problem(windows: Any, *, with_tz: bool = True) -> str:
    """Список окон: непустой, каждое окно верно. Пустая строка - всё в порядке."""
    if not isinstance(windows, list) or not windows:
        return "the schedule must be a non-empty list of windows"
    for w in windows:
        why = schedule_window_problem(w, with_tz=with_tz)
        if why:
            return why
    return ""


def _check_lifetime_fields(edge: str, checked: dict) -> None:
    """Бюджет кампании - ровно один тип; расписание и конец - только вместе с lifetime."""
    if edge == "campaigns":
        daily, life = "daily_budget" in checked, "lifetime_budget" in checked
        # Оба сразу Meta не принимает; ни одного - прежние тесты/пути без бюджета (план всегда кладёт ровно один).
        if daily and life:
            raise WriteRefused("write refused: a campaign takes either daily_budget or lifetime_budget, not both")
        for key in ("daily_budget", "lifetime_budget"):
            if key in checked and not amount_ok(checked[key]):
                raise WriteRefused(f"write refused: {key} must be a positive whole number in minor units")
        if "pacing_type" in checked:
            pacing = checked["pacing_type"]
            if not (isinstance(pacing, list) and tuple(pacing) in PACING_VALUES):
                raise WriteRefused('write refused: pacing_type may only be ["standard"] or ["day_parting"]')
            if pacing == ["day_parting"] and not life:
                raise WriteRefused("write refused: day_parting needs a lifetime budget")
    elif edge == "adsets":
        if "bid_amount" in checked and not amount_ok(checked["bid_amount"]):
            raise WriteRefused("write refused: bid_amount must be a positive whole number in minor units")
        end = checked.get("end_time")
        if "end_time" in checked and not (isinstance(end, str) and _ISO_OFFSET_RE.fullmatch(end)):
            raise WriteRefused("write refused: end_time must be a date and time with an explicit UTC offset")
        if "adset_schedule" in checked:
            why = schedule_problem(checked["adset_schedule"])
            if why:
                raise WriteRefused(f"write refused: adset_schedule: {why}")
            if "end_time" not in checked:
                raise WriteRefused("write refused: adset_schedule needs end_time (lifetime budget)")


def check(act: str, method: str, path: str, params: dict | None,
          files: dict | None = None, *, on_ad: bool = False, children_active: bool = False) -> str:
    """Проверить запись. Возвращает ребро; иначе `WriteRefused`.

    `on_ad` — набор объявлений того же плана создаётся с `destination_type=ON_AD`
    (только тогда креатив может нести `lead_gen_form_id`).

    `children_active` (ACL-2114) — вызывающий подтвердил чтением, что кампания-родитель
    в статусе PAUSED. Только тогда набор объявлений/объявление (`adsets`, `ads`) может
    быть создан с `status=ACTIVE`: пока кампания на паузе, ничего не показывается.
    Кампания всегда PAUSED; вложенные статусы - только PAUSED.
    """
    if method != "POST":
        raise WriteRefused(f"write refused: method {method!r} (only POST; never DELETE)")
    m = _PATH_RE.fullmatch(path or "")
    if not m:
        raise WriteRefused("write refused: path must be /act_<id>/<edge>")
    if m.group(1) != act:
        raise WriteRefused("write refused: not the verified ad account")
    edge = m.group(2)
    if edge not in EDGE_KEYS:
        raise WriteRefused(f"write refused: edge {edge!r} is not on the allowlist")
    params = dict(params or {})
    if edge == "advideos" and "upload_phase" in params:
        if _is_file_api(params):
            _check_file_api(params, dict(files or {}))             # ACL-2639: the Ads Manager file-API upload
        else:
            _check_upload(params, dict(files or {}))
        return edge
    extra = sorted(set(params) - EDGE_KEYS[edge])
    if extra:
        raise WriteRefused(f"write refused: key {extra[0]!r} is not allowed on {edge}")
    child_active = (children_active is True and edge in CHILD_EDGES
                    and params.get("status") == ACTIVE)
    if edge in PAUSED_REQUIRED and params.get("status") != PAUSED and not child_active:
        raise WriteRefused(f"write refused: {edge} must be created with status PAUSED"
                           + (" (ACTIVE only for ad sets and ads under a confirmed PAUSED campaign)"
                              if edge in CHILD_EDGES else ""))
    checked = dict(params)
    if child_active:
        checked["status"] = PAUSED  # верхний статус разрешён выше; вложенные проверяет `_walk`
    for key in JSON_KEYS & set(params):
        checked[key] = _parsed(params[key], f"{edge}.{key}")
        if not isinstance(checked[key], (dict, list)):
            raise WriteRefused(f"write refused: {key} must be a JSON object or list")
    if "degrees_of_freedom_spec" in checked:
        _check_dof(checked["degrees_of_freedom_spec"])
    if MULTI_ADS_KEY in checked:
        _check_multi_ads(checked[MULTI_ADS_KEY])
    if ASSET_FEED_KEY in checked:
        _check_asset_feed(checked[ASSET_FEED_KEY], checked, on_ad)
    if edge == "adcreatives":
        _check_cta(checked.get("object_story_spec"), on_ad)
    if edge == "adsets" and "targeting" in checked:
        _check_targeting(checked["targeting"])
    if DYNAMIC_KEY in checked and checked[DYNAMIC_KEY] is not True:
        raise WriteRefused(f"write refused: {DYNAMIC_KEY} may only be true")
    if edge == "adsets" and checked.get(DYNAMIC_KEY) is True and checked.get("destination_type") == "ON_AD":
        # ACL-2584: an Instant Form ad set is never Dynamic Creative (its feed uses placement rules).
        raise WriteRefused(f"write refused: an Instant Form (ON_AD) ad set may not set {DYNAMIC_KEY}")
    if edge == "ads" and "creative" in checked:
        # Объявление ссылается на готовый креатив — и только (ревью R5-M1:
        # встроенный креатив провёз бы свой degrees_of_freedom_spec).
        creative = checked["creative"]
        if not (isinstance(creative, dict) and set(creative) == {"creative_id"}
                and isinstance(creative["creative_id"], (str, int))):
            raise WriteRefused("write refused: an ad may only reference a creative by creative_id")
    _check_lifetime_fields(edge, checked)
    _check_instagram(edge, checked)
    _walk(_without_lead_form(edge, checked, on_ad), edge)
    files = dict(files or {})
    want = FILE_FIELDS.get(edge)
    if files:
        if not want or set(files) != {want}:
            raise WriteRefused(f"write refused: file field not allowed on {edge}")
    elif want:
        raise WriteRefused(f"write refused: {edge} needs a file in field {want!r}")
    return edge


# ───────────────────────── создание формы лидов (ACL-1776) ─────────────────────────
#
# Отдельная цепочка: одно ребро Страницы, явный список ключей, никаких условий.
# Зеркало на странице-помощнике (`token_capture`, функция `checkForm`) читает ту же
# таблицу из `policy_for_form_create()`.

FORM_EDGE = "leadgen_forms"
#: Ключи верхнего уровня запроса. `tos_accepted` сюда не попадёт никогда.
FORM_KEYS = frozenset({"name", "questions", "privacy_policy", "thank_you_page", "context_card",
                       "question_page_custom_headline", "locale", "follow_up_action_url",
                       "is_optimized_for_quality", "block_display_for_non_targeted_viewer",
                       "background_image_option", "conditional_logic", "end_pages"})
#: ACL-2579: the only intro background choice allowed, and only together with context_card.cover_photo_id.
FORM_BACKGROUND_OPTIONS = ("UPLOAD",)
#: Булевы ключи верхнего уровня (ACL-2053): только true/false, не строки и не числа.
FORM_BOOL_KEYS = frozenset({"is_optimized_for_quality", "block_display_for_non_targeted_viewer"})
#: Ключи, которые Graph читает как JSON (строку разбираем до проверок, как у `act_X`).
FORM_JSON_KEYS = frozenset({"questions", "privacy_policy", "thank_you_page", "context_card",
                            "conditional_logic", "end_pages"})
#: Допустимые ключи вложенных объектов.
FORM_NESTED: dict[str, list[str]] = {
    "privacy_policy": ["link_text", "url"],
    "thank_you_page": ["body", "button_text", "button_type", "title", "website_url"],
    "context_card": ["button_text", "content", "cover_photo_id", "style", "title"],
    "question": ["key", "label", "options", "type"],
    "option": ["key", "value"],
    # ACL-2178: answer conditions. Create shape proven on Doc120 (03.11) and in the owner's HAR (11.11):
    # `logic_data` is an object keyed `customized_N`; Meta reads it back as a list of {key, value}.
    "conditional_logic": ["logic_data", "version"],
    "destination": ["destination_id", "destination_type"],
    "end_pages": ["disqualified_end_components", "thank_you_pages"],
    "thank_you_end_page": ["body", "button_text", "button_type", "name", "title", "website_url"],
    # The non-lead page refuses `button_type` on create (Meta sets VIEW_WEBSITE itself).
    "non_lead_end_page": ["body", "button_text", "name", "title", "website_url"],
}
#: ACL-2178: destination kinds of a condition and the ids each one may carry.
FORM_DEST_QUESTION, FORM_DEST_THANKS, FORM_DEST_DISQUALIFIED = "QUESTION", "THANK_YOU_PAGE", "DISQUALIFIED_END_COMPONENT"
FORM_DEST_TYPES = (FORM_DEST_QUESTION, FORM_DEST_THANKS, FORM_DEST_DISQUALIFIED)
FORM_DEST_THANKS_ID, FORM_DEST_DISQUALIFIED_ID = "thank_you_page_0", "disqualified_page_0"
FORM_LOGIC_KEY_RE = r"^customized_[0-9]{1,2}$"
FORM_LOGIC_VERSION = 1
FORM_QUESTION_TYPES = ("CUSTOM", "EMAIL", "FIRST_NAME", "FULL_NAME", "LAST_NAME", "PHONE")
#: `NONE` - кнопки нет (нет ссылки на сайт): `button_type` у thank_you_page обязателен
#: (справочник Meta page/leadgen_forms), для «без ссылки» там предусмотрен `NONE`.
FORM_BUTTON_TYPES = ("VIEW_WEBSITE", "NONE")
FORM_CARD_STYLES = ("PARAGRAPH_STYLE",)
FORM_MAX_QUESTIONS = 15
FORM_MAX_OPTIONS = 20
FORM_MAX_TEXT = 1000
#: Имя формы несёт метку робота и хэш содержания (ключ идемпотентности).
FORM_NAME_RE = r" · ACL [0-9a-f]{6}$"
FORM_PAGE_RE = r"^[0-9]{1,25}$"
FORM_LOCALE_RE = r"^[A-Z]{2}_[A-Z]{2}$"
#: ACL-2188: id существующего фото Страницы в context_card. Только строка из цифр; `cover_photo` (файл) отказ.
FORM_PHOTO_ID_RE = r"^[0-9]{1,25}$"
FORM_URL_RE = r"^https://[^\s/?#:]+\.[^\s/?#:]+(:\d+)?([/?#]\S*)?$"
#: Ключи, которых нет нигде и на любой глубине (условия, токены, обходные пути).
FORM_FORBIDDEN_ANYWHERE = frozenset({"tos_accepted", "leadgen_tos_accepted", "tos", "terms",
                                     "terms_accepted", "access_token", "method", "_method", "batch",
                                     "suppress_http_code", "status", "execution_options"})


def policy_for_form_create(page: str = "") -> dict:
    """Таблица цепочки форм для страницы-помощника (JSON-сериализуемая)."""
    return {
        "edge": FORM_EDGE, "page": str(page or ""), "keys": sorted(FORM_KEYS), "bool_keys": sorted(FORM_BOOL_KEYS), "json_keys": sorted(FORM_JSON_KEYS),
        "nested": {k: list(v) for k, v in FORM_NESTED.items()},
        "question_types": list(FORM_QUESTION_TYPES), "button_types": list(FORM_BUTTON_TYPES),
        "card_styles": list(FORM_CARD_STYLES), "max_questions": FORM_MAX_QUESTIONS,
        "max_options": FORM_MAX_OPTIONS, "max_text": FORM_MAX_TEXT,
        "name_re": FORM_NAME_RE, "page_re": FORM_PAGE_RE, "locale_re": FORM_LOCALE_RE,
        "photo_id_re": FORM_PHOTO_ID_RE, "background_options": list(FORM_BACKGROUND_OPTIONS),
        "logic": {"version": FORM_LOGIC_VERSION, "key_re": FORM_LOGIC_KEY_RE, "dest_types": list(FORM_DEST_TYPES),
                  "thanks_id": FORM_DEST_THANKS_ID, "disqualified_id": FORM_DEST_DISQUALIFIED_ID},
        "url_re": FORM_URL_RE, "forbidden": sorted(FORM_FORBIDDEN_ANYWHERE),
    }


def _form_forbidden_walk(value: Any, where: str) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            low = str(key).lower()
            parts = set(re.split(r"[^a-z0-9]+", low))
            if low in FORM_FORBIDDEN_ANYWHERE or parts & {"tos", "terms"} or "tos_accepted" in low:
                raise WriteRefused(f"write refused: key {key!r} is not allowed ({where}); "
                                   "the robot never accepts Lead Ads terms")
            _form_forbidden_walk(item, where)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _form_forbidden_walk(item, where)


def _form_text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WriteRefused(f"write refused: {what} must be a non-empty string")
    if len(value) > FORM_MAX_TEXT:
        raise WriteRefused(f"write refused: {what} is too long")
    return value


def _form_url(value: Any, what: str) -> None:
    if not (isinstance(value, str) and re.match(FORM_URL_RE, value.strip(), re.I)):
        raise WriteRefused(f"write refused: {what} must be an https:// URL")


def _form_keys(obj: Any, kind: str, what: str) -> dict:
    if not isinstance(obj, dict):
        raise WriteRefused(f"write refused: {what} must be an object")
    extra = sorted(set(obj) - set(FORM_NESTED[kind]))
    if extra:
        raise WriteRefused(f"write refused: key {extra[0]!r} is not allowed in {what}")
    return obj


def _check_form_question(q: Any, i: int) -> None:
    where = f"questions[{i}]"
    q = _form_keys(q, "question", where)
    kind = q.get("type")
    if kind not in FORM_QUESTION_TYPES:
        raise WriteRefused(f"write refused: {where}.type {kind!r} is not allowed")
    if kind == "CUSTOM":
        _form_text(q.get("key"), f"{where}.key")
        _form_text(q.get("label"), f"{where}.label")
    elif set(q) != {"type"}:
        raise WriteRefused(f"write refused: a {kind} question carries only its type")
    if "options" in q:
        opts = q["options"]
        if kind != "CUSTOM" or not isinstance(opts, list) or not (1 <= len(opts) <= FORM_MAX_OPTIONS):
            raise WriteRefused(f"write refused: {where}.options is not allowed here")
        for j, o in enumerate(opts):
            o = _form_keys(o, "option", f"{where}.options[{j}]")
            _form_text(o.get("key"), f"{where}.options[{j}].key")
            _form_text(o.get("value"), f"{where}.options[{j}].value")


def _check_form_end_page(page: Any, kind: str, where: str) -> None:
    page = _form_keys(page, kind, where)
    _form_text(page.get("name"), f"{where}.name")
    _form_text(page.get("title"), f"{where}.title")
    for key in ("body", "button_text"):
        if key in page:
            _form_text(page[key], f"{where}.{key}")
    if "button_type" in page and page["button_type"] not in FORM_BUTTON_TYPES:
        raise WriteRefused(f"write refused: {where}.button_type is not allowed")
    if "website_url" in page:
        _form_url(page["website_url"], f"{where}.website_url")


def _check_form_logic(checked: dict, questions: list) -> None:
    """ACL-2178: `conditional_logic` and `end_pages` go together, forward-only, one entry per answer."""
    cl, ep = checked.get("conditional_logic"), checked.get("end_pages")
    if cl is None and ep is None:
        return
    if cl is None or ep is None:
        raise WriteRefused("write refused: conditional_logic and end_pages are sent together")
    if "thank_you_page" in checked:
        raise WriteRefused("write refused: a form with conditions has its lead end page in end_pages only")
    cl = _form_keys(cl, "conditional_logic", "conditional_logic")
    version = cl.get("version")
    if isinstance(version, bool) or version != FORM_LOGIC_VERSION:
        raise WriteRefused("write refused: conditional_logic.version must be 1")
    data = cl.get("logic_data")
    custom = [q for q in questions if q.get("type") == "CUSTOM"]
    if not isinstance(data, dict) or set(data) != {f"customized_{n}" for n in range(len(custom))}:
        raise WriteRefused("write refused: conditional_logic.logic_data needs one entry per custom question")
    used: set[str] = set()
    for n, q in enumerate(custom):
        key = f"customized_{n}"
        dests = data[key]
        want = max(1, len(q.get("options") or []))
        if not (isinstance(dests, list) and len(dests) == want):
            raise WriteRefused(f"write refused: logic_data.{key} needs one destination per answer")
        for d in dests:
            d = _form_keys(d, "destination", f"logic_data.{key}[]")
            kind, dest = d.get("destination_type"), d.get("destination_id")
            if kind not in FORM_DEST_TYPES:
                raise WriteRefused(f"write refused: logic_data.{key} destination_type is not allowed")
            if kind == FORM_DEST_QUESTION:
                m = re.match(FORM_LOGIC_KEY_RE, str(dest))
                if not (isinstance(dest, str) and m and n < int(dest[len("customized_"):]) < len(custom)):
                    raise WriteRefused(f"write refused: logic_data.{key} may only go to a later question")
            elif dest != (FORM_DEST_THANKS_ID if kind == FORM_DEST_THANKS else FORM_DEST_DISQUALIFIED_ID):
                raise WriteRefused(f"write refused: logic_data.{key} destination_id does not match its type")
            used.add(kind)
    ep = _form_keys(ep, "end_pages", "end_pages")
    pages = ep.get("thank_you_pages")
    if not (isinstance(pages, list) and len(pages) == 1):
        raise WriteRefused("write refused: end_pages.thank_you_pages must hold exactly one page")
    _check_form_end_page(pages[0], "thank_you_end_page", "end_pages.thank_you_pages[0]")
    disq = ep.get("disqualified_end_components")
    if FORM_DEST_DISQUALIFIED in used:
        if not (isinstance(disq, list) and len(disq) == 1):
            raise WriteRefused("write refused: a closing answer needs exactly one non-lead end page")
        _check_form_end_page(disq[0], "non_lead_end_page", "end_pages.disqualified_end_components[0]")
    elif disq is not None:
        raise WriteRefused("write refused: a non-lead end page without a closing answer")


# ───────────────────── фон формы: загрузка картинки (ACL-2533) ─────────────────────
#
# НЕ Graph: тот же запрос, что шлёт сам Ads Manager (`/ads/leadgen/upload/photo/`), с вкладки профиля,
# от имени Страницы (`av`) и по сессии пользователя. Отдельная узкая политика: фиксированный адрес,
# хост страницы, `av` = закреплённая Страница, jpeg/png, потолок размера. Зеркало на странице-помощнике -
# `uploadFormPhoto` в token_capture (читает ту же таблицу из `policy_for_form_photo()`).

FORM_PHOTO_HOST = "adsmanager.facebook.com"
FORM_PHOTO_URL = "https://adsmanager.facebook.com/ads/leadgen/upload/photo/"
FORM_PHOTO_MIMES = ("image/jpeg", "image/png")
FORM_PHOTO_MAX_BYTES = 8 * 1024 * 1024
#: Один запрос на одну картинку; идёт в оценку вызовов вместе с чтениями Страницы.
FORM_PHOTO_UPLOAD_CALLS = 1


def policy_for_form_photo(page: str = "") -> dict:
    """Политика загрузки фона формы для помощника страницы (JSON-сериализуемая)."""
    return {"host": FORM_PHOTO_HOST, "url": FORM_PHOTO_URL, "page": str(page or ""),
            "mimes": list(FORM_PHOTO_MIMES), "max_bytes": FORM_PHOTO_MAX_BYTES, "page_re": FORM_PAGE_RE}


def policy_for_form_photo_only(page: str = "") -> dict:
    """Помощник, который умеет ТОЛЬКО эту загрузку: ни рёбер Graph, ни правок объектов."""
    return {"form_photo_only": True, "form_photo": policy_for_form_photo(page)}


def check_form_photo_upload(host: str, av: str, pinned_page: str, mime: str, size: int) -> str:
    """Проверить загрузку фона формы. Возвращает адрес запроса; иначе `WriteRefused`.

    Хост - только `adsmanager.facebook.com`; `av` (Страница-актёр) - числовой id и ровно закреплённая
    Страница сессии; файл - jpeg/png, не пустой и не больше потолка.
    """
    if str(host or "").lower() != FORM_PHOTO_HOST:
        raise WriteRefused(f"write refused: the form background is uploaded only from {FORM_PHOTO_HOST}")
    if not re.match(FORM_PAGE_RE, str(pinned_page or "")):
        raise WriteRefused("write refused: no Page is pinned for this session; the upload is off")
    if not re.match(FORM_PAGE_RE, str(av or "")):
        raise WriteRefused("write refused: the Page of the upload is not set")
    if str(av) != str(pinned_page):
        raise WriteRefused("write refused: the upload Page is not the Page of the plan")
    if mime not in FORM_PHOTO_MIMES:
        raise WriteRefused("write refused: the background image must be a JPEG or PNG")
    if not isinstance(size, int) or isinstance(size, bool) or size < 1:
        raise WriteRefused("write refused: the background image is empty")
    if size > FORM_PHOTO_MAX_BYTES:
        raise WriteRefused(f"write refused: the background image is larger than "
                           f"{FORM_PHOTO_MAX_BYTES // (1024 * 1024)} MB")
    return FORM_PHOTO_URL


def check_form_create(page_id: str, method: str, path: str, params: dict | None,
                      files: dict | None = None, pinned_page: str = "") -> str:
    """Проверить создание формы лидов. Возвращает имя ребра; иначе `WriteRefused`.

    Только `POST /{page_id}/leadgen_forms` ТОЙ Страницы, что в плане; ключи из
    `FORM_KEYS`; условия Lead Ads и любой другой край Страницы - отказ.
    """
    if method != "POST":
        raise WriteRefused(f"write refused: method {method!r} (only POST; never DELETE)")
    if not re.match(FORM_PAGE_RE, str(page_id or "")):
        raise WriteRefused("write refused: the Page of the plan is not set")
    if not re.match(FORM_PAGE_RE, str(pinned_page or "")):
        raise WriteRefused("write refused: no Page is pinned for this session; form writes are off")
    if str(page_id) != str(pinned_page):
        raise WriteRefused("write refused: the Page is not the Page of the plan")
    if path != f"/{page_id}/{FORM_EDGE}":
        raise WriteRefused(f"write refused: path must be /{page_id}/{FORM_EDGE} (no other Page edges)")
    if files:
        raise WriteRefused("write refused: a form is created without files")
    params = dict(params or {})
    _form_forbidden_walk(params, FORM_EDGE)
    extra = sorted(set(params) - FORM_KEYS)
    if extra:
        raise WriteRefused(f"write refused: key {extra[0]!r} is not allowed on {FORM_EDGE}")
    for key in ("name", "questions", "locale"):
        if key not in params:
            raise WriteRefused(f"write refused: {key} is required")
    checked = dict(params)
    for key in FORM_JSON_KEYS & set(params):
        checked[key] = _parsed(params[key], f"{FORM_EDGE}.{key}")
    _form_forbidden_walk(checked, FORM_EDGE)
    name = _form_text(checked["name"], "name")
    if not re.search(FORM_NAME_RE, name) or len(name) > 200:
        raise WriteRefused("write refused: the form name must end with the robot label ' · ACL <hash>'")
    if not re.match(FORM_LOCALE_RE, str(checked["locale"])):
        raise WriteRefused("write refused: locale must look like EN_US")
    qs = checked["questions"]
    if not (isinstance(qs, list) and 1 <= len(qs) <= FORM_MAX_QUESTIONS):
        raise WriteRefused("write refused: questions must be a list of 1-%d" % FORM_MAX_QUESTIONS)
    for i, q in enumerate(qs):
        _check_form_question(q, i)
    if "question_page_custom_headline" in checked:
        _form_text(checked["question_page_custom_headline"], "question_page_custom_headline")
    if "follow_up_action_url" in checked:
        _form_url(checked["follow_up_action_url"], "follow_up_action_url")
        if len(checked["follow_up_action_url"]) > FORM_MAX_TEXT:
            raise WriteRefused("write refused: follow_up_action_url is too long")
    for key in FORM_BOOL_KEYS & set(checked):
        if not isinstance(checked[key], bool):
            raise WriteRefused(f"write refused: {key} must be true or false")
    if "privacy_policy" in checked:
        pp = _form_keys(checked["privacy_policy"], "privacy_policy", "privacy_policy")
        _form_url(pp.get("url"), "privacy_policy.url")
        _form_text(pp.get("link_text"), "privacy_policy.link_text")
    if "thank_you_page" in checked:
        ty = _form_keys(checked["thank_you_page"], "thank_you_page", "thank_you_page")
        _form_text(ty.get("title"), "thank_you_page.title")
        if "body" in ty:
            _form_text(ty["body"], "thank_you_page.body")
        if "button_type" in ty and ty["button_type"] not in FORM_BUTTON_TYPES:
            raise WriteRefused("write refused: thank_you_page.button_type is not allowed")
        if "button_text" in ty:
            _form_text(ty["button_text"], "thank_you_page.button_text")
        if "website_url" in ty:
            _form_url(ty["website_url"], "thank_you_page.website_url")
    if "context_card" in checked:
        cc = _form_keys(checked["context_card"], "context_card", "context_card")
        _form_text(cc.get("title"), "context_card.title")
        if cc.get("style") not in FORM_CARD_STYLES:
            raise WriteRefused("write refused: context_card.style is not allowed")
        content = cc.get("content")
        if not (isinstance(content, list) and content and all(isinstance(x, str) and x.strip() for x in content)):
            raise WriteRefused("write refused: context_card.content must be a list of texts")
        if "cover_photo_id" in cc:
            photo = cc["cover_photo_id"]
            if not (isinstance(photo, str) and re.match(FORM_PHOTO_ID_RE, photo)):
                raise WriteRefused("write refused: context_card.cover_photo_id must be a photo id of digits")
    _check_form_logic(checked, qs)
    if "background_image_option" in checked:
        card = checked.get("context_card")
        if checked["background_image_option"] not in FORM_BACKGROUND_OPTIONS:
            raise WriteRefused("write refused: background_image_option is not allowed")
        if not (isinstance(card, dict) and "cover_photo_id" in card):
            raise WriteRefused("write refused: background_image_option needs context_card.cover_photo_id")
    return FORM_EDGE


# ───────────────────── правка существующего объекта (ACL-1800) ─────────────────────
#
# Отдельный, узкий список — НЕ часть политики создания выше. Человек включает и
# выключает кампании, меняет бюджет и ставку из дешборда; робот сам ничего не
# включает. Разрешено: POST на id УЖЕ существующего объекта (никогда на ребро,
# никогда не создание) ровно с одним из трёх полей. Ничего больше, никогда DELETE.

#: Поля, которые можно менять у существующего объекта.
OBJECT_FIELDS = frozenset({"status", "daily_budget", "bid_amount", "lifetime_budget", "targeting"})
#: ACL-2457 (bulk edit): ключи `targeting`, которые массовая правка вообще меняет. Остальное в
#: `targeting` существующего набора (аудитории, интересы, гео) передаётся как прочитано: POST
#: заменяет объект целиком, и без этого пропали бы чужие настройки.
BULK_TARGETING_KEYS = frozenset({"age_min", "age_max", "genders", "locales", "publisher_platforms",
                                 "facebook_positions", "instagram_positions"})
_BULK_PLATFORMS = frozenset({"facebook", "instagram"})
_BULK_FACEBOOK = frozenset({"feed", "story", "facebook_reels", "instream_video"})
_BULK_INSTAGRAM = frozenset({"stream", "story", "reels"})
TARGETING_UPDATE_MAX_CHARS = 20000
#: Допустимые значения `status` (в отличие от создания, ACTIVE тут можно —
#: но только по команде человека; решение о подтверждении — выше, в `commands`).
OBJECT_STATUSES = frozenset({"ACTIVE", "PAUSED"})
#: Сумма — целое число мелких единиц валюты, не больше 15 знаков.
_AMOUNT_RE = re.compile(r"[1-9][0-9]{0,14}", re.ASCII)
_OBJECT_PATH_RE = re.compile(r"/([1-9][0-9]{4,})\Z", re.ASCII)
_MAX_AMOUNT = 10 ** 15


def policy_for_commands(act: str) -> dict:
    """Политика правок для помощника страницы: без рёбер создания вовсе.

    Помощник с такой политикой отказывает любому пути, кроме `/<id объекта>`;
    а помощник создателя (`policy_for_page`) отказывает пути объекта.
    """
    return {
        "act": act,
        "edges": {},
        "paused_required": [],
        "files": {},
        "forbidden": sorted(FORBIDDEN_ANYWHERE),
        "json_keys": [],
        "opt_out_keys": [],
        "dof_features": [],
        "object_update": {"fields": sorted(OBJECT_FIELDS), "statuses": sorted(OBJECT_STATUSES),
                          "targeting": {"max_chars": TARGETING_UPDATE_MAX_CHARS,
                                        "genders": sorted(GENDER_VALUES),
                                        "platforms": sorted(_BULK_PLATFORMS),
                                        "facebook_positions": sorted(_BULK_FACEBOOK),
                                        "instagram_positions": sorted(_BULK_INSTAGRAM)}},
    }


def _check_update_targeting(value: Any) -> None:
    """`targeting` существующего набора (ACL-2457): прочитанный объект с проверенными ключами правки.

    Ключи, которые меняет массовая правка, проверяются строго (возраст, пол, языки, площадки);
    остальные проходят как есть, но без запрещённых ключей на любой глубине и в разумном размере.
    """
    if isinstance(value, str):
        value = _parsed(value, "targeting")
    if not isinstance(value, dict) or not value:
        raise WriteRefused("write refused: targeting must be a non-empty object")
    if len(json.dumps(value, ensure_ascii=False)) > TARGETING_UPDATE_MAX_CHARS:
        raise WriteRefused("write refused: targeting is too large")
    _forbidden_walk(value, "targeting")
    for key in ("age_min", "age_max"):
        if key in value:
            v = value[key]
            if not (type(v) is int and 13 <= v <= 65):
                raise WriteRefused(f"write refused: targeting.{key} must be a whole number from 13 to 65")
    if "age_min" in value and "age_max" in value and value["age_min"] > value["age_max"]:
        raise WriteRefused("write refused: targeting.age_min is above age_max")
    if "genders" in value:
        g = value["genders"]
        if not (isinstance(g, list) and g and all(type(x) is int and x in GENDER_VALUES for x in g)):
            raise WriteRefused("write refused: targeting.genders may hold only 1 and 2")
    if "locales" in value:
        loc = value["locales"]
        if not (isinstance(loc, list) and loc and len(loc) <= 50
                and all(type(x) is int and x > 0 for x in loc)):
            raise WriteRefused("write refused: targeting.locales must be a list of numeric ids")
    for key, allowed in (("publisher_platforms", _BULK_PLATFORMS), ("facebook_positions", _BULK_FACEBOOK),
                         ("instagram_positions", _BULK_INSTAGRAM)):
        if key in value:
            v = value[key]
            if not (isinstance(v, list) and v and all(isinstance(x, str) and x in allowed for x in v)):
                raise WriteRefused(f"write refused: targeting.{key} holds a value that is not allowed")


def _forbidden_walk(value: Any, where: str) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in FORBIDDEN_ANYWHERE:
                raise WriteRefused(f"write refused: key {key!r} is not allowed ({where})")
            _forbidden_walk(item, where)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _forbidden_walk(item, where)


def amount_ok(value: Any) -> bool:
    """Положительное целое в мелких единицах: int или строка из цифр; не bool, не float."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0 < value < _MAX_AMOUNT
    return isinstance(value, str) and _AMOUNT_RE.fullmatch(value) is not None


def check_object_update(method: str, path: str, params: dict | None,
                        files: dict | None = None) -> str:
    """Проверить правку существующего объекта. Возвращает имя поля; иначе `WriteRefused`."""
    if method != "POST":
        raise WriteRefused(f"write refused: method {method!r} (only POST; never DELETE)")
    if not _OBJECT_PATH_RE.fullmatch(path or ""):
        raise WriteRefused("write refused: path must be the id of an existing object "
                           "(no edges, no creation)")
    if files:
        raise WriteRefused("write refused: no files in an object update")
    params = dict(params or {})
    if len(params) != 1:
        raise WriteRefused("write refused: exactly one field per update")
    (key, value), = params.items()
    if key in FORBIDDEN_ANYWHERE or key not in OBJECT_FIELDS:
        raise WriteRefused(f"write refused: field {key!r} is not allowed in an object update")
    if key == "status":
        if not isinstance(value, str) or value not in OBJECT_STATUSES:
            raise WriteRefused("write refused: status may only be ACTIVE or PAUSED")
    elif key == "targeting":
        _check_update_targeting(value)
    elif not amount_ok(value):
        raise WriteRefused(f"write refused: {key} must be a positive whole number in minor units")
    return key
