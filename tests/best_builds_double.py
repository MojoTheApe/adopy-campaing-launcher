"""Test double of GET /api/best-builds and /api/best-builds/form (the ACL-3534 contract), all data made up."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

STATIC = Path(__file__).resolve().parents[1] / "src" / "web" / "static"
COUNTRY, CID = "Mexico", "mexico"
ACCOUNT, OTHER = "Demo_DQ_214", "Demo_DQ_215"
COLORS = {"calc_01": ("#1f7a6b", "#d9a24a"), "calc_02": ("#6b3f8f", "#d680b0"), "biz": ("#2f5597", "#78b7dd"),
          "inv": ("#8f3a3a", "#e0ab6c"), "grid": ("#3c8a4e", "#b9cf5a")}


def totals(ftds, cpa, cpl, cr, spend, leads=None):
    return {"ftds": ftds, "leads": leads, "spend": spend, "cpa": cpa, "cpl": cpl, "cr": cr}


def ad(name, image, total, text, headline, *, kind="image", in_library=True):
    return {"name": name, "totals": total, "texts_count": 3, "text": text, "headline": headline, "button": "LEARN_MORE",
            "creative": {"kind": kind, "name": image + ".png", "in_library": in_library,
                         "preview_url": f"/creative-file?path={image}.png" if in_library else None}}


def build(bid, name, groups, launches, people, total, ads, *, budget=50, restored=False, missing=(), summary="Broad · 35-65 · Spanish"):
    return {"id": bid, "name": name, "groups": groups, "launches": launches, "people": people,
            "budget": {"amount": budget, "level": "campaign" if budget else None, "type": "daily" if budget else None,
                       "currency": "USD" if budget else None}, "partly_restored": restored,
            "missing": list(missing), "totals": total, "adsets": [{"name": name, "summary": summary, "totals": total, "ads": ads}]}


def answer() -> dict:
    calc = "Calcula cuánto puedes ganar con Pemex…"
    return {
        "state": "ok", "incomplete": False, "country": COUNTRY, "period": {"from": "2026-12-01", "to": "2026-12-24"},
        "country_cr": 4.6, "people": [{"id": "p1", "name": "Ana"}, {"id": "p2", "name": "Ben"}],
        "assets": [
            {"asset": "PeF", "label": "Pemex", "ftds": 44, "builds": [
                build("b1", "MX_PeF_All_Image_Broad_35", ["stable", "high_cr"], 5, ["p1", "p2"], totals(28, 186, 11, 5.9, 5208), [
                    ad("pemex_calc_01", "calc_01", totals(17, 178, 10, 6.2, 3026), calc, "Empieza hoy"),
                    ad("pemex_calc_02", "calc_02", totals(11, 198, 12, 5.5, 2182), "Descubre la calculadora de Pemex…", "Haz tu cálculo")]),
                build("b2", "MX_PeF_iOS_Image_Finance_35", ["new"], 2, ["p2"], totals(9, 238, 13, 5.1, 2142), [
                    ad("pemex_fin", "calc_02", None, "Finanzas claras en un minuto…", "Ver más")], budget=60),
                build("b3", "MX_PeF_All_Image_Business_30", ["stable"], 3, ["p1"], totals(7, 229, 12, 4.8, 1603), [
                    ad("pemex_biz", "biz", totals(7, 229, 12, 4.8, 1603), "Para negocios de cualquier tamaño…", "Conoce más")])], "early": []},
            {"asset": "ArF", "label": "Aramco", "ftds": 24, "builds": [
                build("b4", "MX_ArF_All_Image_Investors_40", ["stable"], 3, ["p1"], totals(19, 204, 12, 5.4, 3876), [
                    ad("aramco_inv", "inv", totals(19, 204, 12, 5.4, 3876), "Invierte en energía desde casa…", "Regístrate")]),
                build("b5", "MX_ArF_All_Image_Broad_35", ["new", "high_cr"], 2, ["p2"], totals(5, 241, 11, 6.8, 1205), [
                    ad("aramco_grid", "grid", totals(5, 241, 11, 6.8, 1205), "Energía para todos…", "Únete")])], "early": []},
            {"asset": "CfF", "label": "CFE", "ftds": 12, "builds": [
                build("b6", "MX_CfF_All_Image_Broad_35", [], 1, ["p1"], totals(12, None, None, None, None), [
                    ad("cfe_old", "old", None, "Texto de ejemplo…", "Más información", in_library=False)],
                    budget=None, restored=True, missing=["page_id", "pixel_id", "budget", "ad_0_creative_file"])],
             "early": [build("b7", "MX_CfF_All_Image_Home_30", [], 1, ["p2"], totals(1, 310, 14, 3.1, 310), [
                 ad("cfe_home", "biz", totals(1, 310, 14, 3.1, 310), "Ahorra en casa…", "Empieza")])]},
        ],
    }


def form(build_id: str) -> dict | None:
    for place in answer()["assets"]:
        for b in place["builds"] + place["early"]:
            if b["id"] != build_id:
                continue
            _cc, _code, os_, kind, tgt, age = b["name"].split("_")
            ads = b["adsets"][0]["ads"]
            fields = {"asset": place["asset"], "adset_count": "1", "budget": str(b["budget"]["amount"] or ""), "budget_type": "daily",
                      "page_id": "PAGE_OF_ANOTHER_ACCOUNT", "pixel_id": "PIXEL_OF_ANOTHER_ACCOUNT", "targeting": tgt + ", Interest", "os": os_,
                      "age": age, "language": "Spanish", "destination": "website", "ad_count": str(len(ads)), "name_override": ""}
            for i, a in enumerate(ads):
                fields.update({f"ad_{i}_adset": "0", f"ad_{i}_creative_type": kind, f"ad_{i}_text_mode": "typed", f"ad_{i}_cta": a["button"],
                               f"ad_{i}_creative_file": a["creative"]["name"] if a["creative"]["in_library"] else "",
                               f"ad_{i}_tbody1": a["text"], f"ad_{i}_thead1": a["headline"], f"ad_{i}_tname": "Text 1"})
            return {"id": build_id, "missing": b["missing"],
                    "form": {"fields": fields, "shown": {"targeting": tgt, "os": os_}, "hint": "", "hints": [""], "ads": len(ads)}}
    return None


def form_instant() -> dict:
    """Сохранённая форма другого аккаунта: два набора, Instant Form, Lifetime, своё имя, следы публикации."""
    fields = {"asset": "PeF", "adset_count": "2", "ad_count": "2", "budget": "500", "budget_type": "lifetime", "start_time": "", "end_time": "",
              "page_id": "PAGE_OF_ANOTHER_ACCOUNT", "pixel_id": "PIXEL_OF_ANOTHER_ACCOUNT", "name_override": "Winter push", "adset_1_name": "Forms",
              "sent_as": "Winter push_01.12", "copy_n": "2", "os": "All", "age": "35", "language": "Spanish", "targeting": "Broad",
              "destination": "website", "adset_1_destination": "instant_form", "adset_1_targeting": "Broad", "adset_1_os": "All", "adset_1_age": "35"}
    for i, (kset, cta) in enumerate((("0", "SHOP_NOW"), ("1", "SEE_DETAILS"))):
        fields.update({f"ad_{i}_adset": kset, f"ad_{i}_creative_type": "Image", f"ad_{i}_creative_file": "calc_01.png", f"ad_{i}_cta": cta,
                       f"ad_{i}_form_id": f"FORM_OF_ANOTHER_ACCOUNT_{i}", f"ad_{i}_form_source": "existing", f"ad_{i}_text_mode": "typed",
                       f"ad_{i}_tbody1": "Texto", f"ad_{i}_thead1": "Titulo", f"ad_{i}_tname": "Text 1"})
    return {"id": "b1", "missing": ["page_id", "pixel_id", "end_time", "adset_1_language", "ad_1_adset"],
            "form": {"fields": fields, "shown": {"targeting": "Broad"}, "hint": "", "hints": ["", ""], "ads": 2}}


def page_html(accounts=(ACCOUNT, OTHER)) -> str:
    from test_web_drill import _MOCK_REPORT, _render_html

    country = {**_MOCK_REPORT["countries"][0], "country": COUNTRY, "open_recs": {a: [] for a in accounts}, "close_recs": {}}
    facts = json.dumps({a: {"currency": "USD"} for a in accounts})
    return _render_html({**_MOCK_REPORT, "countries": [country], "is_fallback_mode": False}).replace(
        "</body>", f"<script>window.CB_ACCOUNT_FACTS = {facts};</script></body>")


def _svg(name: str) -> str:
    a, b = COLORS.get(name.rsplit(".", 1)[0], ("#777", "#bbb"))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="382" height="200"><defs><linearGradient id="g" x2="1" y2="1"><stop stop-color="{a}"/>'
            f'<stop offset="1" stop-color="{b}"/></linearGradient></defs><rect width="382" height="200" fill="url(#g)"/></svg>')


class Double:
    """Routes of one page. `status`/`data` are what the list answers, `form_status` is the answer of the form call."""

    def __init__(self, html: str):
        self.html, self.data, self.status, self.form_status, self.form = html, answer(), 200, 200, None
        self.templates: list[dict] | None = []
        self.asked: list[str] = []
        self.writes: list[str] = []

    def route(self, r):
        url = urlparse(r.request.url)
        if r.request.method != "GET":
            self.writes.append(url.path)
        if r.request.resource_type == "document":
            return r.fulfill(content_type="text/html", body=self.html)
        if url.path.startswith("/static/") and (STATIC / url.path[8:]).is_file() and url.path.endswith((".js", ".css")):
            kind = "text/css" if url.path.endswith(".css") else "application/javascript"
            return r.fulfill(content_type=kind, body=(STATIC / url.path[8:]).read_text(encoding="utf-8"))
        query = parse_qs(url.query)
        if url.path == "/api/best-builds":
            self.asked.append(query["country"][0])
            if self.status != 200:
                return r.fulfill(status=self.status, json={"error": "Best builds could not be read. Try again in a minute."})
            return r.fulfill(json=copy.deepcopy(self.data))
        if url.path == "/api/best-builds/form":
            got = self.form or form(query["id"][0])
            if self.form_status == 503:
                return r.fulfill(status=503, json={"error": "Statistics are still loading. Try again in a minute."})
            if self.form_status != 200 or got is None:
                return r.fulfill(status=404, json={"error": "This build is no longer in the list. Refresh the page."})
            return r.fulfill(json=got)
        if url.path == "/api/form-templates":
            return r.fulfill(status=500, json={}) if self.templates is None else r.fulfill(json={"templates": self.templates})
        if url.path == "/creative-file":
            return r.fulfill(content_type="image/svg+xml", body=_svg(query["path"][0]))
        files = [{"filename": n + ".png", "rel_path": n + ".png", "folder": "", "type": "Image", "size_bytes": 1} for n in COLORS]
        return r.fulfill(json={"files": files, "texts": [], "rows": [], "profiles": [], "waiting": False})


def open_page(browser, double: Double, view="builds", width=1280, height=900, theme="dark", now=None):
    ctx = browser.new_context(viewport={"width": width, "height": height}, color_scheme=theme)
    page = ctx.new_page()
    page.errors = []
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.route("**/*", double.route)
    if now is not None:
        page.clock.set_fixed_time(now)
    page.goto(f"http://acl.test/#country-{CID}-{view}")
    return page
