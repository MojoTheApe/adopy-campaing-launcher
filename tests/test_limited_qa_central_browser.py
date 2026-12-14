"""Browser regression: central provisioning preserves the selected buyer and pending form."""
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import sync_playwright


def test_central_sync_updates_controls_without_losing_drafts_or_double_sending():
    root = Path(__file__).resolve().parents[1]
    env=Environment(loader=FileSystemLoader(root/'src/web/templates'))
    html=env.get_template('limited_qa.html').render(integration={'enabled':False,'environment':'','reason':'Not configured'})
    state={'enabled':False,'environment':'prod','reason':'Not configured'}
    with sync_playwright() as p:
     if not Path(p.chromium.executable_path).exists():
      pytest.skip("Chromium is not installed; run playwright install chromium for this browser regression")
     browser=p.chromium.launch(headless=True)
     page=browser.new_page()
     failures=[]
     pending=[]
     page.on('pageerror', lambda e:failures.append(str(e)))
     def route(r):
      path=urlsplit(r.request.url).path
      if path=='/limited-qa': return r.fulfill(body=html,content_type='text/html')
      if path.startswith('/static/'):
       f=root/'src/web'/path.lstrip('/')
       return r.fulfill(body=f.read_bytes(),content_type='application/javascript' if f.suffix=='.js' else 'image/svg+xml')
      if path=='/api/user-accounts/sync': body={'ok':True,'status':'not_modified','changed':False,'limited_qa':state}
      elif path=='/api/buyers': body={'buyers':['Example Buyer','Other Buyer'],'selected':'Example Buyer'}
      elif path=='/api/keitaro/managers': body={'managers':[]}
      elif path=='/api/limited-qa/requests':
       if r.request.method=='POST':
        pending.append(r); return
       body={'requests':[]}
      else: return r.fulfill(status=404,body='{}')
      r.fulfill(json=body)
     page.route('**/*',route)
     page.goto('https://acm.test/limited-qa')
     page.wait_for_function('window.aclLimitedQaState !== undefined')
     assert page.locator('#submit-request').is_disabled()
     page.locator('#lp-urls').fill('https://source.example/test')
     page.locator('#target-domain').fill('draft.example')
     state.update(enabled=True,reason='')
     page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
     page.wait_for_function("!document.querySelector('#submit-request').disabled")
     assert page.locator('#target-domain').input_value()=='draft.example'
     assert page.locator('#lp-urls').input_value()=='https://source.example/test'
     page.locator('#campaign-manager').select_option('Other Buyer')
     state.update(enabled=False,reason='Central setup disabled')
     page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
     page.wait_for_function("document.querySelector('#submit-request').disabled")
     assert page.locator('#lqa-setup-notice').inner_text()=='Central setup disabled'
     state.update(enabled=True,reason='')
     page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
     page.wait_for_function("!document.querySelector('#submit-request').disabled")
     assert page.locator('#target-domain').input_value()=='draft.example'
     assert page.locator('#campaign-manager').input_value()=='Other Buyer'
     page.locator('#country').fill('Mexico')
     page.locator('#submit-request').click()
     page.wait_for_timeout(100)
     assert len(pending)==1
     state.update(enabled=False,reason='disabled')
     page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
     page.wait_for_function("window.aclLimitedQaState.enabled === false")
     state.update(enabled=True,reason='')
     page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
     page.wait_for_function("window.aclLimitedQaState.enabled === true")
     assert page.locator('#submit-request').is_disabled()
     page.evaluate("document.querySelector('#limited-qa-form').dispatchEvent(new Event('submit', {cancelable:true}))")
     page.wait_for_timeout(100)
     assert len(pending)==1
     pending[0].fulfill(json={'request_id':'test-id','status':'accepted'})
     page.wait_for_function("!document.querySelector('#submit-request').disabled")
     assert not failures,failures
     browser.close()
    print('PASS: standalone first adoption, disable/re-enable, 304 sync, preserved draft fields; no browser errors')
