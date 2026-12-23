// Pre-flight audit (ACL-1819): клиентские правила страницы на живом коде шаблона.
//
// Режимы:
//   node preflight_harness.cjs <template> --evaluate <fixtures.json>
//       -> {имя: [вердикты cbPreflight.evaluate]}  (сверяется с evaluate_client на Python)
//   node preflight_harness.cjs <template> --lines <cases.json>
//       -> {имя: {lines, count, blocks}}  (карточка: клиент + серверные вердикты)
//   node preflight_harness.cjs <template> --topics <cases.json>
//       -> {имя: [{id, label, status, rules}]}  (разделы карточки, ACL-1990)
//   node preflight_harness.cjs <template> --moved <nows.json>
//       -> {moved: [cbPreflight.movedStartWall(now)]}  (ACL-3044, сверяется с moved_start_wall)
//   node preflight_harness.cjs <template> --fbquery <links.json>
//       -> {links: [[fbQuery, hasFbMacros, isKeitaroLink]]}  (ACL-3124, сверяется с src/keitaro/fb_query.py)
// Таблица правил — тот же JSON, что уходит на страницу (src/fb_api/preflight_rules.json).
const fs = require('fs'), vm = require('vm'), assert = require('assert'), path = require('path');
const html = fs.readFileSync(process.argv[2], 'utf8');
const start = html.indexOf('window.cbPreflight = (function () {');
assert(start > 0, 'window.cbPreflight не найден в шаблоне');
const tail = '\n})();';
const code = html.slice(start, html.indexOf(tail, start) + tail.length);
const rules = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'src', 'fb_api', 'preflight_rules.json'), 'utf8'));
const sandbox = { window: { CB_PREFLIGHT_RULES: rules }, Object, Array, JSON, RegExp, Number, String, parseInt, isFinite,
  Math, Date };
vm.runInNewContext(code, sandbox);
const P = sandbox.window.cbPreflight;

const mode = process.argv[3];
const data = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));
const out = {};
if (mode === '--evaluate') {
  Object.keys(data).forEach((k) => { out[k] = P.evaluate(data[k]); });
} else if (mode === '--drawer') {
  const cut = (from, to) => {
    const a = html.indexOf(from), b = html.indexOf(to, a);
    assert(a >= 0 && b > a);
    return html.slice(a, b);
  };
  sandbox.document = { createElement: () => ({}) };
  sandbox.cbMarkFields = sandbox.cbDrawerRefreshIndicators = () => {};
  vm.runInNewContext(cut('window.CB_LINK_NOT_BLOCKING =', 'window.cbPublishAll = function') +
    cut('function cbDrawerClearFields(', 'function cbDrawerCheck('), sandbox);
  for (const [key, row] of Object.entries(data)) {
    const slot = { querySelector: () => ({ value: row['Campaign Name'] }), appendChild() {} };
    const publish = {};
    const form = { querySelectorAll: s => s === '.cb-slot' ? [slot] : [],
      querySelector: () => publish, classList: { contains: () => true } };
    sandbox.cbDrawerApplyPlan(form, [row]);
    out[key] = { state: slot._drawerResult.state, disabled: publish.disabled };
  }
} else if (mode === '--lines') {
  Object.keys(data).forEach((k) => {
    const c = data[k];
    const lines = P.lines(c.input, c.opts || {});
    out[k] = { lines, count: P.count(lines), blocks: P.blocks(lines) };
  });
} else if (mode === '--topics') {
  // ACL-1990: разделы карточки из тех же строк.
  Object.keys(data).forEach((k) => {
    const c = data[k];
    out[k] = P.topics(P.lines(c.input, c.opts || {})).map((t) => ({ id: t.id, label: t.label, status: t.status,
      rules: t.lines.map((x) => x.rule) }));
  });
} else if (mode === '--moved') {
  // ACL-3044: the predicted moved start ("about HH:MM") for each wall clock `now`.
  out.moved = data.map((now) => P.movedStartWall(now));
} else if (mode === '--fbquery') {
  // ACL-3124: the page's copy of fb_query.with_fb_query / has_fb_macros / is_keitaro_link.
  out.links = data.map((x) => [P.fbQuery(x), P.hasFbMacros(x), P.isKeitaroLink(x)]);
} else if (mode === '--names') {
  out.names = data.map((x) => P.adName(x[0], x[1]));
} else if (mode === '--typed-names') {
  // ACL-3080: Text name режима Type ([name, bodies, headlines]).
  out.names = data.map((x) => P.typedName(x[0], x[1], x[2]));
} else {
  throw new Error('режим: --drawer | --evaluate | --lines | --topics | --names | --moved | --typed-names | --fbquery');
}
process.stdout.write(JSON.stringify(out));
