"""Campaign tree for RPA publish: Campaign → Ad Set(s) → Ad(s)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from src.creative_variant import file_variant as _file_variant
from src.fb_ads_rpa import failure_policy as _failure_policy

# Dimensions, not creative numbers: "1080x1080", "1080x1920", and the same
# with a Cyrillic "х" — which really occurs in the folder
# ("text5_img2_1080х1920.png"), so both letters have to be stripped.
_DIMENSIONS_RE = re.compile(r"\d{3,4}\s*[xх×]\s*\d{3,4}", re.I)
# Creative numbers observed across the real folder (4717 files) are always
# four digits: CAC-1253, cac-2285, 1_eslat_2243, 2175_ADN3, "1328 - 26s".
# The boundaries keep it from matching inside longer runs like
# "516594629_1264482105091024".
_CREATIVE_NUM_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)")


def _creative_number(filename: str) -> str:
    """Pull the creative number out of a file name ("…_2243_square.mp4" ->
    "2243"). Returns "" when the name carries no number to speak of — a
    plain "coffee.mp4" or a pure-dimensions "1080x1080-17.png"."""
    stem = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    m = _CREATIVE_NUM_RE.search(_DIMENSIONS_RE.sub(" ", stem))
    return m.group(1) if m else ""


#: ACL-2538: longest file-name stem used as the creative half of an ad name.
_FILE_STEM_MAX = 40


def _file_stem_label(filename: str) -> str:
    """The file's own name without folders and extension, for ads whose file
    carries no creative number ("coffee beans.mp4" -> "coffee beans").

    A " - " inside the stem is flattened to a space: the stats side splits
    "<creative> - <text>" on that dash, so a dash in the stem would move part
    of the file name into the text half."""
    stem = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    # Cut first, neutralise after: a cut must not leave a readable 3-digit
    # run behind (a stem ending in "12345" cut to 40 chars would otherwise
    # keep "123" and the stats splitter would read it as a creative number).
    stem = stem[:_FILE_STEM_MAX]
    # The stats splitter reads any 3-4 digit run as a creative number, so a
    # stem like "IMG_123" or "1080x1080-17" must not carry one: dimension
    # pairs are dropped, other 3-4 digit runs get a space after the first
    # digit ("IMG_123" -> "IMG_1 23"). Numbered files never come here.
    stem = _DIMENSIONS_RE.sub(" ", stem)
    stem = re.sub(r"(?<!\d)(\d)(\d{2,3})(?!\d)", r"\1 \2", stem)
    stem = re.sub(r"\s*[-–—]\s*", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" _")
    return stem[:_FILE_STEM_MAX].strip(" _")


#: ACL-3080: длина автоматического Text name (первые слова Primary text 1).
TYPED_NAME_MAX = 30


def typed_text_name(name: str, bodies: list[str], headlines: list[str]) -> str:
    """ACL-3080: текстовая половина имени объявления режима Type.

    Заданное имя - как есть (без пробелов по краям). Иначе первые слова первого непустого
    основного текста, а без текстов - первого заголовка: пробелы схлопнуты, не длиннее
    TYPED_NAME_MAX по границе слова, а без границы - ровно TYPED_NAME_MAX знаков.
    Двойник на странице - `cbPreflight.typedName` (тот же результат, тест паритета).
    """
    own = str(name or "").strip()
    if own:
        return own
    source = ""
    for text in list(bodies or []) + list(headlines or []):
        source = " ".join(str(text or "").split())
        if source:
            break
    if len(source) <= TYPED_NAME_MAX:
        return source
    cut = source[:TYPED_NAME_MAX + 1].rfind(" ")
    return source[:cut] if cut > 0 else source[:TYPED_NAME_MAX]


@dataclass
class AdDraft:
    creative_type: str = "Image"
    creative_id: str = ""
    creative_filename: str = ""
    creative_path: str | None = None
    copy_name: str = ""
    ad_title: str = ""
    ad_body: str = ""
    ad_link_description: str = ""
    # ACL-1344: необязательный второй вариант основного текста — запись
    # библиотеки текстов (как `copy_name`), из неё берётся только body.
    copy2_name: str = ""
    ad_body2: str = ""
    # ACL-1775: id существующей формы Страницы (только Instant Form, только API-бэкенд).
    lead_form_id: str = ""
    # ACL-1767: тип кнопки (call_to_action.type); пусто = LEARN_MORE как всегда (только API-бэкенд).
    cta: str = ""
    # ACL-1774 (только API-бэкенд): тексты 3-5 — названия записей библиотеки (как `copy2_name`)
    # и разобранные записи для слотов 2-5: [{"name", "body", "headline", "description"}].
    more_copy_names: list[str] = field(default_factory=list)
    text_variants: list[dict[str, str]] = field(default_factory=list)
    # ACL-1774: необязательный вертикальный (9:16) файл Stories/Reels рядом с основным.
    vertical_filename: str = ""
    vertical_path: str | None = None
    # ACL-1776: id шаблона формы из библиотеки (форму создаёт робот; только API-бэкенд).
    lead_form_template: str = ""
    # ACL-3080: режим Type - тексты набраны в карточке, библиотека не читается:
    # {"name", "bodies", "headlines", "descriptions"}; None - объявление из библиотеки (как всегда).
    typed_texts: dict[str, Any] | None = None
    # ACL-3080 (ACL-2406): заголовки и описания, которые объявление 2+ наследует от Ad 1 набора.
    # None - не наследует (Ad 1 или черновик до share_first_headline); [] - у Ad 1 их нет.
    set_titles: list[str] | None = None
    set_descriptions: list[str] | None = None

    def ad_name(self) -> str:
        """Name for the ad in Ads Manager: "<creative> [<variant>] - <text>".

        The stats sheet stores both halves in one Ad Title cell in exactly
        this shape ("2046 1 - Text6"), and the dashboard splits it back
        apart (`split_ad_title`). Publishing only the text half — which is
        what happened until 2026-08-05, ads landed named just "Text4" —
        meant the creative could never be attributed in the reports.

        The creative half is `creative_id` when the builder supplied one,
        otherwise the file's own name without its extension.
        """
        creative = (self.creative_id or "").strip()
        if not creative and self.creative_filename:
            creative = _creative_number(self.creative_filename)
            if not creative:
                # ACL-2538: no number in the file name -> the file's own name,
                # so different files give different ads different names.
                creative = _file_stem_label(self.creative_filename)
        # ACL-1593: ведущее число файла — вариант («1_es_2403_post.mp4» →
        # «2403 1»). Только когда номер имени совпадает с креативом объявления:
        # свободный текст в creative_id число из файла не получает.
        if creative and self.creative_filename and creative == _creative_number(self.creative_filename):
            variant = _file_variant(self.creative_filename)
            if variant:
                creative = f"{creative} {variant}"
        if isinstance(self.typed_texts, dict):
            # ACL-3080: имя текста режима Type - Text name или первые слова текста.
            text = typed_text_name(str(self.typed_texts.get("name") or ""),
                                   list(self.typed_texts.get("bodies") or []),
                                   list(self.typed_texts.get("headlines") or []))
        else:
            text = (self.copy_name or "").strip()
        if creative and text:
            return f"{creative} - {text}"
        return text or creative

    def to_preview_dict(self) -> dict[str, Any]:
        out = {
            "creative_type": self.creative_type,
            "creative_id": self.creative_id,
            "creative_file": self.creative_filename or "—",
            "creative_path": self.creative_path or "—",
            "copy_name": self.copy_name or "—",
            "ad_title": self.ad_title or "—",
            "ad_body": (self.ad_body or "")[:80],
        }
        if self.copy2_name:
            # ACL-1344: второй текст — только у объявлений, где он выбран.
            out["copy2_name"] = self.copy2_name
            out["ad_body2"] = (self.ad_body2 or "")[:80]
        if self.lead_form_id:
            out["lead_form_id"] = self.lead_form_id
        if self.cta:
            out["cta"] = self.cta
        if self.more_copy_names:
            out["more_copy_names"] = list(self.more_copy_names)
        if self.vertical_filename:
            out["vertical_file"] = self.vertical_filename
        if self.lead_form_template:
            out["lead_form_template"] = self.lead_form_template
        return out


# ACL-3049: числа наборов в кампании не ограничиваем (потолок 10 из ACL-1768 держался на бюджете вызовов,
# ACL-2687 его снял; лимита Meta, который мы бы упёрлись раньше, не подтверждено).


@dataclass
class AdSetDraft:
    name: str
    targeting_label: str = ""
    os: str = "All"
    age_min: int = 18
    age_max: int = 65
    daily_budget: float | None = None
    ads: list[AdDraft] = field(default_factory=list)
    # ACL-1775: "website" (как всегда) или "instant_form" (только API-бэкенд).
    destination: str = "website"
    # ACL-1767 (только API-бэкенд): пусто = как раньше, в черновике и плане ключей нет.
    gender: str = ""            # "men" | "women"
    languages: list[str] = field(default_factory=list)   # дополнительные языки
    device: str = ""            # "mobile" | "desktop" (пусто = все устройства)
    os_min: str = ""            # минимальная версия ОС, например "14"
    start_time: str = ""        # "YYYY-MM-DDTHH:MM", время часового пояса кабинета
    # ACL-1443 (только API-бэкенд): lifetime-бюджет кампании и расписание. Пусто = daily, как раньше;
    # ключи в слотах, черновиках и планах появляются только при lifetime.
    budget_type: str = ""       # "" (daily) | "lifetime"
    end_time: str = ""          # "YYYY-MM-DDTHH:MM", время часового пояса кабинета
    schedule: list = field(default_factory=list)   # [{"days": [0..6], "start_minute", "end_minute"}]
    # ACL-3023: сетку правил байер руками - план не приводит её к норме 15:00-02:00.
    schedule_by_hand: bool = False
    # ACL-1768: номер набора в кампании (явный, не по порядку слотов) и поля уровня набора.
    adset_index: int = 0
    language: str = ""          # язык набора; пусто = язык кампании (CampaignDraft.language)
    pixel_id: str = ""          # пиксель набора; пусто = пиксель кампании/кабинета

    #: ACL-1772: None сохраняет прежние семь ручных площадок.
    placements: dict | None = None

    def to_preview_dict(self) -> dict[str, Any]:
        out = {
            "name": self.name,
            "targeting": self.targeting_label or "—",
            "os": self.os,
            "age": f"{self.age_min}-{self.age_max}",
            "daily_budget": self.daily_budget,
            "ads": [a.to_preview_dict() for a in self.ads],
        }
        if self.destination != "website":
            out["destination"] = self.destination
        for key in ("gender", "languages", "device", "os_min", "start_time", "language", "pixel_id", "placements",
                    "budget_type", "end_time", "schedule"):
            if getattr(self, key):
                out[key] = getattr(self, key)
        return out


def share_first_headline(draft: Any) -> None:
    """ACL-2406: объявления 2+ набора берут заголовок и описание у объявления 1 этого набора.

    Ad 1 набора по Primary text 1 задаёт заголовок и описание всего набора (наборы могут
    различаться языком и аудиторией); у остальных остаются только свои тексты. Тексты 2-5
    объявления 2+ тоже получают эти заголовок и описание. Идемпотентно; объявление 1 набора
    и его тексты не трогаются.
    """
    for ad_set in getattr(draft, "ad_sets", None) or []:
        first = None
        for ad in ad_set.ads:
            if first is None:
                first = ad
                continue
            ad.ad_title = first.ad_title
            ad.ad_link_description = first.ad_link_description
            for variant in ad.text_variants:
                variant["headline"] = first.ad_title
                variant["description"] = first.ad_link_description
            # ACL-3080: Ad 1 в режиме Type отдаёт ВСЕ свои заголовки и описания; библиотечный - первые.
            # Свои заголовки объявления 2+ в Type не используются (карточка их и не показывает).
            typed = getattr(first, "typed_texts", None)
            if isinstance(typed, dict):
                ad.set_titles = [str(x) for x in (typed.get("headlines") or []) if str(x).strip()]
                ad.set_descriptions = [str(x) for x in (typed.get("descriptions") or []) if str(x).strip()]
            else:
                ad.set_titles = [x for x in [str(first.ad_title or "").strip()] if x]
                ad.set_descriptions = [x for x in [str(first.ad_link_description or "").strip()] if x]


@dataclass
class CampaignDraft:
    """One campaign to create in Ads Manager UI.

    status values:
      "DRAFT"  — fill wizard fully, do NOT click Publish (default)
      "ACTIVE" — fill wizard, click Publish → live campaign
    """

    name: str
    country: str
    account_label: str
    objective: str = "Leads"
    status: str = "DRAFT"
    link: str = ""
    pixel_id: str = ""
    language: str = ""
    page_id: str | None = None
    ad_account_id: str | None = None
    ad_sets: list[AdSetDraft] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Empty form fields are explicit choices; older callers may omit them.
    link_provided: bool = False
    language_provided: bool = False
    # Builder Page selection is campaign-local; empty means automatic, never map fallback.
    page_provided: bool = False
    page_name: str = ""
    page_name_unique: bool = False
    page_origin: str = ""
    bid_strategy: str = "LOWEST_COST_WITHOUT_CAP"
    target_cpa: str = ""

    @property
    def ad_count(self) -> int:
        return sum(len(ad_set.ads) for ad_set in self.ad_sets)

    def to_preview_dict(self) -> dict[str, Any]:
        return {
            "Campaign Name": self.name,
            "Countries": self.country,
            "Account": self.account_label,
            "Ad Account ID": self.ad_account_id or "—",
            "Page ID": self.page_id or "—",
            "Status": self.status,
            "Objective": self.objective,
            "Link": self.link or "—",
            "Language": self.language or "—",
            "Bid strategy": "Target CPA" if self.bid_strategy == "COST_CAP" else "Highest volume",
            "Target CPA": self.target_cpa,
            "ad_sets": [a.to_preview_dict() for a in self.ad_sets],
            "errors": self.errors,
            "warnings": self.warnings,
        }


@dataclass
class RpaPublishResult:
    campaign_name: str
    success: bool = False
    error: str | None = None
    steps_completed: list[str] = field(default_factory=list)
    screenshot_paths: list[str] = field(default_factory=list)
    campaign_id: str | None = None
    adset_id: str | None = None
    ad_ids: list[str] = field(default_factory=list)
    # Ad-level steps that failed while the run as a whole still reached the
    # end. `success` stays True because the draft really was created — but a
    # draft whose ad has no creative must not be published, and until now the
    # only trace of that was a telemetry line nobody reads before clicking
    # Publish (run 58c3cb9b53c6: ad3 had no media, result said success).
    warnings: list[str] = field(default_factory=list)
    # Steps whose failure makes the draft unsafe to publish, as opposed to
    # merely imperfect. Separate from `warnings` because the operator needs to
    # know which of the two they are looking at without reading the text.
    blocking_failures: list[str] = field(default_factory=list)
    # Telemetry run id of this campaign (ACL-1437): shown under "Technical
    # details" so a card can be matched to rpa_telemetry.jsonl.
    run_id: str | None = None
    page_id: str = ""
    page_name: str = ""
    page_origin: str = ""

    @property
    def publishable(self) -> bool:
        """Did the run finish AND produce a draft a human may publish?

        `success` answers only the first half — the automation reached the end
        and a draft exists. Treating it as the second half is how a draft whose
        ad had no creative came back green. Keep the two apart: `success` is
        about execution, `publishable` is about the campaign.
        """
        return bool(self.success) and not self.blocking_failures

    def to_job_dict(self) -> dict[str, Any]:
        out = {
            "campaign_name": self.campaign_name,
            "success": self.success,
            # Everything the operator needs in order NOT to publish a broken
            # draft. `warnings` existed on the object but was never serialized,
            # so the layer that shows results to a human never received it.
            "publishable": self.publishable,
            "warnings": self.warnings,
            "blocking_failures": self.blocking_failures,
            # ACL-1437: the same failures as a short readable list (title,
            # impact, action per step). `error` keeps the old plain text for
            # older readers and Sentry.
            "problems": _failure_policy.problems(
                list(self.blocking_failures) + list(self.warnings)),
            "run_id": self.run_id,
            "campaign_id": self.campaign_id,
            "adset_id": self.adset_id,
            "creative_id": None,
            "ad_id": self.ad_ids[0] if self.ad_ids else None,
            "ad_ids": self.ad_ids,
            "error": self.error,
            "steps_completed": self.steps_completed,
            "screenshots": self.screenshot_paths,
        }
        if self.page_origin:
            out.update(page_id=self.page_id, page_name=self.page_name, page_origin=self.page_origin)
        return out
