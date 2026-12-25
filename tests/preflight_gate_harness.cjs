// Ворота Publish pre-flight audit (ACL-1819) на живом коде шаблона.
//
// Берутся настоящие cbPreflight (правила) и блок «серверные проверки» (cbPreflightRun,
// cbPreflightGate, предупреждения); дерево, сеть и кнопки — заглушки. Проверяется:
//  - клиентская ошибка блокирует Publish сразу и без единого запроса;
//  - при API серверные вердикты обновляются перед отправкой, и ошибка из них блокирует;
//  - ACL-2266: страница вердиктов не помнит — Publish всегда шлёт все выбранные кампании (нетронутые сервер
//    отдаёт из своего кэша), «Re-check all» шлёт force=1, обычная проверка — никогда;
//  - предупреждения не блокируют и попадают в окно подтверждения;
//  - при RPA запросов нет вовсе, ворота смотрят только клиентские ошибки;
//  - второе нажатие во время проверки её не дублирует.
const fs = require('fs'), vm = require('vm'), assert = require('assert'), path = require('path');
const html = fs.readFileSync(process.argv[2], 'utf8');
const tail = '\n})();';
function slice(from, to) {
  const i = html.indexOf(from);
  assert(i > 0, 'не найдено: ' + from);
  const j = html.indexOf(to, i);
  assert(j > i, 'не найден конец: ' + to);
  return html.slice(i, j);
}
const pstart = html.indexOf('window.cbPreflight = (function () {');
const preflight = html.slice(pstart, html.indexOf(tail, pstart) + tail.length);
const block = slice('/* ── ACL-1819: серверные проверки pre-flight audit', '/* ── ACL-1761: «Check plan (no writes)»');
const rules = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'src', 'fb_api', 'preflight_rules.json'), 'utf8'));

