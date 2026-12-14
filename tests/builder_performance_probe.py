"""Offline real-template profile: python tests/builder_performance_probe.py --campaigns 10 50.

Synthetic data only. All HTTP requests are intercepted; no ads or real drafts
are read or written. Frame samples use two rAF callbacks, not field INP.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]


def run(counts: list[int], accounts: int, samples: int, ads: int = 1) -> list[dict]:
    from playwright.sync_api import sync_playwright
    from test_builder_per_account import _render
    from test_drawer_review_browser import fields, OFFLINE_FILES

    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for count in counts:
            html = _render({f'Demo-{i}': [] for i in range(accounts)})
            context = browser.new_context()
            page = context.new_page()
            page.set_default_timeout(120000)  # Report slow stress cases instead of truncating their measurements.
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))

            def route(r):
                path = urlparse(r.request.url).path
                if r.request.resource_type == 'document':
                    r.fulfill(content_type='text/html', body=html)
                elif r.request.resource_type == 'script':
                    r.fulfill(content_type='application/javascript', body='')
                elif path == '/preview-publish':
                    f = fields(r.request)
                    r.fulfill(json={'plan': [
                        {'Campaign Name': f.get(f'camp_{i}_name', ''), 'errors': [], 'warnings': [], '_ads_raw': []}
                        for i in range(int(f.get('camp_count', 0)))
                    ]})
                elif path == '/api/builder-state':
                    r.fulfill(json={'ok': True, 'docs': {}})
                else:
                    r.fulfill(json={'files': OFFLINE_FILES, 'texts': [], 'profiles': [], 'waiting': False})

            page.route('**/*', route)
            page.goto('http://acl.test/')
            page.evaluate('''() => {
              window.perfTasks=[];
              new PerformanceObserver(l=>l.getEntries().forEach(e=>perfTasks.push(e.duration)))
                .observe({type:'longtask',buffered:true}); cbDrawer.open();
            }''')
            build_ms = page.evaluate('''([n,ads]) => {
              const start=performance.now(), fs=Array.from(document.querySelectorAll('form.open-account-form'));
              for(let i=0;i<n;i++) { const f=fs[i%fs.length]; cbAddSlot(f);
                const slot=f.querySelector('.cb-slot:last-child');
                slot.querySelector('[name$="_asset"]').value='Offer '+i;
                for(let a=1;a<ads;a++) cbAddAd(slot.querySelector('.cb-add-btn-sm')); }
              fs.forEach(f=>f.dispatchEvent(new Event('input',{bubbles:true})));
              return performance.now()-start;
            }''', [count, ads])
            page.wait_for_timeout(1500)
            page.locator('.cbd-camp-row').first.click()
            durations = []
            for i in range(samples):
                durations.append(page.evaluate('''i => new Promise(resolve=> {
                  const slot=Array.from(document.querySelectorAll('.cb-in-drawer .cb-slot')).find(s=>!s.hidden);
                  const x=slot.querySelector('[name$="_asset"]'), start=performance.now();
                  x.value='Changed '+i; x.dispatchEvent(new Event('input',{bubbles:true}));
                  const handlerMs=performance.now()-start;
                  requestAnimationFrame(()=>requestAnimationFrame(()=>resolve({handlerMs,twoFramesMs:performance.now()-start})));
                })''', i))
                page.wait_for_timeout(450)
            metrics = page.evaluate('''() => ({
              nodes:document.querySelectorAll('*').length,
              hourCells:document.querySelectorAll('.cb-sg-cell').length,
              slots:document.querySelectorAll('.cb-slot').length, longTasksMs:perfTasks
            })''')
            cdp = context.new_cdp_session(page)
            cdp.send('HeapProfiler.collectGarbage')
            retained_before = cdp.send('Memory.getDOMCounters')['nodes']
            switch_ms = page.evaluate('''() => {
              const slots=Array.from(document.querySelectorAll('.cb-slot')), start=performance.now();
              for(let i=0;i<30;i++) cbTree.open(cbKeep.slotId(slots[i%slots.length]));
              return performance.now()-start;
            }''')
            page.wait_for_timeout(500)
            cdp.send('HeapProfiler.collectGarbage')
            retained_after = cdp.send('Memory.getDOMCounters')['nodes']
            scroll_ms = page.evaluate('''() => new Promise(resolve=> {
              const rail=document.querySelector('#cbd-body'), start=performance.now(); let n=0;
              function step() {rail.scrollTop=n%2 ? 0 : rail.scrollHeight;
                if(++n===20) resolve(performance.now()-start); else requestAnimationFrame(step);}
              requestAnimationFrame(step);
            })''')
            copy_ms = page.evaluate('''() => {
              const slots=Array.from(document.querySelectorAll('.cb-slot')).slice(0,5), start=performance.now();
              slots.forEach(s=>{cbEditors.mount(s); cbDuplicateCampaign(s.querySelector('.cb-dup-slot-btn'));});
              cbKeep.save(); return performance.now()-start;
            }''')
            page.wait_for_timeout(600)
            page.reload()
            page.wait_for_function('n=>document.querySelectorAll(".cb-slot").length===n', arg=count+min(5,count))
            restore_ms = page.evaluate('performance.now()')
            metrics.update({'switch30Ms': switch_ms, 'retainedNodesBefore': retained_before,
                            'retainedNodesAfter': retained_after, 'scroll20FramesMs': scroll_ms,
                            'copy5AndSaveMs': copy_ms, 'reloadRestoreMs': restore_ms})
            result = {'browser': browser.version, 'campaigns': count, 'accounts': accounts,
                      'adsPerCampaign': ads, 'buildMs': build_ms, 'samples': durations, **metrics,
                      'pageErrors': errors}
            results.append(result)
            print(json.dumps(result), flush=True)
            context.close()
            if errors:
                raise RuntimeError(f'Invalid profile: {errors}')
        browser.close()
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--campaigns', nargs='+', type=int, default=[10, 50])
    parser.add_argument('--accounts', type=int, default=10)
    parser.add_argument('--samples', type=int, default=12)
    parser.add_argument('--ads-per-campaign', type=int, default=1)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if min(args.campaigns + [args.accounts, args.samples, args.ads_per_campaign]) < 1:
        parser.error('Counts must be positive')
    with tempfile.TemporaryDirectory(prefix='acl-builder-perf-') as config:
        os.environ['ACL_CONFIG_DIR'] = config
        os.environ['ACL_EVENT_LOG'] = '0'
        import conftest  # Existing test isolation, before application imports.
        results = run(args.campaigns, args.accounts, args.samples, args.ads_per_campaign)
        if args.output:
            args.output.write_text(json.dumps(results, indent=2), encoding='utf-8')
