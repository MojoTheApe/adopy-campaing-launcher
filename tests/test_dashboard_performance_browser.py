"""Exercise live diagnostics in the rendered, offline 50-campaign Builder."""
import json
import sys
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_large_workspace_browser import browser, populate, ten_accounts, ui  # noqa: E402,F401


def test_diagnostics_suspend_and_export_bounded_numeric_history(ui):
    page, state = ui
    populate(page)
    page.evaluate("""() => {
      const interval = window.setInterval;
      const clear = window.clearInterval;
      window.monitorTicks = new Map();
      window.monitorSchedules = 0;
      window.setInterval = (callback, delay, ...args) => {
        if (delay !== 5000 || callback.name !== 'sample') return interval(callback, delay, ...args);
        const handle = -(++window.monitorSchedules);
        window.monitorTicks.set(handle, callback);
        return handle;
      };
      window.clearInterval = handle => {
        if (!window.monitorTicks.delete(handle)) clear(handle);
      };
    }""")
    panel = page.locator('#dashboard-performance')
    assert not panel.is_visible()
    assert page.evaluate('monitorSchedules') == 0

    trigger = page.locator('#cbd-panel [data-dashboard-performance]')
    trigger.click()
    assert panel.is_visible()
    assert panel.locator('[data-perf-value="accounts"]').inner_text() == '10'
    assert panel.locator('[data-perf-value="campaigns"]').inner_text() == '50'
    assert page.evaluate('monitorTicks.size') == 1
    page.evaluate("""() => {
      const now = performance.now.bind(performance);
      let offset = 0;
      const tick = monitorTicks.values().next().value;
      performance.now = () => now() + offset;
      try {
        for (let i = 0; i < 125; i++) {
          offset += 5000;
          tick();
        }
      } finally { delete performance.now; }
    }""")

    with page.expect_download() as download_info:
        panel.get_by_role('button', name='Download JSON').click()
    download = download_info.value
    with download.path().open(encoding='utf-8') as exported:
        data = json.load(exported)
    assert download.suggested_filename == 'adopy-tab-performance.json'
    samples = data['samples']
    assert len(samples) == 120
    assert 595000 <= samples[-1]['elapsedMs'] - samples[0]['elapsedMs'] < 600000
    assert all(s['elements'] > 10000 and s['archived'] == 0 for s in samples)
    assert all(value is None or isinstance(value, (int, float)) for s in samples for value in s.values())
    count_costs = [s['monitorMs'] for s in samples if s['countsElapsedMs'] == s['elapsedMs']]
    print(f'50 campaigns: median count sample {median(count_costs)} ms; max all samples '
          f'{max(s["monitorMs"] for s in samples)} ms')
    assert median(count_costs) < 15

    page.evaluate("""() => {
      Object.defineProperty(document, 'hidden', { configurable: true, value: true });
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    assert page.evaluate('monitorTicks.size') == 0
    page.evaluate("""() => {
      delete document.hidden;
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    assert page.evaluate('monitorTicks.size') == 1
    panel.get_by_role('button', name='Close', exact=True).click()
    assert not panel.is_visible()
    assert page.evaluate('monitorTicks.size') == 0
    assert trigger.evaluate('button => button === document.activeElement')
    assert not state['posts']