function world(backend, fetchReply) {
  const log = { fetched: [], bodies: [], opened: [], proceeded: 0, alerts: [] };
  const w = { CB_PREFLIGHT_RULES: rules, ACL_FB_BACKEND: backend, alert: (m) => log.alerts.push(m) };
  // ACL-141: страница говорит своим окном — та же запись.
  w.aclAlert = (m) => { log.alerts.push(m); return Promise.resolve(); };
  const sandbox = {
    window: w, Object, Array, JSON, RegExp, Number, String, parseInt, isFinite, Promise, Date,
    aclEscHtml: (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
    cbApiMode: () => backend === 'api',
    cbPlanFormData: (form, only) => ({ only: only ? only.length : 0, names: (only || []).map((x) => x._name),
      fields: {}, set(k, v) { this.fields[k] = v; } }),
    fetch: async (url, init) => {
      log.fetched.push(url); log.bodies.push(init && init.body);
      await new Promise((r) => setTimeout(r, 5));
      return { json: async () => (typeof fetchReply === 'function' ? fetchReply() : fetchReply) };
    },
    document: { querySelector: () => ({ disabled: false, title: '' }) },
    setTimeout,
    aclAlert: (m) => w.aclAlert(m),
  };
  w.window = w;
  vm.createContext(sandbox);
  vm.runInContext(preflight, sandbox);
  w.cbPfRev = (slot) => slot._rev;
  // Дерево: строки карточки считает настоящий cbPreflight из того, что лежит на форме.
  w.cbTree = {
    refreshEditor() {}, refreshAudit() {},
    open: (id) => log.opened.push(id),
    auditLines(slot) {
      const a = slot._form._pfAudit, name = slot._name, hit = a && a.byName[name];
      const opts = { backend, server: null, stale: false };
      // ACL-3042: тот же перенос hit -> opts, что у карточки (одна функция страницы, без копии здесь).
      if (backend === 'api' && hit) Object.assign(opts, w.cbPfHitOpts(hit, slot._rev));
      return w.cbPreflight.lines(slot._input, opts);
    },
  };
  vm.runInContext(slice('/* ACL-2118 begin */', '/* ACL-2118 end */'), sandbox);   // ACL-2118: группировка замечаний
  vm.runInContext(block, sandbox);
  return { w, log, sandbox };
}

function okInput() {
  return { destination: 'website', objective: 'leads', link: 'https://track.example.com/c?s=1', country: 'Mexico',
    budget: '20', age_min: 35, age_max: 35,
    ads: [{ name: 'a - t0', file: 'a.png', form_id: '', body: 'Body', headline: 'Head', cta: 'LEARN_MORE' }] };
}

function slotOf(form, name, input, id) {
  return {
    _form: form, _name: name, _input: input, _rev: 'r1', dataset: { cbdId: id, idx: '0' },
    closest: () => form,
    querySelector: (sel) => (sel === '.cb-name-hidden' ? { value: name } : null),
  };
}

function itemsFor(slots, form) { return [{ form: form, slots: slots }]; }

(async () => {
  // ACL-1990: настоящий ответ сервера проходит через Store и ворота Publish.
  if (process.argv[3] === '--reply') {
    const input = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));
    const { w, log } = world('api', input.reply);
    const form = {}, slots = input.names.map((name, i) => slotOf(form, name, okInput(), 's' + i));
    w.cbPreflightGate(itemsFor(slots, form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 80));
    process.stdout.write(JSON.stringify({proceeded: log.proceeded,
      lines: slots.map((slot) => w.cbTree.auditLines(slot))}));
    return;
  }
  // 1. Клиентская ошибка: не пускает, запросов нет, нужная кампания открыта.
  {
    const { w, log } = world('api', { results: [] });
    const form = {}, bad = okInput(); bad.link = '';
    const s = slotOf(form, 'C1', bad, 'cbs1');
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(log.proceeded, 0, 'клиентская ошибка пропустила Publish');
    assert.deepEqual(log.fetched, [], 'проверка кабинета пошла при ошибке, которую видно и так');
    assert.deepEqual(log.opened, ['cbs1']);
  }
  // 2. RPA: чистая кампания идёт, запросов нет; ошибка блокирует, запросов нет.
  {
    const { w, log } = world('rpa', {});
    const form = {};
    w.cbPreflightGate(itemsFor([slotOf(form, 'C1', okInput(), 'cbs1')], form), () => { log.proceeded += 1; });
    assert.equal(log.proceeded, 1, 'RPA: чистая кампания не пошла');
    const bad = okInput(); bad.ads[0].file = '';
    w.cbPreflightGate(itemsFor([slotOf(form, 'C2', bad, 'cbs2')], form), () => { log.proceeded += 1; });
    assert.equal(log.proceeded, 1, 'RPA: клиентская ошибка пропустила Publish');
    await new Promise((r) => setTimeout(r, 30));
    assert.deepEqual(log.fetched, [], 'RPA: ушёл запрос аккаунта');
  }
  // 3. API: устаревшее — проверка перед Publish; серверная ошибка блокирует.
  {
    const reply = { results: [{ campaign_name: 'C1', error: null, audit: [
      { rule: 'page_ok', status: 'error', detail: 'The page from the account map cannot advertise from this ad account.', ads: [] }] }] };
    const { w, log } = world('api', reply);
    const form = {};
    const s = slotOf(form, 'C1', okInput(), 'cbs1');
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 60));
    assert.deepEqual(log.fetched, ['/publish-plan'], 'перед Publish не обновились серверные проверки');
    assert.equal(log.proceeded, 0, 'серверная ошибка пропустила Publish');
    assert.deepEqual(log.opened, ['cbs1']);
    assert.equal(w.cbTree.auditLines(s).filter((x) => x.rule === 'page_ok')[0].status, 'error');
  }
  // 4. API: серверно чисто — идёт; свежее не запрашивается; правка делает устаревшим; предупреждения — в окно.
  {
    const reply = { results: [{ campaign_name: 'C1', error: null, audit: [
      { rule: 'media_vertical', status: 'warning', detail: 'Ad 1', ads: [1] },
      // ACL-3048: a dropped language is a warning row - it never blocks Publish
      { rule: 'language_resolves', status: 'warning', detail: "Ad set 'S1': removed language 'Klingon'", ads: [] },
      { rule: 'page_ok', status: 'ok', detail: '', ads: [] }] }] };
    const { w, log } = world('api', reply);
    const form = {}, inp = okInput(); inp.ads[0].headline = 'h'.repeat(50);
    const s = slotOf(form, 'C1', inp, 'cbs1');
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 60));
    assert.equal(log.proceeded, 1, 'только предупреждения: Publish не пошёл');
    const warn = w.cbPreflightWarnHtml();
    assert.ok(/Pre-flight warnings/.test(warn) && /Headline up to 40/.test(warn) && /Vertical file/.test(warn), warn);
    assert.ok(/Language found in Meta targeting/.test(warn), 'ACL-3048: the language warning is named: ' + warn);
    assert.equal(w.cbPreflightWarnHtml(), '', 'предупреждения читаются один раз');
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(log.fetched.length, 2, 'ACL-2266: Publish обязан спросить сервер (его кэш решает, читать ли Meta)');
    assert.equal(log.proceeded, 2);
    s._rev = 'r2';                                   // правка кампании
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 60));
    assert.equal(log.fetched.length, 3, 'после правки проверка не обновилась');
  }
  // 5. Второе нажатие во время проверки её не дублирует.
  {
    const { w, log } = world('api', { results: [{ campaign_name: 'C1', error: null, audit: [] }] });
    const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 80));
    assert.equal(log.fetched.length, 1, 'проверка продублирована');
    assert.equal(log.proceeded, 1, 'Publish ушёл дважды');
  }
  // 6. Сервер недоступен: кампания не проверена — ошибка плана блокирует, а не пропускает.
  {
    const { w, log } = world('api', { error: 'The server did not answer' });
    const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 60));
    assert.equal(log.proceeded, 0, 'не проверенная кампания ушла в Publish');
  }
  // 6b. ACL-1990: проверка не дошла до кампании (профиль занят, сеть, таймаут) — это
  //     «Could not check», а не ошибка кампании: Publish идёт, настоящая публикация
  //     сама упрётся в ту же причину и скажет о ней.
  {
    const { w, log } = world('api', { error: 'The profile is busy with another job', error_kind: 'not_checked', results: [] });
    const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 60));
    assert.equal(log.proceeded, 1, 'временный сбой проверки выключил Publish');
    const pl = w.cbTree.auditLines(s).find((x) => x.rule === 'plan_check');
    assert.equal(pl.status, 'unknown');
    assert.equal(pl.retry, true);
  }
  // 6c. Отказ кабинета (account_audit) по-прежнему блокирует.
  {
    const { w, log } = world('api', { error: 'Test: the ad account is not active', error_kind: 'account', results: [],
      account_audit: { rule: 'account_active', status: 'error', detail: 'not active', ads: [] } });
    const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 60));
    assert.equal(log.proceeded, 0, 'неактивный кабинет пропустил Publish');
  }
  // 6d. ACL-2273: a "not_checked" verdict that is already stored on the card (current revision) does not
  //     decide Publish: the gate asks the server again, a clean answer replaces the stale verdict, a repeated
  //     "could not check" still lets Publish go, and an account refusal still blocks.
  {
    const seed = (form) => { form._pfAudit = { byName: { C1: { audit: [], error: 'The profile is busy with another job',
      errorKind: 'not_checked', accountAudit: null, result: null, rev: 'r1', at: 1, cached: false } } }; };
    const run = async (reply) => {
      const { w, log } = world('api', reply);
      const form = {}; seed(form);
      const s = slotOf(form, 'C1', okInput(), 'cbs1');
      w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
      await new Promise((r) => setTimeout(r, 60));
      return { w, log, form, s };
    };
    let x = await run({ results: [{ campaign_name: 'C1', error: null, audit: [] }] });
    assert.deepEqual(x.log.fetched, ['/publish-plan'], 'a stored not_checked verdict was trusted without asking the server');
    assert.equal(x.log.proceeded, 1, 'a clean answer after a stored not_checked verdict did not let Publish go');
    assert.equal(x.form._pfAudit.byName.C1.errorKind, '', 'the stale not_checked verdict was kept');
    x = await run({ error: 'The profile is busy with another job', error_kind: 'not_checked', results: [] });
    assert.equal(x.log.fetched.length, 1);
    assert.equal(x.log.proceeded, 1, 'a repeated could-not-check blocked Publish');
    x = await run({ error: 'not active', error_kind: 'account', results: [],
      account_audit: { rule: 'account_active', status: 'error', detail: 'not active', ads: [] } });
    assert.equal(x.log.proceeded, 0, 'an account refusal after a stored not_checked verdict let Publish through');
  }
  // 6e. ACL-3042: метка «Meta plan check» всегда по последнему ответу. Отказ Meta (Graph-ошибка) —
  //     «Meta refused the plan» с кодом; после правки и новой проверки отказ ACL — «Plan check stopped»;
  //     правка без проверки — «Edited since the check». И в обратном порядке. Оба отказа блокируют Publish.
  {
    const META = { campaign_name: 'C1', error: 'Ad 1: boom', audit: [], refusal: { origin: 'meta', code: 100, subcode: 1885878 } };
    const ACL = { campaign_name: 'C1', error: 'Tracking link is empty', audit: [], refusal: { origin: 'acl', code: null, subcode: null } };
    const press = async (order) => {
      const replies = order.map((r) => ({ results: [r] }));
      const { w, log } = world('api', () => replies.shift());
      const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
      const plan = () => w.cbTree.auditLines(s).find((x) => x.rule === 'plan_check');
      const seen = [];
      for (const rev of ['r1', 'r2']) {
        s._rev = rev;
        w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
        await new Promise((r) => setTimeout(r, 60));
        seen.push(plan());
      }
      s._rev = 'r3';
      seen.push(plan());
      assert.equal(log.fetched.length, 2, 'каждая правка должна спросить сервер заново');
      assert.equal(log.proceeded, 0, 'отказ плана пропустил Publish');
      return seen;
    };
    let [a, b, c] = await press([META, ACL]);
    assert.equal(a.label, 'Meta refused the plan');
    assert.equal(a.detail, 'Ad 1: boom (code 100, subcode 1885878)');
    assert.equal(a.status, 'error');
    assert.equal(b.label, 'Plan check stopped', 'метка прошлого ответа осталась после нового');
    assert.equal(b.detail, 'Tracking link is empty');
    assert.equal(b.status, 'error');
    assert.equal(c.label, 'Edited since the check');
    [a, b, c] = await press([ACL, META]);
    assert.equal(a.label, 'Plan check stopped');
    assert.equal(b.label, 'Meta refused the plan', 'метка прошлого ответа осталась после нового');
    assert.equal(c.label, 'Edited since the check');
    // Ответ без поля refusal (старый сервер) после отказа Meta: прошлое происхождение не «залипает».
    const OLD = { campaign_name: 'C1', error: 'Tracking link is empty', audit: [] };
    [a, b] = await press([META, OLD]);
    assert.equal(b.label, 'Plan check stopped', 'refusal прошлого ответа перенёсся на ответ без поля');
    assert.equal(b.detail, 'Tracking link is empty');
    // Чистый ответ после отказа Meta: план принят, Publish снова идёт.
    {
      const replies = [{ results: [META] }, { results: [{ campaign_name: 'C1', error: null, audit: [] }] }];
      const { w, log } = world('api', () => replies.shift());
      const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
      w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
      await new Promise((r) => setTimeout(r, 60));
      s._rev = 'r2';
      w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
      await new Promise((r) => setTimeout(r, 60));
      assert.equal(w.cbTree.auditLines(s).find((x) => x.rule === 'plan_check').label, 'Meta accepted the plan');
      assert.equal(log.proceeded, 1, 'после отказа Meta чистый ответ не открыл Publish');
    }
    // Таблица правил не загрузилась: «Meta refused» без доказательства не пишем, кода тоже нет.
    {
      const { w } = world('api', {});
      w.CB_PREFLIGHT_RULES = { rules: [], consts: {} };
      assert.deepEqual(JSON.parse(JSON.stringify(w.cbPreflight.planRefusal({ origin: 'meta', code: 10, subcode: null }))),
        { label: 'Plan check stopped', suffix: '' });
      const pl = w.cbPreflight.lines(okInput(), { backend: 'api', server: [], planError: 'Ad 1: boom',
        planRefusal: { origin: 'meta', code: 10, subcode: null } }).find((x) => x.rule === 'plan_check');
      assert.equal(pl.label, 'Plan check stopped');
      assert.equal(pl.status, 'error');
    }
  }
  // 7. Одна из двух кампаний с ошибкой — не пускает обе (Publish all).
  {
    const { w, log } = world('rpa', {});
    const form = {}, bad = okInput(); bad.country = '';
    w.cbPreflightGate(itemsFor([slotOf(form, 'A', okInput(), 'a'), slotOf(form, 'B', bad, 'b')], form),
      () => { log.proceeded += 1; });
    assert.equal(log.proceeded, 0);
    assert.deepEqual(log.opened, ['b']);
  }
  // 8. Ворота закрыты наглухо: нет дерева, нет таблицы правил или аудит падает — Publish не идёт.
  {
    const MSG = 'Pre-flight audit unavailable — reload the page';
    for (const backend of ['api', 'rpa']) {
      let x = world(backend, {});
      const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
      delete x.w.cbTree;
      x.w.cbPreflightGate(itemsFor([s], form), () => { x.log.proceeded += 1; });
      assert.equal(x.log.proceeded, 0, backend + ': без дерева Publish прошёл');
      assert.deepEqual(x.log.alerts, [MSG]);
      assert.equal(x.w.CB_PF_GATE.blocked, true);
      assert.equal(x.w.CB_PF_GATE.reason, MSG);

      x = world(backend, {});
      x.w.cbPreflight = undefined;
      x.w.cbPreflightGate(itemsFor([slotOf(form, 'C1', okInput(), 'cbs1')], form), () => { x.log.proceeded += 1; });
      assert.equal(x.log.proceeded, 0, backend + ': без правил Publish прошёл');
      assert.deepEqual(x.log.alerts, [MSG]);

      x = world(backend, {});
      x.w.CB_PREFLIGHT_RULES = { rules: [], consts: {} };
      x.w.cbPreflightGate(itemsFor([slotOf(form, 'C1', okInput(), 'cbs1')], form), () => { x.log.proceeded += 1; });
      assert.equal(x.log.proceeded, 0, backend + ': с пустой таблицей Publish прошёл');
      assert.deepEqual(x.log.alerts, [MSG]);

      x = world(backend, {});
      x.w.cbTree.auditLines = () => { throw new Error('boom'); };
      x.w.cbPreflightGate(itemsFor([slotOf(form, 'C1', okInput(), 'cbs1')], form), () => { x.log.proceeded += 1; });
      assert.equal(x.log.proceeded, 0, backend + ': при сбое аудита Publish прошёл');
      assert.deepEqual(x.log.alerts, [MSG]);
    }
  }

  // 9. ACL-2003: одинаковые проверки одной формы, пока идёт первая, делят один запрос.
  {
    const reply = { results: [{ campaign_name: 'C1', error: null, audit: [] }] };
    const { w, log } = world('api', reply);
    const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
    const a = w.cbPreflightRun(form, [s]);      // кнопка Check plan
    const b = w.cbPreflightRun(form, [s]);      // карточка аудита
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });   // Publish all
    const [ra, rb] = await Promise.all([a, b]);
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(log.fetched.length, 1, 'одинаковые проверки ушли на сервер несколько раз: ' + log.fetched.length);
    assert.equal(ra, rb, 'второй вызов получил не тот же ответ');
    assert.equal(log.proceeded, 1, 'Publish all не дождался общей проверки');
    assert.equal(form._pfFlight, null, 'запись о идущей проверке не снята');
  }
  // 10. Другой набор кампаний ждёт идущую проверку и уходит следом ЦЕЛИКОМ (нетронутые сервер отдаёт из кэша).
  {
    const reply = { results: [{ campaign_name: 'C1', error: null, audit: [] }, { campaign_name: 'C2', error: null, audit: [] }] };
    const { w, log } = world('api', reply);
    const form = {}, s1 = slotOf(form, 'C1', okInput(), 'cbs1'), s2 = slotOf(form, 'C2', okInput(), 'cbs2');
    const a = w.cbPreflightRun(form, [s1]);
    const b = w.cbPreflightRun(form, [s1, s2]);
    await Promise.all([a, b]);
    assert.equal(log.fetched.length, 2, 'ожидалось два запроса: C1, затем весь набор');
    assert.deepEqual(log.bodies[0].names, ['C1']);
    assert.deepEqual(log.bodies[1].names, ['C1', 'C2'], 'второй запрос обязан нести весь набор: решает сервер');
  }
  // 11. ACL-2266: 10-минутной памяти страницы больше нет; время проверки — серверное.
  {
    const reply = { results: [{ campaign_name: 'C1', error: null, audit: [], cached: true, checked_at: '2026-11-02T14:32:05+00:00' }] };
    const { w, log } = world('api', reply);
    const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
    for (const gone of ['cbPfReusable', 'cbPfStoredData', 'cbPfAgo', 'CB_PF_FRESH_MS']) {
      assert.equal(w[gone], undefined, gone + ' должен быть удалён (единственный кэш — на сервере)');
    }
    await w.cbPreflightRun(form, [s]);
    const hit = form._pfAudit.byName.C1;
    assert.equal(hit.at, Date.parse('2026-11-02T14:32:05+00:00'), 'время проверки должно быть серверным');
    assert.equal(hit.cached, true);
    assert.ok(/^\d\d:\d\d$/.test(w.cbPfTime(hit.at)));
    for (let k = 0; k < 2; k += 1) {
      w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
      await new Promise((r) => setTimeout(r, 30));
    }
    assert.equal(log.fetched.length, 3, 'Publish all обязан спрашивать сервер каждый раз');
    assert.deepEqual(log.bodies[2].names, ['C1']);
  }
  // 12. Сбой проверки («Could not check») запоминается как сбой, а не как вердикт.
  {
    const { w } = world('api', { error: 'busy', error_kind: 'not_checked', results: [] });
    const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
    await w.cbPreflightRun(form, [s]);
    assert.equal(form._pfAudit.byName.C1.errorKind, 'not_checked');
  }
  // 13. ACL-2266: «Re-check all» шлёт force=1, обычная проверка и Publish — никогда; force не сливается с обычной.
  {
    const reply = { results: [{ campaign_name: 'C1', error: null, audit: [] }] };
    const { w, log } = world('api', reply);
    const form = {}, s = slotOf(form, 'C1', okInput(), 'cbs1');
    await w.cbPreflightRun(form, [s]);
    assert.equal(log.bodies[0].fields.force, undefined, 'обычная проверка послала force');
    w.cbPreflightGate(itemsFor([s], form), () => { log.proceeded += 1; });
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(log.bodies[1].fields.force, undefined, 'Publish послал force');
    await w.cbPreflightRun(form, [s], { force: true });
    assert.equal(log.bodies[2].fields.force, '1', 'Re-check all не послал force=1');
    const x = w.cbPreflightRun(form, [s]);
    const y = w.cbPreflightRun(form, [s], { force: true });
    await Promise.all([x, y]);
    assert.equal(log.fetched.length, 5, 'force-запрос слился с обычным');
    assert.equal(log.bodies[3].fields.force, undefined);
    assert.equal(log.bodies[4].fields.force, '1');
  }
  // 14. ACL-2266: после перезагрузки страница один раз спрашивает /publish-plan/cached и ставит значки только
  //     там, где сервер вернул вердикт; уже известное на форме не затирается.
  {
    const reply = { results: [{ campaign_name: 'C1', error: null, audit: [], cached: true, checked_at: '2026-11-02T14:32:05+00:00' }] };
    const { w, log } = world('api', reply);
    const form = { querySelectorAll: () => form._slots };
    const s1 = slotOf(form, 'C1', okInput(), 'cbs1'), s2 = slotOf(form, 'C2', okInput(), 'cbs2');
    form._slots = [s1, s2];
    await w.cbPfRestore(form);
    assert.deepEqual(log.fetched, ['/publish-plan/cached']);
    assert.ok(form._pfAudit.byName.C1 && form._pfAudit.byName.C1.cached === true, 'вердикт не восстановлен');
    assert.equal(form._pfAudit.byName.C2, undefined, 'для кампании без вердикта появилась запись');
    await w.cbPfRestore(form);
    assert.equal(log.fetched.length, 1, 'восстановление ушло в сеть второй раз');
  }
  process.stdout.write('ok');
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
