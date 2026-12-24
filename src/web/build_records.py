"""ACL-3532: полный состав каждой опубликованной кампании - одной записью на хаб («Best builds», часть 1).

Публикация вызывает `save_published` после работы создателя: запись собирается, чистится и ложится файлом в папку
настроек человека (`build_records/`), дальше её отправляет фоновый поток. Ничто здесь не меняет итог публикации и
не ждёт сети: ошибка уходит в лог. Файл удаляется, только когда хаб ответил 200; старый хаб (404), сеть, 5xx и
отказ ключа - повтор позже, в том числе после перезапуска. Повтор безопасен: `build_id` зависит от созданных
объектов, а хаб второй раз ту же запись не пишет.

Человека в записи нет: хаб берёт его из ключа. В имени файла очереди - ничего личного; владелец лежит в конверте
рядом с записью, чтобы чужой ключ (другой вход на этой машине) её не отправил.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from src.web import user_accounts as ua

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
MAX_BYTES = 1_000_000            # UTF-8; тот же предел у хаба (deploy/acl-hub/src/builds.js)
MAX_LANDINGS = 3
RETRY_FIRST_S = 120.0
RETRY_MAX_S = 3600.0
_FOLDER = "build_records"
_REFUSED = "refused"
#: Хаб прочёл запись и не принял её: повтор дал бы тот же ответ.
_FINAL_STATUSES = (400, 409, 413, 422)
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "acl-build-records")

_lock = threading.Lock()
_start_lock = threading.Lock()
_wake = threading.Event()
_thread: threading.Thread | None = None
_test_folder: Path | None = None


# -- чистка -------------------------------------------------------------------

# Длина кусков ограничена: чистка идёт в потоке публикации и должна быть линейной на любом тексте.
_HIDDEN = "<hidden>"
_SECRET_KEY_RE = re.compile(
    r"(?:^|_)(?:access_?token|token|cookies?|password|passwd|proxy|secret|authorization|api_?key|user_?key|"
    r"tracking_?link)(?:_|$)", re.I)
_TOKEN_RE = re.compile(r"EAA[A-Za-z0-9]{20,}")
_TOKEN_PARAM_RE = re.compile(r"access_token(?:=|%3D)[^&\"'\s<]*", re.I)
_BEARER_RE = re.compile(r"\bBearer\s+\S+", re.I)
_USER_KEY_RE = re.compile(r"[^\s@]{1,64}@[^\s@]{1,120}?\.\d{9,12}\.[0-9a-f]{64}\b", re.I)
_URL_RE = re.compile(r"\bhttps?:/+[^\s\"'<>]*", re.I)
_BARE_LINK_RE = re.compile(r"(?<![\w@/])((?:[a-z0-9-]{1,63}\.){1,6}[a-z]{2,24})(?::\d+)?(?:/[^\s?\"'<>]*)?\?[^\s\"'<>]+", re.I)
_QUERY_RE = re.compile(r"[?&](?:sub[\w-]*|utm_\w+|\w*clid|click_?id|key|sig\w*|cid)=[^\s&\"'<>]*", re.I)
_PROXY_RE = re.compile(r"[^\s:@/\"'<>]{1,64}:[^\s@/\"'<>]{1,64}@[\w.-]+(?::\d+)?")
_IP_PROXY_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}:\d{2,5}(?::[^\s\"'<>]+)*")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_PATH = r"(?:file:/+|(?<![A-Za-z0-9])[A-Za-z]:[\\/](?=\S)|\\\\(?=[^\s\\]+\\)|(?<![\w.])/(?=(?:Users|home|root|var|tmp|srv|opt|mnt)/\S))"
_WHOLE_PATH_RE = re.compile(r"\s*" + _PATH, re.I)
_PATH_RE = re.compile(_PATH + r"[^\r\n\"'<>|]*", re.I)
#: Последняя проверка: те же признаки, по которым запись отверг бы хаб (`PRIVATE_RES`).
_PRIVATE_RES = tuple(re.compile(p, f) for p, f in (
    (r"EAA[A-Za-z0-9]{20,}", 0),
    (r"access_token(?:=|%3D)[^&\"'\s<]{8,}", re.I),
    (r"\bhttps?://[^\s/?#\"'<>]+(?:/[^\s\"'<>]|[?#])", re.I),
    (r"(?:^|[\s\"'(=])[A-Za-z]:[\\/][^\s]", 0),
    (r"(?:^|[\s\"'(=])\\\\[^\s\\]+\\", 0),
    (r"(?:^|[\s\"'(=])/(?:Users|home|root|var|tmp|srv|opt|mnt)/[^\s]", 0),
    (r"\bfile://", re.I),
))


def _base_name(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("\\/ "))[-1].strip()


def _host(url: str) -> str:
    try:
        return (urlsplit(str(url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def _site(match: "re.Match[str]") -> str:
    host = _host(match.group(0))
    return f"{match.group(0).split(':', 1)[0].lower()}://{host}" if host else ""


def _clean_text(text: str, link_parts: tuple[str, ...]) -> str:
    if text[:1] in "[{":                       # поле формы с JSON внутри (placements, schedule)
        try:
            value = json.loads(text)
        except ValueError:
            pass
        else:
            clean = _clean(value, link_parts)
            return text if clean == value else json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    if _WHOLE_PATH_RE.match(text) and "\n" not in text:
        text = _base_name(text)
    for part in link_parts:
        text = text.replace(part, "")
    text = _USER_KEY_RE.sub(_HIDDEN, text)
    text = _TOKEN_RE.sub(_HIDDEN, _TOKEN_PARAM_RE.sub(_HIDDEN, _BEARER_RE.sub(_HIDDEN, text)))
    text = _URL_RE.sub(_site, text)
    text = _BARE_LINK_RE.sub(r"\1", text)
    text = _QUERY_RE.sub("", text)
    text = _PATH_RE.sub(lambda m: _base_name(m.group(0)), text)
    text = _IP_PROXY_RE.sub(_HIDDEN, _PROXY_RE.sub(_HIDDEN, text))
    text = _EMAIL_RE.sub("<email>", text)
    return _HIDDEN if any(r.search(text) for r in _PRIVATE_RES) else text


def _clean(value: Any, link_parts: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        return {_clean_text(str(k), link_parts): _clean(v, link_parts) for k, v in value.items()
                if not _SECRET_KEY_RE.search(str(k))}
    if isinstance(value, (list, tuple)):
        return [_clean(v, link_parts) for v in value]
    if isinstance(value, str):
        return _clean_text(value, link_parts)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _clean_text(str(value), link_parts)


def clean(value: Any, link: str = "") -> Any:
    """Копия без ссылок (остаётся сайт), токенов, прокси, почт и путей этого компьютера; id Meta не меняются.

    `link` - ссылка кампании: её путь и параметры вырезаются отовсюду, даже отдельно от адреса.
    """
    parts: tuple[str, ...] = ()
    try:
        split = urlsplit(str(link or "").strip())
        parts = tuple(p for p in (split.query, split.path) if len(p) > 4)
    except ValueError:
        pass
    return _clean(value, parts)


# -- запись -------------------------------------------------------------------

_COPY_RE = re.compile(r"\s+copy \d+$", re.I)
_DATE_RE = re.compile(r"(?:^|(?<=[\s_|\-]))(?:0[1-9]|[12]\d|3[01])\.(?:0[1-9]|1[0-2])(?:\.(?:\d{4}|\d{2}))?(?=$|[\s_|\-])")


def base_name(name: str) -> str:
    """Имя без «copy N» и даты: по нему видно, что это один и тот же билд."""
    out = _DATE_RE.sub("", _COPY_RE.sub("", str(name or "").strip()))
    out = re.sub(r"([\s_|\-])[\s_|\-]*(?=[\s_|\-])", "", out)      # разделители вокруг снятой даты
    return out.strip(" _-|") or str(name or "").strip()


def _acm_version() -> str:
    try:
        from src.fb_ads_rpa.telemetry_sync import flow_version

        return str(flow_version() or "")
    except Exception:  # noqa: BLE001 - версия не повод терять запись
        return ""


def _landing(account_label: str, link: str) -> dict:
    out: dict[str, Any] = {"domain": _host(link), "variants": []}
    try:
        from src.web.account_landings import get_landings

        for row in get_landings(account_label)[:MAX_LANDINGS]:
            out["variants"].append({"variant": str(row.get("title") or ""),
                                    "domain": str(row.get("domain") or "") or _host(str(row.get("url") or "")),
                                    "percent": row.get("percent")})
    except Exception:  # noqa: BLE001
        log.debug("landings of a build record were not read", exc_info=True)
    return out


def _md5_of(data: Any, *, cheap: bool = False) -> str:
    """md5 файла; у большого видео - только если он уже посчитан (`cheap`), диск ради записи не читается."""
    from src.fb_api import creator as cr

    if data is None:
        return ""
    if cheap and isinstance(data, cr.LargeFile) and data._md5 is None:
        return ""
    return cr._md5(data)


def _sent(params: dict, *skip: str) -> dict:
    return {k: v for k, v in params.items() if k not in ("adlabels", "name", "campaign_id", *skip)}


def _draft_ads(draft: Any) -> list[Any]:
    return [ad for s in (getattr(draft, "ad_sets", None) or []) for ad in (getattr(s, "ads", None) or [])]


def build(creator: Any, draft: Any, *, account_label: str, asset: str = "", form: dict | None = None) -> dict | None:
    """Запись из того, что создатель действительно отправил; None - кампании в Meta нет."""
    out, built = creator.outcome, creator.built
    if out is None or built is None or not out.campaign_id:
        return None
    plan, targetings, files = built
    facts = creator.facts
    source = _draft_ads(draft)
    sent_campaign = creator.campaign_params(plan)
    ad_sets: list[dict] = []
    planned_ads = 0
    for i, (s, targeting) in enumerate(zip(plan.ad_sets, targetings)):
        planned_ads += len(s.ads)
        if i >= len(out.adset_ids):
            continue
        try:
            sent = creator.adset_params(plan, s, out.campaign_id, targeting)
        except Exception:  # noqa: BLE001 - старт набора уже прошёл: остальное записи не теряем
            sent = {}
        ads = []
        for ad in s.ads:
            media = out.ad_media.get(ad.index) or {}
            if not media.get("ad_id"):
                continue
            src = source[ad.index - 1] if 0 < ad.index <= len(source) else None
            template = ad.form_template or {}
            ads.append({
                "id": str(media["ad_id"]),
                "creative_id": str(media.get("creative_id") or out.live_creatives.get(ad.index) or ""),
                "index": ad.index, "name": ad.name, "kind": ad.kind,
                "file": _base_name(ad.path or ""),
                "file_md5": str(media.get("file_md5") or _md5_of(files.get(ad.path), cheap=True)),
                "file_ref": str(getattr(src, "creative_filename", "") or ""),
                "vertical_file": _base_name(ad.vertical_path or ""),
                "vertical_md5": _md5_of(files.get(ad.vertical_path), cheap=True) if ad.vertical_path else "",
                "vertical_ref": str(getattr(src, "vertical_filename", "") or ""),
                "primary_texts": list(ad.bodies) or [ad.body],
                "headlines": list(ad.titles) or [ad.title],
                "descriptions": list(ad.descriptions) or [ad.description],
                "text_refs": [x for x in [getattr(src, "copy_name", ""), getattr(src, "copy2_name", ""),
                                          *(getattr(src, "more_copy_names", None) or [])] if x],
                "button": ad.cta, "form_id": ad.form_id,
                "form_template": {k: template[k] for k in ("id", "name") if k in template} or None,
                "reused": bool(media.get("reused")),
            })
        ad_sets.append({
            "id": str(out.adset_ids[i]), "index": s.index, "name": s.name, "destination": s.destination,
            "page_id": plan.page_id, "pixel_id": "" if s.instant else (s.pixel_id or plan.pixel_id),
            "age_min": s.age_min, "age_max": s.age_max, "gender": s.gender, "os": s.os, "os_min": s.os_min,
            "device": s.device, "language": s.language or plan.language, "languages": list(s.languages),
            "interest_groups": s.interest_groups, "placements": s.placements,
            "start_time": s.start_time, "end_time": s.end_time, "schedule": s.schedule,
            "time_zone": s.time_zone or getattr(facts, "timezone_name", ""),
            "targeting": targeting, "sent": _sent(sent, "targeting"), "ads": ads,
        })
    made_ads = sum(len(s["ads"]) for s in ad_sets)
    ids = [plan.act, out.campaign_id, *(x for s in ad_sets for x in (s["id"], *(a["id"] for a in s["ads"])))]
    name = out.published_as or plan.name
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    from src.web import web_child

    record = {
        "schema_version": SCHEMA_VERSION,
        "build_id": str(uuid.uuid5(_NAMESPACE, "|".join(map(str, ids)))),
        "published_at": now, "acm_version": _acm_version(),
        "app": "web" if web_child.is_web_child() else "desktop",
        "account_name": account_label, "ad_account_id": plan.act,
        "country": plan.country, "asset": asset,
        "partial": len(ad_sets) < len(plan.ad_sets) or made_ads < planned_ads,
        "campaign": {
            "id": str(out.campaign_id), "name": name, "base_name": base_name(name), "builder_name": out.campaign_name,
            "objective": sent_campaign.get("objective"),
            "special_ad_categories": sent_campaign.get("special_ad_categories"),
            "budget": {"level": "campaign", "type": plan.budget_type, "amount": plan.budget_amount,
                       "currency": getattr(facts, "currency", "")},
            "bid_strategy": sent_campaign.get("bid_strategy"),
            "target_cpa": sent_campaign.get("bid_amount"),
            "sent": _sent(sent_campaign),
        },
        "landing": _landing(account_label, plan.link),
        "planned": {"ad_sets": len(plan.ad_sets), "ads": planned_ads},
        "ad_sets": ad_sets,
        "form": form or None,
    }
    return clean(record, plan.link)


def _bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")


# -- форма карточки -----------------------------------------------------------

_CARD_FIELD = "builder_card"


def forms_from_post(posted: Any, cards: dict[str, int]) -> dict[str, dict]:
    """{имя кампании: карточка билдера}: тот же вид, что у черновика страницы (`cbKeep.writeSlot`), без её id."""
    out: dict[str, dict] = {}
    for name, idx in cards.items():
        prefix = f"camp_{idx}_"
        fields = {k[len(prefix):]: posted.get(k) for k in posted.keys() if k.startswith(prefix)}
        fields = {k: v for k, v in fields.items() if isinstance(v, str) and k != "builder_id"}
        extra: Any = {}
        try:
            extra = json.loads(fields.pop(_CARD_FIELD, "") or "{}")
        except ValueError:
            pass
        extra = extra if isinstance(extra, dict) else {}
        shown = extra.get("shown") if isinstance(extra.get("shown"), dict) else {}
        hints = extra.get("hints") if isinstance(extra.get("hints"), list) else []
        if isinstance(extra.get("name_override"), str):
            fields["name_override"] = extra["name_override"]
        if fields.get("budget_type") == "lifetime":
            fields["schedule_on"] = "1" if fields.get("schedule") not in (None, "", "[]") else ""
        try:
            ads = max(1, int(fields.get("ad_count") or 1))
        except ValueError:
            ads = 1
        out[name] = {"fields": fields, "shown": {str(k): str(v) for k, v in shown.items()},
                     "hint": str(hints[0]) if hints else "", "hints": [str(h) for h in hints], "ads": ads}
    return out


# -- очередь ------------------------------------------------------------------

def use_folder_for_tests(folder: Path | None) -> None:
    global _test_folder
    _test_folder = folder


def _enabled() -> bool:
    # Тесты публикации не кладут выдуманные кампании в настоящую очередь этой машины.
    return _test_folder is not None or not os.environ.get("PYTEST_CURRENT_TEST")


def folder() -> Path:
    return _test_folder if _test_folder is not None else ua._local(_FOLDER)


def _owner() -> str:
    """Чья это публикация: вошедший человек, иначе хозяин рабочего места; пусто - ещё никто не входил."""
    from src.web import web_child

    if web_child.is_web_child():
        return web_child.web_user()
    return ua._email_of(ua.load_key()) or ua._workspace_email(ua._read_key_record()).lower()


def _write(path: Path, envelope: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(_bytes(envelope))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def save_published(creator: Any, draft: Any, **about: Any) -> None:
    """Запись в очередь; ошибка здесь не видна публикации."""
    if not _enabled():
        return
    try:
        if len(_bytes(about.get("form"))) > MAX_BYTES:
            about["form"] = None                 # состав важнее формы
        record = build(creator, draft, **about)
        if record is None:
            return
        if len(_bytes(record)) > MAX_BYTES:
            record["form"] = None
        if len(_bytes(record)) > MAX_BYTES:
            log.warning("Build record is over %s bytes and was not saved", MAX_BYTES)
            return
        stamp = re.sub(r"\D", "", record["published_at"])
        _write(folder() / f"{stamp}-{record['build_id']}.json", {"owner": _owner(), "record": record})
        start(new=True)
    except Exception as exc:  # noqa: BLE001 - запись не имеет права уронить публикацию
        log.warning("Build record was not saved (%s)", type(exc).__name__)


def pending() -> list[Path]:
    try:
        return sorted(p for p in folder().glob("*.json") if p.is_file())
    except OSError:
        return []


def _refuse(path: Path, status: int) -> None:
    log.warning("The Hub refused a build record (HTTP %s); it is kept in %s", status, _REFUSED)
    target = path.parent / _REFUSED / path.name
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(path, target)


def send_pending(http: Callable[..., tuple] | None = None) -> bool:
    """Один проход по очереди. True - хаб ответил на всё, что можно отправить сейчас; False - повторить позже."""
    with _lock:
        paths = pending()
        if not paths:
            return True
        key = ua.load_key()
        email = ua._email_of(key)
        if not email or ua._uses_other_desktop_workspace(key):
            return False
        waiting = False
        for path in paths:
            try:
                envelope = json.loads(path.read_text(encoding="utf-8"))
                owner, record = str(envelope["owner"]).lower(), envelope["record"]
            except (OSError, ValueError, KeyError, TypeError):
                _refuse(path, 0)
                continue
            if owner and owner != email:
                waiting = True                    # чужая запись ждёт входа своего человека
                continue
            if not owner:
                _write(path, {"owner": email, "record": record})    # записано до входа: дальше только этот человек
            try:
                status, _headers, body = (http or ua._urllib_http)(
                    "POST", ua.hub_url() + "/v1/builds",
                    {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                     "User-Agent": "acl-dashboard"}, _bytes(record))
            except OSError:
                return False
            newer = isinstance(body, dict) and body.get("error") == "unsupported_schema"
            if status == 200:
                path.unlink(missing_ok=True)
            elif status in _FINAL_STATUSES and not newer:
                _refuse(path, status)
            else:
                return False                      # старый хаб (404), ключ (401), 5xx: тихо и позже
        return not waiting


def _loop() -> None:
    global _thread
    delay = RETRY_FIRST_S
    while True:
        try:
            done = send_pending()
        except Exception:  # noqa: BLE001 - поток живёт дальше
            log.debug("build records were not sent", exc_info=True)
            done = False
        if done and not pending():
            with _start_lock:
                if not _wake.is_set():
                    _thread = None
                    return
        if _wake.wait(delay):
            _wake.clear()
            delay = RETRY_FIRST_S
        else:
            delay = min(delay * 2, RETRY_MAX_S)


def start(new: bool = False) -> None:
    """Поднять отправку, если есть что отправлять; `new` - появилась запись, ждать паузу не нужно."""
    global _thread
    try:
        if os.environ.get("PYTEST_CURRENT_TEST") or not pending():
            return
        with _start_lock:
            if _thread is not None and _thread.is_alive():
                if new:
                    _wake.set()
                return
            _wake.clear()
            _thread = threading.Thread(target=_loop, name="acl-build-records", daemon=True)
            _thread.start()
    except Exception:  # noqa: BLE001
        log.debug("build records sender did not start", exc_info=True)
