const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, '../src/web/templates/report.html'), 'utf8');
const buttonAt = html.indexOf("var btn = document.getElementById('acl-update-btn')");
const code = html.slice(html.lastIndexOf('(function', buttonAt), html.indexOf('</script>', buttonAt));
const flush = () => new Promise(resolve => setImmediate(resolve));

(async () => {
  const handlers = {}, intervals = [], alerts = [], confirms = [];
  let reloads = 0;
  const button = { hidden: true, disabled: false, dataset: {}, addEventListener: (e, f) => handlers[e] = f };
  let status = { available: true, supervised: true, channel: 'release', candidate: { version: '2026-09-20' }, fixed: [] };
  const context = {
    document: { getElementById: () => button },
    fetch: async url => ({ ok: true, json: async () => url.includes('/check') ? status :
      url === '/health' ? { app: 'ACL', ok: true, version: '2026-09-20' } : { ok: true } }),
    setInterval: f => intervals.push(f), setTimeout: () => {},
    alert: s => alerts.push(s), confirm: () => true,
    // ACL-141: окна страницы асинхронные; «да» на обновление, текст — как у alert.
    aclAlert: s => { alerts.push(s); return Promise.resolve(); },
    aclConfirm: s => { confirms.push(s); return Promise.resolve(true); },
    aclInlineError: (_a, s) => { if (s) alerts.push(s); },
    localStorage: { getItem: () => null, setItem: () => {} },
    location: { reload: () => reloads++ }, Date, window: {},
  };
  vm.runInNewContext(code, context);
  await flush(); await flush();
  // ACL-2668: проверка выпуска только по событиям — таймера нет.
  assert.equal(intervals.length, 0, 'no timed release check');
  assert.equal(typeof context.window.aclUpdateCheck, 'function');
  assert.equal(button.hidden, false);
  assert.equal(button.dataset.target, '2026-09-20');
  assert.equal(button.dataset.copyWarning, '', 'no warning for the own copy');
  assert.doesNotMatch(button.title, /This ACM is running from/);
  handlers.click();
  await flush(); await flush();
  assert.equal(reloads, 1, 'a fast restart is detected by version even if no failed health poll was observed');
  assert.doesNotMatch(confirms[0], /This ACM is running from/);

  // ACL-3145: запущенная копия из чужого профиля — предупреждение в подсказке и в окне.
  const running = String.raw`C:\Users\olduser\AppData\Local\Programs\ACL\versions\2026-09-03e\ACL.exe`;
  const own = String.raw`C:\Users\anna\AppData\Local\Programs\ACL`;
  assert.equal(running.split('\\').length, 10, 'the test paths keep their backslashes');
  button.disabled = false;
  status = { available: true, supervised: true, channel: 'release', candidate: { version: '2026-09-20' }, fixed: [],
    running_copy: { kind: 'other_profile', running: running, own_folder: own } };
  context.window.aclUpdateCheck();
  await flush(); await flush();
  const warning = 'This ACM is running from ' + running + ', another Windows profile. Your own copy is in ' + own
    + '. The update installs into your own copy and starts it, and your shortcuts will open it from now on.'
    + ' The other copy is not changed.';
  assert.equal(button.dataset.copyWarning, warning);
  assert.ok(button.title.startsWith(warning + '\n\n'), 'the tooltip starts with the warning');
  handlers.click();
  await flush(); await flush();
  assert.ok(confirms[1].startsWith(warning + '\n\n'), 'the Update dialog text starts with the warning');
  assert.ok(confirms[1].includes(running) && confirms[1].includes(own));

  button.disabled = false;
  const custom = String.raw`D:\tools\ACL.exe`;
  status = { ...status, running_copy: { kind: 'custom_location', running: custom, own_folder: own } };
  context.window.aclUpdateCheck();
  await flush(); await flush();
  // Закреплённый ярлык на копию вне Programs\ACL не переписывается — не обещаем этого.
  assert.equal(button.dataset.copyWarning, 'This ACM is running from ' + custom
    + ', outside your own install folder. Your own copy is in ' + own
    + '. The update installs into your own copy and starts it, and your Start Menu and desktop shortcuts'
    + ' will open it from now on. A taskbar pin to the other copy is not changed. The other copy is not changed.');

  for (const kind of ['own', 'unknown']) {
    status = { ...status, running_copy: { kind: kind, running: running, own_folder: own } };
    context.window.aclUpdateCheck();
    await flush(); await flush();
    assert.equal(button.dataset.copyWarning, '', 'no warning for ' + kind);
  }
  // Устаревшее предупреждение снимается проверкой без running_copy (B7).
  status = { ...status, running_copy: { kind: 'other_profile', running: running, own_folder: own } };
  context.window.aclUpdateCheck();
  await flush(); await flush();
  assert.notEqual(button.dataset.copyWarning, '');
  status = { available: true, supervised: true, channel: 'release', candidate: { version: '2026-09-20' }, fixed: [] };
  context.window.aclUpdateCheck();
  await flush(); await flush();
  assert.equal(button.dataset.copyWarning, '');
  assert.doesNotMatch(button.title, /This ACM is running from/);
  button.disabled = false;
  status = { available: false, supervised: true, last_attempt: {
    result: 'rollback_failed', finished_at: '2026-09-20T00:00:00Z', reason: 'previous executable is blocked' } };
  context.window.aclUpdateCheck();  // Refresh без перезагрузки страницы
  await flush(); await flush();
  assert.equal(button.hidden, true, 'an obsolete offer is hidden');
  assert.match(alerts[0], /could not fully restore/);

  // ACL-3145 N1: обновилось, но ярлык не переписан — сказать один раз; обычный «updated» молчит.
  status = { available: false, supervised: true, last_attempt: {
    result: 'updated', to: '2026-09-20', finished_at: '2026-09-20T01:00:00Z' } };
  context.window.aclUpdateCheck();
  await flush(); await flush();
  assert.equal(alerts.length, 1, 'a plain successful update shows nothing');
  status = { available: false, supervised: true, last_attempt: {
    result: 'updated', to: '2026-09-20', shortcuts: 'not_repointed', finished_at: '2026-09-20T02:00:00Z' } };
  context.window.aclUpdateCheck();
  await flush(); await flush();
  assert.equal(alerts.length, 2);
  assert.equal(alerts[1], 'ACM was updated to 2026-09-20, but a shortcut could not be changed. '
    + 'If a desktop or taskbar icon still opens the old version, unpin it and pin ACM again from the Start Menu.');
  console.log('release update UI behavior OK');
})().catch(error => { console.error(error); process.exitCode = 1; });
