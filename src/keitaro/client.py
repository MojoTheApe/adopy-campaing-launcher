"""Keitaro: оффер и кампания (трекинговая ссылка) для лендинга, который вернул Limited_QA.

Всё собирается с нуля из таблицы менеджеров: у каждого свой код `M`, группы офферов/кампаний и сети.
Ключ и адрес лежат в машинном .env (KEITARO_API_URL, KEITARO_API_KEY) и в браузер не попадают.
"""
from __future__ import annotations

import os
import re
import secrets
import string
from typing import Any
from urllib.parse import urlsplit

import requests

URL_ENV = "KEITARO_API_URL"
KEY_ENV = "KEITARO_API_KEY"
TIMEOUT_S = 30


class KeitaroError(RuntimeError):
    pass


class NotConfigured(KeitaroError):
    pass


class ValidationError(ValueError):
    pass


# requester_id (он же параметр M в ссылке оффера) -> группы Keitaro и сети.
# Сети названы в Keitaro неоднородно, поэтому id хранятся явно.
MANAGERS: dict[str, dict[str, Any]] = {
    "1005": {"name": "Dan Dicker", "initials": "DD", "offer_group": 4, "campaign_group": 1, "domain_group": 7,
             "networks": {"LATAM": 8, "GCC": 9}},
    "1106": {"name": "Evgeni Sedin", "initials": "JS", "offer_group": 4, "campaign_group": 1, "domain_group": 7,
             "networks": {"LATAM": 10, "GCC": 11}},
    "1107": {"name": "Yotam Baltereski", "initials": "YB", "offer_group": 4, "campaign_group": 1, "domain_group": 7,
             "networks": {"LATAM": 6, "GCC": 7}},
    "1108": {"name": "Udi Levin", "initials": "UL", "offer_group": 4, "campaign_group": 1, "domain_group": 7,
             "networks": {"LATAM": 52, "GCC": 53}},
    "1109": {"name": "Daniel Tukavkin", "initials": "DT", "offer_group": 4, "campaign_group": 1, "domain_group": 7,
             "networks": {"LATAM": 102, "GCC": 104}},
    "1003": {"name": "Gil Zangi", "initials": "GZ", "offer_group": 6, "campaign_group": 3, "domain_group": 9,
             "networks": {"LATAM": 3, "GCC": 2}},
    "4006": {"name": "Yinon Avraham", "initials": "YA", "offer_group": 6, "campaign_group": 3, "domain_group": 9,
             "networks": {"LATAM": 5, "GCC": 4}},
    "1101": {"name": "Dudi Rali", "initials": "DR", "offer_group": 18, "campaign_group": 16, "domain_group": 19,
             "networks": {"LATAM": 93, "GCC": 93}},  # у Lions одна сеть Facebook_DR_AR
    # Pumas: на Facebook работают только по GCC (Latam у них нативная Taboola — сюда не входит);
    # у кампаний Pumas тип weight, а не position.
    "2101": {"name": "Julia", "initials": "JO", "offer_group": 5, "campaign_group": 2, "domain_group": 8,
             "campaign_type": "weight", "networks": {"GCC": 113}},
    "2102": {"name": "Karin", "initials": "KS", "offer_group": 5, "campaign_group": 2, "domain_group": 8,
             "campaign_type": "weight", "networks": {"GCC": 111}},
    "1104": {"name": "Sara", "initials": "SS", "offer_group": 5, "campaign_group": 2, "domain_group": 8,
             "campaign_type": "weight", "networks": {"GCC": 112}},
}

GCC_COUNTRIES = {"united arab emirates", "uae", "saudi arabia", "ksa", "kuwait", "qatar", "bahrain", "oman"}

# Параметры на конце ссылки оффера: единый шаблон, одинаковый у всех групп.
OFFER_QUERY = ("subc={subid}&adid={sub_id_4}&adset_id={sub_id_3}&campaign_id={sub_id_2}&ad_name={sub_id_7}"
               "&adset_name={sub_id_5}&campaign_name={utm_campaign}&source={utm_source}&placement={sub_id_1}")

# Параметры кампании: одинаковые у 212 из 222 живых кампаний Tigers/Wolves/Lions.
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


def manager(requester_id: Any) -> dict[str, Any]:
    key = str(requester_id if requester_id is not None else "").strip()
    if key not in MANAGERS:
        raise ValidationError("Unknown Campaign Manager.")
    return {"id": key, **MANAGERS[key]}


