"""ACL-3554: invented Home — the whole report page with its real scripts, and a company traffic answer built by
the real `company_traffic.build`. No network, no Meta, no Hub; every name and number is made up."""
from __future__ import annotations

import math
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd

from src.web import account_links as links, app as web, company_traffic as ct
from src.web.app import templates
from tests._home_overview_site import build_amap

ROOT = Path(__file__).resolve().parents[1]
ME = "Alex Moor"
EVIL = '<img src=x onerror="window.__pwned=1">'

BUYERS = [("Alex Moor", "A"), ("Nora Vale", "A"), ("Mira Stone", "A"), ("Ben Ortega", "B"), ("Ivy Lund", "B"),
          ("Theo Marsh", "C"), ("Sara Quill", "C"), ("Owen Hart", "A"), ("Lena Frost", "B"), ("Max Doyle", "C"),
          ("Rita Shaw", "A"), ("Finn Cole", "B"), ("Zoe Marsh", "C")]                      # Zoe has no traffic
GOALS = {"Peru": 90, "Colombia": 90, "Chile": 100, "Ecuador": 90, "Mexico": 110, "Saudi Arabia": 180,
         "United Arab Emirates": 150, "Kuwait": 170}
# buyer, country, account, number, spend, leads, FTDs
LAUNCHES = [
    (0, "Peru", "Demo_AM01", 1, 410, 58, 7), (0, "Peru", "Demo_AM01", 2, 210, 26, 2), (0, "Colombia", "Demo_AM02", 1, 390, 31, 2),
    (0, "Chile", "Demo_AM03", 1, 95, 12, 1), (0, "Saudi Arabia", "Demo_AM04", 1, 760, 49, 5),
    (1, "Peru", "Demo_NV21", 1, 360, 12, 0), (1, "Kuwait", "Demo_NV22", 1, 690, 38, 5), (2, "Peru", "Demo_MS11", 1, 820, 131, 13),
    (2, "Mexico", "Demo_MS12", 1, 505, 61, 4), (3, "Peru", "Demo_BO11", 1, 580, 93, 12), (3, "Peru", "Demo_BO11", 2, 400, 48, 4),
    (3, "United Arab Emirates", "Demo_BO13", 1, 420, 31, 3), (3, "Ecuador", "Demo_BO12", 1, 310, 27, 0),
    (4, "Chile", "Demo_IL31", 1, 640, 88, 8), (4, "Mexico", "Demo_IL32", 1, 130, 15, 1), (5, "Colombia", "Demo_TM31", 1, 430, 55, 6),
    (5, "Colombia", "Demo_TM31", 2, 310, 24, 2), (5, "Saudi Arabia", "Demo_TM32", 1, 360, 14, 2),
    (6, "Ecuador", "Demo_SQ41", 1, 470, 66, 7), (6, "United Arab Emirates", "Demo_SQ42", 1, 980, 40, 4),
    (7, "Peru", "Demo_OH51", 1, 540, 61, 4), (7, "Chile", "Demo_OH52", 1, 460, 63, 6), (8, "Kuwait", "Demo_LF61", 1, 520, 22, 1),
    (9, "Mexico", "Demo_MD71", 1, 720, 97, 8), (10, "Colombia", "Demo_RS81", 1, 140, 19, 1),
]
CODES = {"Peru": "PE", "Colombia": "CO", "Chile": "CL", "Ecuador": "EC", "Mexico": "MX", "Saudi Arabia": "SA",
         "United Arab Emirates": "AE", "Kuwait": "KW"}
BUDGETS = {("Demo_AM01", "1"): 40.0, ("Demo_AM01", "2"): 30.0, ("Demo_AM02", "1"): 35.0, ("Demo_AM04", "1"): 60.0}
MY_ACCOUNTS = [("Demo_AM01", "Peru", ""), ("Demo_AM02", "Colombia", ""), ("Demo_AM03", "Chile", ""),
               ("Demo_AM04", "Saudi Arabia", ""), ("Demo_AM05", "Peru", ""), ("Demo_AM06", "Mexico", "blocked")]


NO_PROFILE = "Demo_AM05"


def adset(country: str, number: int) -> str:
    return f"{CODES[country]}_Demo_Offer_{number}"


def frame(launches=LAUNCHES) -> pd.DataFrame:
    return pd.DataFrame([{"Country Final": c, "CM": BUYERS[b][0], "Account Alias": a, "Adset Name": adset(c, n),
                          "$ Spend": float(s), "# Leads": lead, "# FTDs": f, "$ Net": f * 200.0 - 100} for b, c, a, n, s, lead, f in launches])


def money(n: float) -> str:
    """Dollars as the table writes them: up to the next dollar, a negative amount to the nearest one."""
    whole = math.floor(n + 0.5) if n < 0 else math.ceil(n - 1e-6)
    return f"{'-' if whole < 0 else ''}${abs(whole):,}"


def teams(available: bool = True) -> dict:
    if not available:
        return {"available": False, "teams": [], "buyers": []}
    return {"available": True, "teams": [{"id": t, "name": f"Team {t}"} for t in "ABC"],
            "buyers": [{"name": name, "team_ids": [team]} for name, team in BUYERS]}


