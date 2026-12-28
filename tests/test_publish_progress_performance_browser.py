"""Progress updates and terminal status on the real Builder with fake jobs."""
import re
import sys
from pathlib import Path

from playwright.sync_api import expect

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_multi_publish_browser import add, browser, html, ready, ui  # noqa: E402,F401
import test_builder_multi_publish_browser as publish  # noqa: E402


def test_publish_progress_does_not_audit_other_campaigns_or_scroll(ui, monkeypatch):
    page, state = ui
    original_view = publish._job_view
    monkeypatch.setattr(publish, '_job_view', lambda job: {**original_view(job), 'errors': job.get('errors', [])})
    original_progress = publish._progress_view

    def progress(job_id, job):
        result = original_progress(job_id, job)
        if job.get('blocker'):
            result['campaigns'][0]['blocker'] = job['blocker']
        return result

    monkeypatch.setattr(publish, '_progress_view', progress)
    add(page, 0)
    add(page, 1)
    ready(page)
    page.evaluate("""() => {
      window.publishScrolls = [];
      const scrollIntoView = Element.prototype.scrollIntoView;
      Element.prototype.scrollIntoView = function(options) {
        if (this.matches('.cb-status-panel')) publishScrolls.push(options);
        return scrollIntoView.call(this, options);
      };
    }""")
    page.locator('.cbd-publish-all').click()
    page.locator('#sfc-ok').click()
    dots = page.locator('.cbd-camp .cbd-ind-build-run')
    expect(dots).to_have_count(2, timeout=20000)
    stop_buttons = page.locator('.cb-status-panel button[id^="cb-stop-"]')
    expect(stop_buttons).to_have_count(2)
    # Startup can still run real draft checks after writing the send receipts.
    # Wait for the last job's second status poll before measuring steady progress.
    last_id = next(reversed(state['jobs']))
    with page.expect_response(lambda response: response.url.endswith('/publish-jobs/' + last_id)):
        pass
    page.evaluate("""() => {
      window.progressAudits = [];
      const lines = cbPreflight.lines;
      cbPreflight.lines = function(...args) {
        progressAudits.push(new Error().stack);
        return lines.apply(this, args);
      };
    }""")
    next(iter(state['jobs'].values()))['blocker'] = 'Synthetic job attention'
    expect(page.locator('.cbd-camp .cbd-ind[title="Synthetic job attention"]')).to_have_count(1)
    expect(dots).to_have_count(1)
    assert page.evaluate('progressAudits') == []
    assert page.evaluate('publishScrolls') == []
    assert len(state['jobs']) == 2
    expect(stop_buttons).to_have_count(2)
    for job in state['jobs'].values():
        job['status'] = 'done'
        job['errors'] = ['Synthetic failure']
    expect(stop_buttons).to_have_count(0, timeout=15000)
    expect(dots).to_have_count(0)
    expect(page.locator('.cbd-tick-box:enabled')).to_have_count(2)
    assert page.evaluate('publishScrolls') == []


def test_publish_lock_refresh_keeps_cached_validation_gate(ui):
    page, _ = ui
    add(page, 0)
    ready(page)
    page.evaluate("""() => {
      const lines = cbPreflight.lines;
      window.ruleRuns = 0;
      cbPreflight.lines = function(...args) {
        ruleRuns++;
        return lines.apply(this,args).concat({rule:'synthetic', status:'error', label:'Synthetic validation'});
      };
      cbTree.refreshAudit();
    }""")
    button = page.locator('.cbd-publish-all')
    expect(button).to_be_disabled()
    counts = page.evaluate("""() => new Promise(resolve => {
      const before = ruleRuns;
      cbTree.queueBuildRefresh(null, true);
      requestAnimationFrame(() => resolve([before,ruleRuns]));
    })""")
    assert counts[0] == counts[1]
    expect(button).to_be_disabled()
    expect(button).to_have_attribute('title', re.compile('Synthetic validation'))
