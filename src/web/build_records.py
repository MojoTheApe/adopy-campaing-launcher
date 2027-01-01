"""ACL-3532: полный состав каждой опубликованной кампании - одной записью на хаб («Best builds», часть 1).

Публикация вызывает `save_published` после работы создателя: запись собирается по списку полей
(`build_fields.conform`) и ложится файлом в папку
настроек человека (`build_records/`), дальше её отправляет фоновый поток. Ничто здесь не меняет итог публикации и
не ждёт сети: ошибка уходит в лог. Файл удаляется, только когда хаб ответил 200; старый хаб (404), сеть, 5xx и
отказ ключа - повтор позже, в том числе после перезапуска. Отвергнутая хабом запись лежит в `refused/` и после
обновления ACM пробуется ещё раз. Повтор безопасен: `build_id` зависит от созданных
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
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from config import signed_in
from src.web import build_fields, user_accounts as ua

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
MAX_BYTES = 1_000_000            # UTF-8; тот же предел у хаба (deploy/acl-hub/src/builds.js)
MAX_LANDINGS = 3
RETRY_FIRST_S = 120.0
RETRY_MAX_S = 3600.0
_FOLDER = "build_records"
_REFUSED = "refused"
#: Хаб прочёл запись и не принял её: повтор дал бы тот же ответ.
_FINAL_STATUSES = (400, 409, 413)
#: Ответ не про эту запись, а про хаб или ключ: остальные получили бы тот же.
_STOP_STATUSES = (401, 404, 405, 429)
#: Подряд отказов, после которых проход кончается: иначе лежащий хаб получал бы всю очередь каждый раз.
_MAX_FAILURES = 5
_KEY_POLL_S = 15.0
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "acl-build-records")

_lock = threading.Lock()
_start_lock = threading.Lock()
_wake = threading.Event()
_thread: threading.Thread | None = None
_test_folder: Path | None = None
#: Сколько раз запись не принята в этом процессе: такие идут в конце и не держат новые.
_tries: dict[str, int] = {}


def _base_name(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("\\/ "))[-1].strip()


def _host(url: str) -> str:
    try:
        return (urlsplit(str(url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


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
                                    "domain": _host(str(row.get("url") or "")) or str(row.get("domain") or ""),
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
            "target_cpa": getattr(plan, "target_cpa", "") or None,
            "sent": _sent(sent_campaign),
        },
        "landing": _landing(account_label, plan.link),
        "planned": {"ad_sets": len(plan.ad_sets), "ads": planned_ads},
        "ad_sets": ad_sets,
        "form": form or None,
    }
    sites = {_host(plan.link), *(v["domain"] for v in record["landing"]["variants"])} - {""}
    return build_fields.conform(record, frozenset(sites))


def _bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8", "replace")


# -- форма карточки -----------------------------------------------------------

_CARD_FIELD = "builder_card"


def forms_from_post(posted: Any, cards: dict[str, int]) -> dict[str, dict]:
    """{имя кампании: карточка билдера}: тот же вид, что у черновика страницы (`cbKeep.writeSlot`), без её id."""
    out: dict[str, dict] = {}
    for name, idx in cards.items():
        prefix = f"camp_{idx}_"
        fields = {k[len(prefix):]: posted.get(k) for k in posted.keys() if k.startswith(prefix)}
        fields = {k: v for k, v in fields.items() if isinstance(v, str) and k != "builder_id"}
        if fields.get("bid_strategy") == "LOWEST_COST_WITHOUT_CAP":     # ACL-3316: как черновик cbKeep
            fields.pop("bid_strategy")
            fields.pop("target_cpa", None)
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


def _owner() -> dict:
    """Чья это публикация. Пустой `owner` - ещё не известно; `grant` - вход Google, чей ключ хаб пока не выдал."""
    from src.web import web_child

    if web_child.is_web_child():
        return {"owner": web_child.web_user()}
    if email := signed_in.current():              # ACL-3603: the person the job was started by
        return {"owner": email}
    record = ua._read_key_record()
    email, grant = ua._email_of(ua.load_key()), ua._google_binding()
    if not email and grant and grant != record.get("google_binding"):
        return {"owner": "", "grant": grant}         # вошёл уже другой человек: прежнему запись не отдаём
    return {"owner": email or ua._email_of(str(record.get("key") or ""))}


def _may_send(envelope: dict, key: str, email: str) -> bool:
    owner = str(envelope["owner"]).lower()
    if owner:
        return owner == email
    if envelope.get("grant"):
        return envelope["grant"] == ua._read_key_record().get("google_binding")
    return not signed_in.tag()                   # nobody was signed in: it goes with the list it was made from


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
        name = "".join(c for c in record["published_at"] if c.isdigit()) + f"-{record['build_id']}.json"
        envelope = {**_owner(), "record": record}
        if len(_bytes(record)) > MAX_BYTES:
            _set_aside(folder() / name, envelope, 413)
            return
        _write(folder() / name, envelope)
        start(new=True)
    except Exception as exc:  # noqa: BLE001 - запись не имеет права уронить публикацию
        log.warning("Build record was not saved (%s)", type(exc).__name__)


def save_collected(record: dict) -> bool:
    """ACL-3559: a composition read from Meta goes to the same queue; False - it was not kept."""
    if not _enabled() or len(_bytes(record)) > MAX_BYTES:
        return False
    campaign = f"-meta-{record['ad_account_id']}-{record['campaign']['id']}-"
    for old in folder().glob(f"*{campaign}*.json"):        # an older read of this campaign that still waits
        old.unlink(missing_ok=True)
    stamp = "".join(c for c in record["read_at"] if c.isdigit())
    _write(folder() / f"{stamp}{campaign}{record['build_id']}.json", {**_owner(), "record": record})
    start(new=True)
    return True


def _files(where: Path) -> list[Path]:
    try:
        return sorted(p for p in where.glob("*.json") if p.is_file())
    except OSError:
        return []


def pending() -> list[Path]:
    return _files(folder())


def _read(path: Path) -> dict | None:
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        return envelope if isinstance(envelope["record"], dict) and isinstance(envelope["owner"], str) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _set_aside(path: Path, envelope: dict, status: int, answer: Any = None) -> None:
    """В `refused/`, целиком и с версией ACM: следующая версия попробует ещё раз (`requeue_refused`)."""
    why = answer if isinstance(answer, dict) else {}
    log.warning("The Hub did not take a build record (HTTP %s, %s, field %s); it is kept in %s", status,
                str(why.get("error") or "")[:60], str(why.get("field") or "")[:120], _REFUSED)
    _write(path.parent / _REFUSED / path.name, {**envelope, "refused": {"status": status, "version": _acm_version()}})
    path.unlink(missing_ok=True)


def requeue_refused() -> None:
    """Отвергнутые прежней версией ACM - снова в очередь, по нынешним правилам; каждая версия пробует один раз."""
    version = _acm_version()
    for path in _files(folder() / _REFUSED):
        envelope = _read(path)
        if envelope is None or (envelope.get("refused") or {}).get("version") == version:
            continue
        envelope.pop("refused", None)
        record = build_fields.conform(envelope["record"])
        if len(_bytes(record)) > MAX_BYTES:
            continue
        _write(folder() / path.name, {**envelope, "record": record})
        path.unlink(missing_ok=True)


def send_pending(http: Callable[..., tuple] | None = None) -> bool:
    """Один проход по очереди. True - ждать больше нечего; False - повторить позже."""
    with _lock:
        paths = pending()
        if not paths:
            return True
        key = ua.load_key()
        email = ua._email_of(key)
        if not email:
            return False
        done, failures = True, 0
        # Publish records go first: a Hub that cannot take collected ones yet must not hold them back.
        for path in sorted(paths, key=lambda p: ("-meta-" in p.name, _tries.get(p.name, 0))):
            envelope = _read(path)
            if envelope is None:
                log.warning("A build record file is damaged; it is kept in %s", _REFUSED)
                (path.parent / _REFUSED).mkdir(exist_ok=True)
                os.replace(path, path.parent / _REFUSED / path.name)
                continue
            if not _may_send(envelope, key, email):
                done = False                      # чужая запись ждёт входа своего человека
                continue
            if envelope["owner"] != email:
                envelope = {"owner": email, "record": envelope["record"]}
                _write(path, envelope)            # записано до входа: дальше только этот человек
            try:
                status, _headers, answer = (http or ua._urllib_http)(
                    "POST", ua.hub_url() + "/v1/builds",
                    {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                     "User-Agent": "acl-dashboard"}, _bytes(envelope["record"]))
            except OSError:
                return False
            if status == 200:
                path.unlink(missing_ok=True)
                _tries.pop(path.name, None)
                failures = 0
            elif status in _FINAL_STATUSES:
                _set_aside(path, envelope, status, answer)
            elif status == 422 and "-meta-" in path.name:
                return False                      # an older Hub does not know these fields yet: all of them wait
            elif status in _STOP_STATUSES:
                return False                      # старый хаб (404) или ключ (401): тихо и позже
            else:                                 # 5xx, 403, хаб старше записи (422): эта подождёт, остальные идут
                done = False
                _tries[path.name] = _tries.get(path.name, 0) + 1
                failures += 1
                if failures >= _MAX_FAILURES:
                    break
        return done


def _key_stamp() -> int:
    try:
        return ua._local(ua._KEY_FILE).stat().st_mtime_ns
    except OSError:
        return 0


def _wait(delay: float) -> bool:
    """Пауза до повтора; True - ждать незачем: новая запись или новый ключ (человек вошёл)."""
    stamp, until = _key_stamp(), time.monotonic() + delay
    while (left := until - time.monotonic()) > 0:
        if _wake.wait(min(left, _KEY_POLL_S)):
            _wake.clear()
            return True
        if _key_stamp() != stamp:
            return True
    return False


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
        if _wait(delay):
            delay = RETRY_FIRST_S
        else:
            delay = min(delay * 2, RETRY_MAX_S)


def start(new: bool = False) -> None:
    """Поднять отправку, если есть что отправлять; `new` - появилась запись, ждать паузу не нужно."""
    global _thread
    try:
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        if not new:
            requeue_refused()
        if not pending():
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