def region_for(country: Any) -> str:
    return "GCC" if " ".join(str(country or "").lower().split()) in GCC_COUNTRIES else "LATAM"


def alias_for(account: Any) -> str:
    text = "".join(str(account or "").split())
    if text[:8].lower() == "facebook":
        text = text[8:]
    if not re.fullmatch(r"[A-Za-z0-9_]{2,60}", text):
        raise ValidationError("Facebook account is required to build the tracking link.")
    return "Facebook" + text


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


def stream_body(campaign_id: int, offer_id: int) -> dict[str, Any]:
    return {
        "campaign_id": int(campaign_id), "type": "regular", "name": "Flow 1", "schema": "landings",
        "action_type": "http", "weight": 100, "collect_clicks": True, "state": "active",
        "offer_selection": "before_click", "offers": [{"offer_id": int(offer_id), "share": 100, "state": "active"}],
    }


# --------------------------------------------------------------------- HTTP --

def _config() -> tuple[str, str]:
    url = (os.environ.get(URL_ENV) or "").strip().rstrip("/")
    key = (os.environ.get(KEY_ENV) or "").strip()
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
    url, key = _config()
    try:
        resp = requests.request(method, f"{url}{path}", params=params, json=body, headers={"Api-Key": key},
                                timeout=TIMEOUT_S)
    except requests.RequestException as exc:
        raise KeitaroError(f"Keitaro is unreachable ({type(exc).__name__}).") from None  # без url/ключа в тексте
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.status_code >= 400:
        message = data.get("error") or data.get("message") or data.get("errors") if isinstance(data, dict) else data
        if message is None or message == "" or message == []:
            message = (resp.text or "").strip()
        detail = " ".join(str(message).split())[:400] if message else ""
        raise KeitaroError(f"Keitaro refused the request (HTTP {resp.status_code}): {detail or 'no details'}")
    return data


def list_tracking_domains(requester_id: Any) -> list[dict[str, Any]]:
    """Активные трекинговые домены группы кампаний менеджера."""
    group = manager(requester_id)["domain_group"]
    data = _call("GET", "/domains", params={"limit": 500}) or []
    return [{"id": d["id"], "name": d["name"]} for d in data
            if d.get("group_id") == group and d.get("state") == "active" and d.get("network_status") == "active"]


def traffic_source_id(requester_id: Any, region: str) -> int:
    """Источник трафика называется так же, как сеть менеджера, но у него свой id."""
    network_id = manager(requester_id)["networks"][_region(region, requester_id)]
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


def create_tracking_link(requester_id: Any, region: str, name: str, landing_url: Any, account: Any,
                         domain_id: int) -> dict[str, Any]:
    """Оффер -> кампания -> поток. Возвращает ссылку кампании на выбранном трекинговом домене."""
    m = manager(requester_id)
    domains = {d["id"]: d["name"] for d in list_tracking_domains(m["id"])}
    if int(domain_id) not in domains:
        raise ValidationError("Choose a tracking domain from this manager's group.")
    source = traffic_source_id(m["id"], region)
    offer = _call("POST", "/offers", body=offer_body(m["id"], region, name, landing_url, account))
    campaign = None
    alias = new_alias()
    try:
        for attempt in range(3):  # алиас случайный: при совпадении с чужим берём другой
            try:
                campaign = _call("POST", "/campaigns", body=campaign_body(m["id"], name, domain_id, source, alias))
                break
            except KeitaroError as exc:
                if attempt == 2 or "alias" not in str(exc).lower():
                    raise
                alias = new_alias()
        _call("POST", "/streams", body=stream_body(campaign["id"], offer["id"]))
    except Exception:
        # не оставляем в Keitaro сирот: снимаем то, что успели создать, и отдаём исходную ошибку
        for kind, oid in ([("campaigns", campaign["id"])] if campaign else []) + [("offers", offer["id"])]:
            try:
                remove(kind, oid)
            except Exception:  # noqa: BLE001 — откат best effort
                pass
        raise
    final_alias = campaign.get("alias") or alias
    return {"offer_id": offer["id"], "campaign_id": campaign["id"], "alias": final_alias,
            "tracking_url": f"https://{domains[int(domain_id)]}/{final_alias}"}