def answer(df=None, *, stats=True, team_list=None, goals=GOALS) -> dict:
    data = ct.build((frame() if df is None else df) if stats else None,
                    [{"country": c, "cpa": v} for c, v in goals.items()], [name for name, _ in BUYERS], ME)
    ct.join_teams(data, teams() if team_list is None else team_list)
    for row in data["rows"]:
        if row["mine"]:
            row["account_key"] = web._account_names.account_key(row["account"])
            row["budget_day"] = BUDGETS.get((row["account"], row["adset"][-1]))
    return {"period": {"from": "2026-12-01", "to": "2026-12-28"}, "stats_time": None,
            "accounts_without_spend": {"available": True, "items": []}, **data}


def amap(monkeypatch, tmp_path, accounts=MY_ACCOUNTS) -> dict:
    """The account map of the person: their accounts, with the same numbers as their launches."""
    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: str(tmp_path / "synthetic.csv"))
    monkeypatch.setattr(web, "get_ad_account_map_path", lambda: str(tmp_path / "synthetic.csv"))
    head = "account_name,ad_account_id,page_id,multilogin_instance,folder_id,profile_id,proxy_type,proxy_host,proxy_port,proxy_user,proxy_pass"
    lines = [f"{name},act_{i},1,A,f,{'' if name == NO_PROFILE else f'prof-{i}'},,,,," for i, (name, _, _) in enumerate(accounts, 1)]
    (tmp_path / "synthetic.csv").write_text("\n".join([head, *lines]) + "\n", encoding="utf-8")
    spec: dict[str, list] = {}
    for name, country, status in accounts:
        spec.setdefault(country, []).append((name, 1, status, "account disabled" if status else "", 0))
    view = build_amap(web, links, monkeypatch, spec)
    for mc in view["countries"]:
        for row in mc.get("rows") or []:
            own = [x for x in LAUNCHES if x[0] == 0 and x[2] == row["account"] and x[1] == mc["country"]]
            spend, leads, ftds = (sum(x[i] for x in own) for i in (4, 5, 6))
            row.update(has_data=bool(own), spend=spend if own else None, leads=leads, deposits=ftds)
        for key, field in (("spend", "spend"), ("leads", "leads"), ("deposits", "deposits")):
            mc[key] = sum(row[field] or 0 for row in mc.get("rows") or [])
    view["totals"] = {key: sum(mc[key] for mc in view["countries"]) for key in ("spend", "leads", "deposits")}
    return view


def render(monkeypatch, tmp_path, view, role: str = "", email: str = "") -> str:
    from test_web_drill import _MOCK_REPORT, _render_html
    from tests.test_web_home import _hub_scope

    if role:
        monkeypatch.setenv("ACL_WEB_USER", email)
        _hub_scope(monkeypatch, tmp_path)
    else:
        monkeypatch.delenv("ACL_WEB_USER", raising=False)
    monkeypatch.setitem(templates.env.globals, "web_role", lambda *_: role)
    monkeypatch.setitem(templates.env.globals, "account_map", view)
    monkeypatch.setitem(templates.env.globals, "user_assign_enabled", lambda: False)
    return _render_html(_MOCK_REPORT, fb_backend="api")


def open_accounts(page) -> None:
    """ACL-3596: the campaigns of Company traffic stand under closed accounts; opens every one of the open countries.
    ACL-3629: with Expand all, which shows the rows of the feed and reads no account; the other countries stay closed."""
    page.evaluate("""() => {
      const open = () => [...document.querySelectorAll('#ct-body [data-ct-country][aria-expanded="true"]')].map(b => b.dataset.ctCountry);
      const before = open();
      const all = document.querySelector('#ct-body [data-ct-fold="open"]');
      if (!all) return;
      all.click();
      for (const country of open().filter(c => !before.includes(c)))
        document.querySelector(`#ct-body [data-ct-country="${CSS.escape(country)}"]`).click();
    }""")


class Site:
    """Serves one page. `traffic` is (status, JSON) for /api/company-traffic and may be changed."""

    def __init__(self, html: str, traffic: dict):
        self.html, self.status, self.traffic = html, 200, traffic
        self.asked: list[str] = []

    def route(self, r):
        request, url = r.request, urlparse(r.request.url)
        path = url.path
        if request.resource_type == "document":
            return r.fulfill(content_type="text/html", body=self.html)
        if path.startswith("/static/"):
            asset = ROOT / "src/web/static" / path[len("/static/"):]
            if asset.is_file():
                return r.fulfill(path=str(asset))
        if request.resource_type == "script":
            return r.fulfill(content_type="application/javascript", body="")
        if path == "/api/company-traffic/account":       # ACL-3629: this stand has no contents, so the rows stay
            return r.fulfill(status=503, json={"error": "Not in this stand."})
        if path == "/api/company-traffic":
            self.asked.append(url.query)
            return r.fulfill(status=self.status, json=self.traffic)
        if path == "/api/team-accounts":                # ACL-3636: a lead's page asks at once
            return r.fulfill(json={"ok": True, "accounts": []})
        if path == "/warm/state":                       # the web dashboard: profiles can be opened from the page
            return r.fulfill(json={"available": True, "actions": True, "accounts": {}})
        if path == "/goals":
            return r.fulfill(json={"ok": True, "cm": ME, "revision": 1, "managers": [{"cm": ME, "name": ME}],
                                   "goals": [{"country": c, "cpa": v, "ftd": 10} for c, v in GOALS.items()]})
        return r.fulfill(json={"ok": True, "files": [], "profiles": [], "rows": [], "accounts": {}, "waiting": False,
                               "running": [], "buyers": [], "goals": [], "summary": {}})
