"""Keitaro: оффер и кампания (трекинговая ссылка) для лендинга, который вернул Limited_QA.

Всё собирается с нуля из таблицы менеджеров: у каждого свой код `M`, группы офферов/кампаний и сети.
Ключ и адрес лежат в машинном .env (KEITARO_API_URL, KEITARO_API_KEY) и в браузер не попадают.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import string
from typing import Any, Callable
from urllib.parse import urlsplit

import requests

from src.analysis_agent import account_names
from src.analysis_agent.country_names import COUNTRY_CODES
from src.keitaro import fb_query

_log = logging.getLogger(__name__)

URL_ENV = "KEITARO_API_URL"
KEY_ENV = "KEITARO_API_KEY"
TIMEOUT_S = 30


class KeitaroError(RuntimeError):
    pass


class CampaignUnconfirmed(KeitaroError):
    """The campaign POST may have committed before the response was lost."""


class NotConfigured(KeitaroError):
    pass


class ValidationError(ValueError):
    pass


# Код менеджера (параметр M в ссылке оффера) -> группы Keitaro и сети.
# Сети названы в Keitaro неоднородно, поэтому id хранятся явно.
# ACL-3164: имён здесь нет — имя кода читается из карты BI этой машины (``manager_name``).
MANAGERS: dict[str, dict[str, Any]] = {
    "1005": {"initials": "DD", "offer_group": 4, "campaign_group": 1, "team": "Wolves",
             "networks": {"LATAM": 8, "GCC": 9}},
    # ACL-3111: 1106 is not a Wolves buyer (owner, 2026-12-08); add back with the real groups.
    "1107": {"initials": "YB", "offer_group": 4, "campaign_group": 1, "team": "Wolves",
             "networks": {"LATAM": 6, "GCC": 7}},
    "1108": {"initials": "UL", "offer_group": 4, "campaign_group": 1, "team": "Wolves",
             "networks": {"LATAM": 52, "GCC": 53}},
    "1109": {"initials": "DT", "offer_group": 4, "campaign_group": 1, "team": "Wolves",
             "networks": {"LATAM": 102, "GCC": 104}},
    "1003": {"initials": "GZ", "offer_group": 6, "campaign_group": 3, "team": "Tigers",
             "networks": {"LATAM": 3, "GCC": 2}},
    "4006": {"initials": "YA", "offer_group": 6, "campaign_group": 3, "team": "Tigers",
             "networks": {"LATAM": 5, "GCC": 4}},
    "1101": {"initials": "DR", "offer_group": 18, "campaign_group": 16, "team": "Lions",
             "networks": {"LATAM": 93, "GCC": 93},  # у Lions одна сеть Facebook_DR_AR
             # ACL-3073: источник трафика назван иначе, чем сеть (по имени менеджера), поэтому id задан явно.
             "traffic_sources": {"LATAM": 87, "GCC": 87}},
    # Pumas: на Facebook работают только по GCC (Latam у них нативная Taboola — сюда не входит);
    # у кампаний Pumas тип weight, а не position.
    "2101": {"initials": "JO", "offer_group": 5, "campaign_group": 2, "team": "Pumas",
             "campaign_type": "weight", "networks": {"GCC": 113}},
    "2102": {"initials": "KS", "offer_group": 5, "campaign_group": 2, "team": "Pumas",
             "campaign_type": "weight", "networks": {"GCC": 111}},
    "1104": {"initials": "SS", "offer_group": 5, "campaign_group": 2, "team": "Pumas",
             "campaign_type": "weight", "networks": {"GCC": 112}},
}

# Админские домены: менеджерам не показываются, в какой бы группе ни оказались.
ADMIN_DOMAINS = frozenset({"tkr.keventstracker.com", "tkr.ktraqerevents.com", "dashboard.kaccessmain.com"})

# Параметры на конце ссылки оффера: единый шаблон, одинаковый у всех групп.
OFFER_QUERY = ("subc={subid}&adid={sub_id_4}&adset_id={sub_id_3}&campaign_id={sub_id_2}&ad_name={sub_id_7}"
               "&adset_name={sub_id_5}&campaign_name={utm_campaign}&source={utm_source}&placement={sub_id_1}")

# Параметры кампании: одинаковые у 212 из 222 живых кампаний Tigers/Wolves/Lions.
# ACL-3124: их непустые placeholder'ы в этом порядке = fb_query.FB_QUERY (тест держит их равными).
CAMPAIGN_PARAMETERS: dict[str, dict[str, str]] = {
    "source": {"name": "utm_source", "placeholder": "{{site_source_name}}"},
    "external_id": {"name": "fbclid", "placeholder": "{fbclid}"},
    "sub_id_1": {"name": "utm_placement", "placeholder": "{{placement}}"},
    "sub_id_2": {"name": "campaign_id", "placeholder": "{{campaign.id}}"},
    "sub_id_3": {"name": "adset_id", "placeholder": "{{adset.id}}"},
    "sub_id_4": {"name": "ad_id", "placeholder": "{{ad.id}}"},
    "sub_id_5": {"name": "adset_name", "placeholder": "{{adset.name}}"},
    "sub_id_6": {"name": "pixel", "alias": "pixel", "placeholder": ""},
    "sub_id_7": {"name": "ad_name", "placeholder": "{{ad.name}}"},
    "ad_campaign_id": {"name": "utm_campaign", "placeholder": "{{campaign.name}}"},
    "sub_id_8": {"name": "em", "alias": "email", "placeholder": ""},
    "sub_id_9": {"name": "ph", "alias": "phone", "placeholder": ""},
    "sub_id_10": {"name": "fn", "alias": "first_name", "placeholder": ""},
    "sub_id_11": {"name": "ln", "alias": "last_name", "placeholder": ""},
}

_CODE_RE = re.compile(r"^[A-Za-z]{2,3}$")


def _cm_names() -> dict[str, str]:
    """ACL-3164: code -> name from the machine's BI manager map (ACL-3162); {} without a usable map.

    Never raises: a broken map must not break Generate link, the picker or LP duplication."""
    try:
        from src.analysis_agent import cm_map

        codes = cm_map.load_cm_map() or {}
        return {str(code): str(name) for code, name in codes.items()}
    except Exception as exc:  # noqa: BLE001 — file problems are handled (and logged) by load_cm_map
        if type(exc).__name__ not in _CM_MAP_FAILED:  # once per kind of fault, with its frames
            _CM_MAP_FAILED.append(type(exc).__name__)
            _log.warning("ACL-3164: the BI manager map could not be read (%s); manager names and "
                         "name-to-code matching are off", type(exc).__name__, exc_info=True)
        return {}


_CM_MAP_FAILED: list[str] = []
_NO_MAP_NAME = ("Choose the Campaign Manager: names cannot be matched to a Keitaro manager "
                "without the BI manager map on this computer.")


def manager_name(code: Any) -> str:
    """ACL-3164: the name of a Keitaro manager code from the BI map; "" when the map has none."""
    return _cm_names().get(str(code if code is not None else "").strip(), "")


def _code_for_name(name: str) -> str:
    """Имя из статистики (колонка CM) или requester_id backend (`first.last`) -> код M по карте BI
    (локальный файл машины, ACL-3162). ACL-3164: другой таблицы имён нет; без карты — ""."""
    wanted = " ".join(name.replace(".", " ").split()).casefold()
    return next((code for code, known in _cm_names().items() if " ".join(known.split()).casefold() == wanted), "")


def manager(requester_id: Any) -> dict[str, Any]:
    key = str(requester_id if requester_id is not None else "").strip()
    if key and key not in MANAGERS:
        names = _cm_names()
        if not names:  # review F2: "no Keitaro setup" would blame the manager, not the missing map
            _log.warning("ACL-3164: a Keitaro manager was asked by name without a BI manager map")
            raise ValidationError(_NO_MAP_NAME)
        key = _code_for_name(key)
    if key not in MANAGERS:
        raise ValidationError("This Campaign Manager has no Keitaro setup.")
    return {"id": key, **MANAGERS[key], "name": manager_name(key)}


def code_for(requester_id: Any) -> str:
    """ACL-3111: the MANAGERS code for a code, a stats name or a backend id; "" when it has no Keitaro setup."""
    try:
        return manager(requester_id)["id"]
    except ValidationError:
        return ""


def managers() -> list[dict[str, str]]:
    """ACL-3111: the managers with a Keitaro setup, by name. No network; names from the BI map (ACL-3164),
    read once per call. Codes without a name ("" without the map) come last, by code."""
    names = _cm_names()
    rows = [{"id": code, "name": names.get(code, ""), "team": str(m["team"])} for code, m in MANAGERS.items()]
    return sorted(rows, key=lambda m: (m["name"].casefold() or "\uffff", m["id"]))


_ALIAS_RE = re.compile(r"[A-Za-z0-9_]{2,60}")
_CODE_SPLIT_RE = re.compile(r"\s+[-–—]\s+")
_TAIL_RE = re.compile(r"[A-Za-z0-9]+( [A-Za-z0-9]+)*")  # ACL-3101: words after the account code, e.g. "EC", "SV Ait"


def _alias_text(value: str) -> str:
    """The pre-ACL-3083 rule without the check: no spaces, one leading "facebook" removed."""
    text = "".join(value.split())
    return text[8:] if text[:8].lower() == "facebook" else text


def alias_for(account: Any) -> str:
    """Facebook<account>; ACL-3083: "<code> - <name>" gives Facebook<code>, a bad name gets a named error.

    ACL-3101: a name under an account-name rule gets its BI name (KLD_BFM_080 -> FacebookMKTOBFM080), and a
    letters/digits tail after a code with a digit is dropped ("Doc533 EC" -> FacebookDoc533, "Main 1" stays)."""
    label = " ".join(str(account or "").split())
    if not label:
        raise ValidationError("Facebook account is required to build the tracking link.")
    bi = _bi_alias(label)  # ACL-3101: KLD_BFM_080 -> FacebookMKTOBFM080, the name BI uses
    if bi:
        return bi
    alias = _plain_alias(label)
    return _bi_alias(alias) or alias  # "KLD_ BFM_080" glues into a rule name: the same alias on a second call


def _bi_alias(text: str) -> str:
    bi = account_names.bi_name(text)
    return bi if bi and _ALIAS_RE.fullmatch(bi[8:]) else ""


def _plain_alias(label: str) -> str:
    """The alias of a label outside the rules: tail drop (ACL-3101), then the ACL-3083 rule."""
    rest = re.sub(r"^facebook\s+", "", label, flags=re.IGNORECASE)
    if " " in rest:  # ACL-3101: "Doc533 EC" -> FacebookDoc533; "<code> - <name>" and other tails go on below
        head, tail = rest.split(" ", 1)
        code = _alias_text(head)
        # owner (N1): only a code with a digit drops its tail, so "Main 1" and "Main 2" stay two aliases
        if _TAIL_RE.fullmatch(tail) and _ALIAS_RE.fullmatch(code) and re.search(r"[0-9]", code):
            return "Facebook" + code
    text = _alias_text(label)
    if _ALIAS_RE.fullmatch(text):
        return "Facebook" + text  # every alias that worked before ACL-3083, unchanged
    parts = _CODE_SPLIT_RE.split(label, maxsplit=1)
    if len(parts) == 2:
        code = _alias_text(parts[0])
        if _ALIAS_RE.fullmatch(code):
            return "Facebook" + code
        problem = 'the code before " - " must be 2 to 60 letters, digits or _'
    elif re.search(r"[^A-Za-z0-9_]", text):
        problem = 'only letters, digits and _ are allowed (or use "<code> - <name>")'
    else:
        problem = 'it must be 2 to 60 characters without spaces and the "Facebook" prefix'
    shown = label if len(label) <= 100 else label[:100] + "…"
    raise ValidationError(f'Facebook account "{shown}" can\'t be used for the Keitaro alias: {problem}.')


def offer_url(landing_url: Any, account: Any, requester_id: Any) -> str:
    """Лендинг + alias аккаунта + шаблон параметров + M менеджера (прежний query лендинга отбрасывается)."""
    parts = urlsplit(str(landing_url or "").strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValidationError("Landing URL must be an absolute http(s) link.")
    base = f"{parts.scheme}://{parts.netloc}{parts.path}"
    return f"{base}?alias={alias_for(account)}&{OFFER_QUERY}&M={manager(requester_id)['id']}"


def _region(region: Any, requester_id: Any = None) -> str:
    reg = "GCC" if str(region).upper() == "GCC" else "LATAM"
    if requester_id is not None and reg not in manager(requester_id)["networks"]:
        raise ValidationError("This Campaign Manager has no Facebook network for this region.")
    return reg


def offer_name(requester_id: Any, region: str, account: Any, language: Any, brand: Any, geo: Any) -> str:
    """Стандарт Tigers: Facebook_YA_LATAM - Global - FacebookX - All Brands - ES - Ecopetrol - CO - All."""
    m = manager(requester_id)
    lang, code = str(language or "").strip().upper(), str(geo or "").strip().upper()
    brand_text = " ".join(str(brand or "").split())
    if not _CODE_RE.match(lang) or not _CODE_RE.match(code) or not brand_text:
        raise ValidationError("Language, brand and country code are required for the Keitaro name.")
    return (f"Facebook_{m['initials']}_{_region(region, m['id'])} - Global - {alias_for(account)} - All Brands - "
            f"{lang} - {brand_text} - {code} - All")


def offer_body(requester_id: Any, region: str, name: str, landing_url: Any, account: Any) -> dict[str, Any]:
    m = manager(requester_id)
    return {
        "name": name, "group_id": m["offer_group"], "action_payload": offer_url(landing_url, account, m["id"]),
        "affiliate_network_id": m["networks"][_region(region, m["id"])], "offer_type": "external", "action_type": "http",
        "payout_type": "CPA", "payout_value": 0, "payout_currency": "USD", "payout_auto": True,
        "payout_upsell": True, "conversion_timezone": "Asia/Jerusalem", "state": "active",
    }


def new_alias() -> str:
    """Код ссылки кампании: Keitaro требует alias при создании и сам его не выдаёт."""
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))


def campaign_body(requester_id: Any, name: str, domain_id: int, traffic_source_id: int,
                  alias: str | None = None) -> dict[str, Any]:
    m = manager(requester_id)
    return {
        "name": name, "alias": alias or new_alias(), "type": m.get("campaign_type", "position"), "group_id": m["campaign_group"], "domain_id": int(domain_id),
        "traffic_source_id": int(traffic_source_id), "state": "active", "cost_type": "CPC", "cost_value": 0,
        "cost_currency": "USD", "cost_auto": True, "uniqueness_method": "ip_ua", "uniqueness_use_cookies": True,
        "cookies_ttl": 24, "parameters": CAMPAIGN_PARAMETERS,
    }


def equal_shares(count: int) -> list[int]:
    """Доли поровну, в сумме ровно 100 (остаток уходит первым офферам)."""
    base, extra = divmod(100, count)
    return [base + (1 if i < extra else 0) for i in range(count)]


def stream_body(campaign_id: int, offer_ids: Any) -> dict[str, Any]:
    ids = [int(i) for i in (offer_ids if isinstance(offer_ids, (list, tuple)) else [offer_ids])]
    shares = equal_shares(len(ids))
    return {
        "campaign_id": int(campaign_id), "type": "regular", "name": "Flow 1", "schema": "landings",
        "action_type": "http", "weight": 100, "collect_clicks": True, "state": "active",
        "offer_selection": "before_click",
        "offers": [{"offer_id": i, "share": s, "state": "active"} for i, s in zip(ids, shares)],
    }


LANGUAGE_BY_REGION = {"GCC": "AR", "LATAM": "ES"}  # язык по умолчанию в билдере: арабский для GCC, испанский для Latam


GCC_CODES = {"AE", "SA", "KW", "QA", "BH", "OM"}


def geo_for(country: Any) -> tuple[str, str, str]:
    """Страна билдера (название или ISO-2) -> (код гео, регион, язык по умолчанию)."""
    text = " ".join(str(country or "").split())
    code = COUNTRY_CODES.get(text.lower()) or {"uae": "AE", "ksa": "SA"}.get(text.lower())
    if not code and len(text) == 2 and text.upper() in set(COUNTRY_CODES.values()):
        code = text.upper()
    if not code:
        raise ValidationError(f"Unknown country for the Keitaro name: {text or 'empty'}.")
    region = "GCC" if code in GCC_CODES else "LATAM"
    return code, region, LANGUAGE_BY_REGION[region]


# --------------------------------------------------------------------- HTTP --

def _config() -> tuple[str, str]:
    from config.paths import is_web_child

    values = os.environ
    if is_web_child():
        from dotenv import dotenv_values
        from config.token_vault import decode_env_value, VaultError
        try:
            with open(os.environ.get("ACL_SHARED_ENV", ""), encoding="utf-8-sig") as stream:
                values = dotenv_values(stream=stream, interpolate=False)
            key = decode_env_value((values.get(KEY_ENV) or "").strip())
            parsed = urlsplit(values.get(URL_ENV) or "")
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError
        except (OSError, UnicodeError, ValueError, VaultError):
            raise NotConfigured("Keitaro shared server configuration is unavailable.") from None
    else:
        key = (values.get(KEY_ENV) or "").strip()
    url = (values.get(URL_ENV) or "").strip().rstrip("/")
    if not url or not key:
        raise NotConfigured("Keitaro is not configured on this machine.")
    return url, key


def is_configured() -> bool:
    try:
        _config()
    except NotConfigured:
        return False
    return True


def _call(method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> Any:
    from config.paths import is_web_child

    url, key = _config()
    options = {"allow_redirects": False} if is_web_child() else {}
    try:
        resp = requests.request(method, f"{url}{path}", params=params, json=body, headers={"Api-Key": key},
                                timeout=TIMEOUT_S, **options)
    except requests.RequestException as exc:
        if method == "POST" and path == "/campaigns":
            raise CampaignUnconfirmed("Keitaro did not confirm campaign creation.") from None
        raise KeitaroError(f"Keitaro is unreachable ({type(exc).__name__}).") from None  # без url/ключа в тексте
    try:
        data = resp.json()
    except ValueError:
        data = None
    if method == "POST" and path == "/campaigns" and (
        resp.status_code >= 500 or resp.status_code == 408
        or (200 <= resp.status_code < 300 and (not isinstance(data, dict) or not data.get("id")))
    ):
        raise CampaignUnconfirmed("Keitaro did not confirm campaign creation.")
    if is_web_child() and 300 <= resp.status_code < 400:
        raise KeitaroError("Keitaro redirect was refused.")
    if resp.status_code >= 400:
        if is_web_child():
            # Provider error bodies can include arbitrary nested or escaped credential values.
            # The browser receives only the HTTP status; Desktop keeps its legacy diagnostics.
            raise KeitaroError(f"Keitaro refused the request (HTTP {resp.status_code}).")
        message = data.get("error") or data.get("message") or data.get("errors") if isinstance(data, dict) else data
        if message is None or message == "" or message == []:
            message = (resp.text or "").strip()
        detail = " ".join(str(message).replace(key, "<hidden>").split())[:400] if message else ""
        raise KeitaroError(f"Keitaro refused the request (HTTP {resp.status_code}): {detail or 'no details'}")
    return data


def _usable_domain(d: Any) -> bool:
    """Active, network-active, named and not an admin domain."""
    name = str(d.get("name") or "").strip().lower() if isinstance(d, dict) else ""
    return (bool(name) and d.get("id") is not None and d.get("state") == "active"
            and d.get("network_status") == "active" and name not in ADMIN_DOMAINS)


def list_tracking_domains(requester_id: Any, scope: str = "team") -> list[dict[str, Any]]:
    """Активные трекинговые домены команды менеджера (поле `group` в Keitaro), без админских.

    ACL-3111 [Q8-A]: scope="all" gives every usable domain as {id, name, group, own}, the manager's team first."""
    if scope not in ("team", "all"):
        raise ValidationError("Unknown tracking domain scope.")
    team = manager(requester_id)["team"]
    data = _call("GET", "/domains", params={"limit": 500}) or []
    usable = [d for d in data if _usable_domain(d)]
    if scope == "team":
        return [{"id": d["id"], "name": d["name"]} for d in usable if d.get("group") == team]
    rows = [{"id": d["id"], "name": str(d["name"]).strip(), "group": str(d.get("group") or ""),
             "own": d.get("group") == team} for d in usable]
    return sorted(rows, key=lambda d: (not d["own"], d["group"].casefold(), d["name"].casefold()))


