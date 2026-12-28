"""No provider network. Two isolated browser contexts exercise the real Builder routes."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
import asyncio
import httpx
from playwright.sync_api import expect

from src.meta_campaign_agent import creative_finder, web_drive_library
from src.web import app as web, operational_auth, web_child
from src.web.drive_builder import CHUNK
from tests.test_acl3388_drive_uploads import PNG, setup

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_duplicate_buttons import _open_first, _slot, browser  # noqa: E402,F401
from test_builder_per_account import _render  # noqa: E402
from test_acl1774_builder_browser import _backend  # noqa: E402


@pytest.fixture
def shared(tmp_path, monkeypatch):
    provider, library, uploads, folder = setup(tmp_path)
    monkeypatch.setattr(web_drive_library, 'web_library', lambda: library)
    monkeypatch.setattr(web_drive_library, 'web_uploads', lambda: uploads)
    monkeypatch.setattr(web_child, 'is_web_child', lambda: True)
    actor = ['employee-a']
    def scope():
        if not actor[0]:
            raise operational_auth.Denied(403, 'Revoked')
        return {'actor': {'email': actor[0]}}
    monkeypatch.setattr(operational_auth, 'scope', scope)
    app = FastAPI()
    app.get('/api/creatives')(web.api_creatives)
    app.post('/api/drive-upload')(web.drive_upload)
    app.get('/creative-file')(web.creative_file)
    class Client:
        def request(self, method, path, **kwargs):
            # Synthetic gateway, one bound child per named employee.
            identity = actor[0] or 'employee-a'
            guarded = web_child.WebChildGuard(app, secret='synthetic', user=identity)
            kwargs['headers'] = {'x-acl-gateway': 'synthetic', 'x-acl-web-user': identity,
                                 **kwargs.get('headers', {})}
            async def run():
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=guarded), base_url="http://acl.test") as client:
                    return await client.request(method, path, **kwargs)
            with ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(asyncio.run, run()).result()

        def get(self, path, **kwargs):
            return self.request("GET", path, **kwargs)

        def post(self, path, **kwargs):
            return self.request("POST", path, **kwargs)

    yield Client(), actor, folder, provider


def headers(folder, size=len(PNG), offset=0, op='a', name='added.png'):
    body = dict(id=op * 32, folder=folder, name=name, size=size)
    return {'x-drive-intent': json.dumps(body).encode().hex(), 'x-drive-offset': str(offset)}


def test_cancel_expiry_reconnect_and_duplicate(shared, tmp_path):
    client, actor, folder, provider = shared
    assert client.get('/api/creatives', headers={'x-acl-web-user': 'other'}).status_code == 403
    catalog = client.get('/api/creatives')
    tag = {'if-none-match': catalog.headers['etag']}
    assert client.get('/api/creatives', headers=tag).status_code == 304
    url = '/api/drive-upload'
    block = PNG.ljust(CHUNK, b'x')
    start = headers(folder, CHUNK+1)
    end = headers(folder, CHUNK+1, CHUNK)
    assert client.post(url, headers=start, content=block).json()['state'] == 'pending'
    actor[0] = None
    assert client.get('/api/creatives', headers=tag).status_code == 403
    assert client.get('/creative-file', params={'path': 'drive:invalid'}).status_code == 403
    assert client.post(url, headers=end, content=b'y').status_code == 403
    actor[0] = 'employee-b'
    assert client.post(url, headers=end, content=b'y').status_code == 400
    actor[0] = 'employee-a'
    assert client.post(url, headers={**start, 'x-drive-cancel': '1'}).json()['state'] == 'cancelled'
    assert client.post(url, headers=end, content=b'y').status_code == 400
    assert not provider.creates
    for _ in range(2):
        assert client.post(url, headers=start, content=block).status_code == 200
        selection = client.post(url, headers=end, content=b'y').json()['selection']
    assert len(provider.creates) == 1
    assert client.get('/api/creatives', headers=tag).status_code == 200
    chosen = creative_finder.find_creative_file(tmp_path, selection, fresh=True)
    assert chosen.read_bytes() == block + b'y'


def test_invalid_and_concurrent_upload(shared):
    client, actor, folder, provider = shared
    url = '/api/drive-upload'
    for h, data in [(headers('a'), PNG), (headers(folder, name='../x.png'), PNG),
                    (headers(folder), b'x' * len(PNG)), (headers(folder), PNG[:-1])]:
        assert client.post(url, headers=h, content=data).status_code >= 400
    assert not provider.creates
    def send(op):
        return client.post(url, headers=headers(folder, op=op), content=PNG).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(send, 'ab')) == [200, 409]
    assert len(provider.creates) == 1


def test_two_browser_sessions_upload_and_catch_up(shared, browser):
    client, actor, folder, provider = shared
    html = _render({'Demo': [], 'Other': []})
    contexts = []
    errors = []
    observed = []

    def handle(route, employee):
        actor[0] = employee
        req = route.request
        path = req.url.split('acl.test')[-1]
        if req.resource_type == 'document':
            route.fulfill(content_type='text/html', body=html)
        elif path in ('/api/creatives', '/api/drive-upload'):
            r = client.request(req.method, path, headers=req.headers, content=req.post_data_buffer)
            if path == '/api/creatives' and employee == 'employee-b' and r.status_code == 200:
                observed.extend(row['filename'] for row in r.json()['files'])
            route.fulfill(status=r.status_code, body=r.content, headers=dict(r.headers))
        else:
            route.fulfill(json={'files': [], 'texts': [], 'rows': [], 'profiles': [], 'waiting': False})

    def open_page(employee):
        ctx = browser.new_context()
        contexts.append(ctx)
        page = ctx.new_page()
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.route('**/*', lambda route: handle(route, employee))
        page.goto('http://acl.test/')
        page.evaluate('cbDrawer.open()')
        _open_first(page, 'ad')
        _backend(page, 'api')
        expect(_slot(page).locator('.drive-open').first).to_be_visible()
        return page

    try:
        observer = open_page('employee-b')
        row = _slot(observer).locator('.cb-ad-row').first
        search = row.locator('.cb-creative-search')
        search.fill('A/image.png')
        expect(row.locator('.cb-creative-sel-wrap .cb-sel-opt[data-val]')).to_have_count(1)
        page = open_page('employee-a')
        _slot(page).locator('.drive-open').first.click()
        dialog = page.locator('.drive-dialog')
        dialog.locator('select').select_option(folder)
        dialog.locator('input[type=file]').set_input_files(
            {'name':'upload.png', 'mimeType':'image/png', 'buffer':PNG})
        dialog.get_by_role('button', name='Upload').click()
        expect(dialog.get_by_role('status')).to_contain_text('Uploaded')
        observer.bring_to_front()
        # Do not trigger the picker's manual refresh-on-miss path.
        for _ in range(100):
            if 'upload.png' in observed:
                break
            observer.wait_for_timeout(200)
        assert 'upload.png' in observed
        search.fill('A/upload.png')
        match = row.locator('.cb-creative-sel-wrap .cb-sel-opt[data-val]')
        expect(match).to_have_count(1, timeout=20000)
        match.dispatch_event('mousedown')
        assert row.locator("input[type=hidden][name$=_creative_file]").input_value().startswith('drive:')
        assert not errors
    finally:
        for context in contexts:
            context.close()


def test_feed_and_story_version_and_video(shared, tmp_path):
    client, actor, folder, provider = shared
    url = '/api/drive-upload'
    files = [('campaign_123_post.png', PNG), ('campaign_123_story.png', PNG),
             ('clip.mp4', b'\x00\x00\x00\x18ftypmp42' + b'x' * 90)]
    for op, (name, data) in zip('abc', files):
        response = client.post(url, headers=headers(folder, len(data), op=op, name=name), content=data)
        assert response.status_code == 200, response.text
        if op == 'a':
            original = response.json()['selection']
    rows = {r['filename']: r for r in client.get('/api/creatives').json()['files']}
    post, story, video = (rows[name] for name, _ in files)
    assert post['vertical_partner'] == story['selection']
    assert post['selection'] != original
    assert video['type'] == 'Video'
    for item, (_, data) in zip((post, story, video), files):
        chosen = creative_finder.find_creative_file(tmp_path, item['selection'], fresh=True)
        assert chosen.read_bytes() == data
    assert client.get('/creative-file', params={'path': post['selection']}).status_code == 200
    assert client.get('/creative-file', params={'path': original}).status_code == 404
