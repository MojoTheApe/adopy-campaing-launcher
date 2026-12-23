"""UI говорит то, что происходит на самом деле: таргеты, пометки, пустой отчёт робота."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src.analysis_agent import targeting_registry as tr
from src.fb_api import preflight_rules as pf
from src.web import app as web
from src.web import robot_health as rh

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "web" / "templates" / "report.html"


def _node() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    return node


# ── билдер не предлагает таргеты, которые сборка не применит ───────────────

@pytest.mark.parametrize("workbook", [False, True])
def test_builder_offers_only_the_target_library(monkeypatch, tmp_path, workbook):
    monkeypatch.setattr(tr, "_store", lambda: tmp_path / "targeting_registry.json")
    monkeypatch.setattr(web, "_sync_team_library_in_background", lambda: None)
    xlsx = tmp_path / "upload.xlsx"
    if workbook:
        xlsx.write_bytes(b"x")
    monkeypatch.setattr(web, "get_upload_fb_excel_path", lambda: str(xlsx))
    monkeypatch.setattr(web, "load_reference_data", lambda _p: {"interests": {"Day": "Day trading"}, "ad_copy": {}})
    monkeypatch.setattr(web, "_ref_opts_cache", None)
    assert web._load_ref_options()["targetings"] == []


# ── сохранённый таргет, которого нет в библиотеке ──────────────────────────

def _sets_input(*missing):
    return {"destination": "website", "ads": [], "ad_sets": [
        {"destination": "website", "targeting_missing": m, "ads": []} for m in missing]}


@pytest.mark.parametrize("missing,status,detail", [
    ([""], "ok", ""),
    (["Day"], "warning", "Day"),
    (["", "Day"], "warning", "Ad set 2: Day"),
])
def test_missing_target_is_a_warning_in_python_and_on_the_page(tmp_path, missing, status, detail):
    inp = _sets_input(*missing)
    py = {v["rule"]: v for v in pf.evaluate_client(inp)}["targeting_in_library"]
    assert (py["status"], py["detail"]) == (status, detail)
    fixtures = tmp_path / "f.json"
    fixtures.write_text(json.dumps({"c": inp}), encoding="utf-8")
    run = subprocess.run([_node(), str(ROOT / "tests" / "preflight_harness.cjs"), str(TPL), "--evaluate",
                          str(fixtures)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["c"] == pf.evaluate_client(inp)


def test_the_page_matches_target_names_like_the_registry(tmp_path):
    script = tmp_path / "missing.cjs"
    script.write_text(r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(process.argv[2], 'utf8');
const a = html.indexOf('window.cbTargetingMissing = function');
assert(a > 0, 'cbTargetingMissing is not in the template');
const code = html.slice(a, html.indexOf('\n  };', a) + 5);
const ctx = { window: {}, REF: { targetings: [{ code: 'Day  Trading' }] } };
vm.runInNewContext(code, ctx);
const missing = ctx.window.cbTargetingMissing;
assert.equal(missing('day trading'), '');
assert.equal(missing('Day'), 'Day');
assert.equal(missing(''), '');
ctx.REF = { targetings: [] };
assert.equal(missing('Day'), 'Day');
ctx.REF = {};   // список не загружен - не утверждаем, что таргета нет
assert.equal(missing('Day'), '');
ctx.REF = { targetings: [], targetings_ready: false };   // the shared library was never read here yet
assert.equal(missing('Day'), '');
""", encoding="utf-8")
    run = subprocess.run([_node(), str(script), str(TPL)], capture_output=True, text=True,
                         encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr


def test_first_visit_reads_the_library_and_the_builder_takes_it_without_a_reload(tmp_path):
    script = tmp_path / "first.cjs"
    script.write_text(r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(process.argv[2], 'utf8');
const a = html.indexOf('window.cbTargetingMissing = function');
const code = html.slice(a, html.indexOf('/* Пометка под полем.', a));
const REF = { targetings: [], targetings_ready: false }, painted = [];
const window = { cbPaintTargeting: s => painted.push(s), cbTree: { refreshAudit: () => painted.push('audit') } };
const answer = { ok: true, library: { ok: true }, profiles: [{ name: 'Day', interests: 'Day trading', narrow: 'Forex' }] };
const asked = [];
const fetch = url => { asked.push(url); return Promise.resolve({ json: () => Promise.resolve(answer) }); };
vm.runInNewContext(code, { window, REF, fetch, document: { querySelectorAll: () => ['slot'] } });
setTimeout(() => {
  assert.deepEqual(asked, ['/api/targeting-profiles']);
  assert.equal(JSON.stringify(REF.targetings), JSON.stringify([{ code: 'Day', label: 'Day', fb_interest: 'Day trading [AND] Forex' }]));
  assert.equal(window.cbTargetingMissing('day'), '');
  assert.equal(window.cbTargetingMissing('Night'), 'Night');
  assert.deepEqual(painted, ['slot', 'audit']);
}, 20);
""", encoding="utf-8")
    run = subprocess.run([_node(), str(script), str(TPL)], capture_output=True, text=True,
                         encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize("configured,synced,ready", [(False, "", True), (True, "", False), (True, "2026-12-23", True)])
def test_the_page_knows_whether_the_library_was_ever_read(monkeypatch, configured, synced, ready):
    from src.analysis_agent import team_library as tl
    monkeypatch.setattr(web, "_read_ref_options", lambda: {"targetings": []})
    monkeypatch.setattr(tl, "configured", lambda: configured)
    monkeypatch.setattr(tl, "status", lambda kind: {"synced_at": synced})
    assert web._load_ref_options()["targetings_ready"] is ready


# ── пустой отчёт робота ────────────────────────────────────────────────────

@pytest.mark.parametrize("context", [rh.page_context, rh.popover_context])
def test_empty_robot_report_says_what_it_covers(tmp_path, context):
    no_file = context(tmp_path)["error"]
    (tmp_path / "rpa_telemetry.jsonl").write_text("", encoding="utf-8")
    no_runs = context(tmp_path)["error"]
    for text in (no_file, no_runs):
        assert "only browser robot runs on this machine" in text
        assert "Meta API are listed in Recent runs" in text
        assert "jsonl" not in text
    assert "No robot runs are logged yet" in no_file
    assert "no finished runs" in no_runs