def traffic_source_id(requester_id: Any, region: str) -> int:
    """Источник трафика называется так же, как сеть менеджера, но у него свой id.

    Где названия расходятся, id источника задан у менеджера явно (ACL-3073)."""
    m = manager(requester_id)
    reg = _region(region, requester_id)
    if reg in (m.get("traffic_sources") or {}):
        return int(m["traffic_sources"][reg])
    network_id = m["networks"][reg]
    name = next((n["name"] for n in _call("GET", "/affiliate_networks") or [] if n["id"] == network_id), None)
    source = next((s["id"] for s in _call("GET", "/traffic_sources") or [] if s["name"] == name), None)
    if source is None:
        raise KeitaroError("No Keitaro traffic source matches the manager's network.")
    return int(source)


def remove(kind: str, object_id: int) -> None:
    """Убрать оффер/кампанию. DELETE у этого Keitaro закрыт (HTML 404), поэтому: переименовать и state=deleted —
    так имя освобождается для повторного создания."""
    if kind not in ("offers", "campaigns"):
        raise ValidationError("Only offers and campaigns can be removed.")
    _call("PUT", f"/{kind}/{int(object_id)}", body={"name": f"zz-removed-{int(object_id)}", "state": "deleted"})


def create_tracking_link(requester_id: Any, region: str, name: str, landing_urls: Any, account: Any,
                         domain_id: int, *, verify_current: Callable[[], None] | None = None) -> dict[str, Any]:
    """Офферы (по одному на лендинг) -> кампания -> один поток с равными долями.
    Возвращает ссылку кампании на выбранном трекинговом домене."""
    m = manager(requester_id)
    urls = [landing_urls] if isinstance(landing_urls, str) else list(landing_urls or [])
    if not urls or len(urls) > 10:
        raise ValidationError("Send between 1 and 10 landing links.")
    bodies = [offer_body(m["id"], region, name if i == 0 else f"{name} v{i + 1}", u, account)
              for i, u in enumerate(urls)]  # у офферов имена уникальны, у кампании — имя первого
    # ACL-3111 [Q8-A]: any active non-admin domain; the browser only proposes, this check decides (R9)
    domain_scope = "team" if verify_current is not None else "all"
    if verify_current is not None:
        verify_current()
    domains = {d["id"]: d["name"] for d in list_tracking_domains(m["id"], scope=domain_scope)}
    if int(domain_id) not in domains:
        raise ValidationError("This tracking domain is not an active Keitaro domain.")
    if verify_current is not None:
        verify_current()
    source = traffic_source_id(m["id"], region)
    offers: list[dict[str, Any]] = []
    campaign = None
    alias = new_alias()
    try:
        for body in bodies:
            if verify_current is not None:
                verify_current()
            offers.append(_call("POST", "/offers", body=body))
        for attempt in range(3):  # алиас случайный: при совпадении с чужим берём другой
            try:
                if verify_current is not None:
                    verify_current()
                campaign = _call("POST", "/campaigns", body=campaign_body(m["id"], name, domain_id, source, alias))
                break
            except KeitaroError as exc:
                if attempt == 2 or "alias" not in str(exc).lower():
                    raise
                alias = new_alias()
        if verify_current is not None:
            verify_current()
        _call("POST", "/streams", body=stream_body(campaign["id"], [o["id"] for o in offers]))
    except Exception as exc:
        # не оставляем в Keitaro сирот: снимаем то, что успели создать, и отдаём исходную ошибку
        left = []
        for kind, oid in ([("campaigns", campaign["id"])] if campaign else []) + [("offers", o["id"]) for o in offers]:
            try:
                remove(kind, oid)
            except Exception as failed:  # noqa: BLE001 — откат best effort, но не молчаливый
                _log.warning("Keitaro rollback failed for %s %s (%s)", kind, oid, type(failed).__name__)
                left.append(f"{kind[:-1]} {oid}")
        if isinstance(exc, CampaignUnconfirmed):
            raise
        if left:
            reason = str(exc) if isinstance(exc, KeitaroError) else f"Keitaro setup failed ({type(exc).__name__})."
            raise KeitaroError(f"{reason} Could not remove: {', '.join(left)}. Remove them in Keitaro.") from exc
        raise
    final_alias = campaign.get("alias") or alias
    return {"offer_id": offers[0]["id"], "offer_ids": [o["id"] for o in offers], "campaign_id": campaign["id"],
            "alias": final_alias, "tracking_url": fb_query.tracking_url(domains[int(domain_id)], final_alias)}  # ACL-3124
