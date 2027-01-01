// ACL-3623: landing search over the direct JCloudFront API. The upstream is fake; expected answers come from the MCP reference.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import worker from "../src/index.js";
import { JCloudApi, apiConfig } from "../src/jcloud_api.js";
import { pruneJCloud, searchLandings, findStocks } from "../src/jcloud_search.js";
import { parseJson } from "../src/jcloud_records.js";
import { makeUserKey } from "../src/users.js";
import { FakeD1 } from "./fake-d1.js";

const REFERENCE = JSON.parse(readFileSync(new URL("./jcloud-mcp-reference.json", import.meta.url), "utf8"));
const MIGRATIONS = new URL("../migrations/", import.meta.url);
const GROUPED = { page: 1, page_size: 20, group_by: "configuration" };
const body = { tool: "search_landing_catalog", args: { query: "i_1_sa", kind: "variant", ...GROUPED } };
let run = 0;

/** A Hub with an empty database and its own service login, so that tests do not share a cached token. */
function hub(extra = {}) {
  const db = new FakeD1().applyMigrations(MIGRATIONS);
  db.raw.prepare("INSERT INTO users (email, created_at, disabled) VALUES (?, 't', 0), (?, 't', 0), (?, 't', 1)")
    .run("employee@example.org", "second@example.org", "disabled@example.org");
  return { USER_KEY_SECRET: "fixture", JCLOUD_API_ENABLED: "1", JCLOUD_API_LOGIN: `service-login-${++run}`,
    JCLOUD_API_PASSWORD: "server-only-password", DB: db, ...extra };
}

const api = (env, person = "employee@example.org") => new JCloudApi(apiConfig(env), env.DB, person);

async function search(env, payload, email = "employee@example.org") {
  const { key } = await makeUserKey(env, email, Math.floor(Date.now() / 1000));
  return worker.fetch(new Request("https://hub.example/v1/jcloud/search", { method: "POST",
    headers: { authorization: "Bearer " + key }, body: JSON.stringify(payload) }), env);
}

const rowId = (text) => Number(/^\{"id":(\d+)/.exec(text)[1]);
const landing = (id, path, extra = {}) => JSON.stringify({ id, title: `t${id}`, funnel_url: `https://a.example/${path}`,
  funnel_template: "Layout", language: { iso1: "en" }, funnel_atts: ["form"], content: { private: "private override" },
  stock_id_list: [1], funnels_status: { name: "Active" }, ...extra });

/** A fake JCloudFront. `rows` are JSON texts; `hook(url, init)` may answer instead of it. */
function upstream(t, { rows = [], moved = {}, gone = [], stocks = "[]", domains = [], loose = false, hook = () => null }) {
  const state = { rows, urls: [], logins: 0, running: 0, peak: 0, token: "server-only-token-1" };
  const text = (s, status = 200, headers = {}) => new Response(s, { status, headers });
  t.mock.method(globalThis, "fetch", async (input, init) => {
    const url = new URL(input);
    assert.equal(url.origin, "https://api.jcloudfront.com");
    assert.equal(init.redirect, "manual");
    assert.equal(init.headers["user-agent"], "acl-hub");
    assert.ok(init.signal instanceof AbortSignal);
    state.urls.push(url.pathname + url.search);
    state.peak = Math.max(state.peak, ++state.running);
    try {
      await new Promise((r) => setImmediate(r));
      const special = await hook(url, init);
      if (special) return special;
      if (url.pathname === "/oauth/v2/token") {
        state.logins++;
        assert.equal(init.method, "POST");
        assert.equal(JSON.parse(init.body).grant_type, "password");
        return text(JSON.stringify({ access_token: state.token }));
      }
      assert.equal(init.method, undefined);
      if (init.headers.authorization !== "Bearer " + state.token) return text("{}", 401);
      const resource = url.pathname.replace("/api/v1/funnels/", ""), q = url.searchParams;
      if (resource === "stocks") return text(`{"data":${stocks}}`);
      if (resource === "domains") return text(JSON.stringify({ data: domains }));
      if (resource !== "funnels") {
        const id = Number(resource.split("/")[1]);
        if (gone.includes(id)) return text("{}", 404);
        const row = moved[id] ?? state.rows.find((r) => rowId(r) === id);
        return text(`{"data":[${row ?? ""}]}`);
      }
      const like = (value, part) => value.toLowerCase().includes(part.toLowerCase());
      const list = state.rows.map((raw) => ({ raw, row: JSON.parse(raw) })).filter(({ row }) =>
        (!q.has("funnel_uri") || like(row.funnel_url, q.get("funnel_uri")))
        && (!q.has("funnel_template") || row.funnel_template.slice(0, 2).toLowerCase() === q.get("funnel_template").slice(0, 2).toLowerCase())
        && (loose || !q.has("stock_ids[]") || row.stock_id_list.some((s) => String(s) === q.get("stock_ids[]")))
        && (!q.has("domain_ids[]") || row.funnel_url.includes("host-only"))).sort((a, b) => b.row.id - a.row.id);
      assert.equal(q.get("size"), "50");
      const from = (Number(q.get("page")) - 1) * 50;
      return text(`{"data":[${list.slice(from, from + 50).map((r) => r.raw)}],"pagination":{"total":${list.length}}}`);
    } finally { state.running--; }
  });
  return state;
}

/** Repeats a search until it is no longer pending, as the ACM client does. */
async function finish(env, args, onStep = () => {}) {
  for (let i = 0; i < 100; i++) {
    const out = await searchLandings(env.DB, api(env), args);
    onStep(out);
    if (out.state !== "pending") return out;
  }
  assert.fail("the search did not finish");
}
const code = (out) => [out.ok, out.error?.code, out.error?.retry_after_seconds];

// ── parity with the MCP reference ──

test("searches match the MCP reference, with an empty and with a warm cache", async (t) => {
  upstream(t, REFERENCE);
  const warm = hub();
  for (const [args, expected] of REFERENCE.searches) {
    for (const env of [hub(), warm]) {
      const { snapshot_id: id, catalog_as_of: asOf, ...actual } = await finish(env, args);
      assert.deepEqual(actual, expected, JSON.stringify(args));
      if (actual.ok) { assert.match(id, /^[a-f0-9]{32}$/); assert.ok(Date.parse(asOf)); }
    }
  }
});

test("stock searches match the MCP reference", async (t) => {
  upstream(t, REFERENCE);
  for (const [query, expected] of REFERENCE.stockSearches) {
    assert.deepEqual(await findStocks(api(hub()), query), expected, query);
  }
});

// ── Hub contract ──

test("reject disabled employees, arbitrary tools, oversized pages and unknown arguments", async (t) => {
  const state = upstream(t, {});
  const env = hub();
  assert.equal((await search(env, body, "disabled@example.org")).status, 401);
  assert.equal((await search(env, { ...body, tool: "write" })).status, 400);
  for (const extra of [{ page_size: 90 }, { url: "evil" }, { stock_ids: [-1] }])
    assert.equal((await search(env, { ...body, args: { ...body.args, ...extra } })).status, 400);
  assert.equal((await worker.fetch(new Request("https://hub.example/v1/jcloud/search", { method: "POST" }), env)).status, 401);
  assert.equal((await search(env, { padding: "a".repeat(8193) })).status, 413);
  assert.equal(state.urls.length, 0);
});

test("inactive or unsafe configuration makes no upstream request; MCP settings are ignored", async (t) => {
  const state = upstream(t, {});
  for (const config of [{ JCLOUD_API_ENABLED: "0" }, { JCLOUD_API_PASSWORD: " " }, { JCLOUD_API_LOGIN: "" },
    { JCLOUD_API_PASSWORD: "seven77" }, { JCLOUD_API_CLIENT_SECRET: "seven77" },
    { JCLOUD_API_ORIGIN: "http://api.example" }, { JCLOUD_API_ORIGIN: "https://api.example/?key=abc" },
    { JCLOUD_API_ENABLED: "", JCLOUD_MCP_ENABLED: "1", JCLOUD_MCP_URL: "https://catalog.example/mcp", JCLOUD_MCP_TOKEN: "x" }]) {
    const response = await search(hub(config), body);
    assert.equal(response.status, 503);
    assert.deepEqual(await response.json(), { error: "unconfigured" });
    assert.equal(response.headers.get("cache-control"), "no-store");
  }
  assert.equal(state.urls.length, 0);
});

test("the route projects groups and stocks; content and credentials stay in the Hub", async (t) => {
  const env = hub();
  upstream(t, { rows: [landing(7, "x_i_1_sa"), landing(6, "i_1_sa_y")], stocks: '[{"id":7,"name":"abc","extra":"private"}]' });
  const response = await search(env, body);
  assert.equal(response.status, 200);
  const out = await response.json();
  assert.deepEqual([out.state, out.total, out.matching_landings, out.has_more, out.complete], ["ready", 1, 2, false, true]);
  const [{ representative, count, configuration }] = out.items;
  assert.deepEqual([representative.id, representative.url, count, Object.keys(configuration)],
    [7, "https://a.example/x_i_1_sa", 2, ["id"]]);
  assert.equal("stock_ids" in representative, false);
  assert.deepEqual(await (await search(env, { tool: "find_stocks", args: { query: "abc" } })).json(),
    { ok: true, matches: 1, stocks: [{ id: 7, name: "abc" }] });
  const stored = ["jcloud_catalogs", "jcloud_catalog_pages", "jcloud_cards"]
    .map((table) => JSON.stringify(env.DB.raw.prepare(`SELECT * FROM ${table}`).all())).join();
  assert.match(stored, /x_i_1_sa/);
  for (const secret of ["private override", "server-only", env.JCLOUD_API_LOGIN]) {
    assert.ok(!stored.includes(secret) && !JSON.stringify(out).includes(secret));
  }
});

test("an answer that would contain a credential is refused", async (t) => {
  for (const title of ["server-only-password", "server-only-token-1"]) {
    upstream(t, { rows: [landing(7, "i_1_sa", { title })] });
    const response = await search(hub(), body);
    assert.equal(response.status, 502);
    assert.deepEqual(await response.json(), { error: "upstream" });
  }
});

// ── upstream access ──

test("an expired token is renewed once; a rejected login is reported without details", async (t) => {
  const env = hub(), logged = [];
  t.mock.method(console, "error", (...a) => logged.push(a.join(" ")));
  const state = upstream(t, { rows: [landing(7, "i_1_sa")] });
  assert.equal((await finish(env, body.args)).total, 1);
  state.token = "server-only-token-2";
  assert.equal((await finish(env, { ...body.args, query: "i_1_s" })).state, "ready");
  assert.equal(state.logins, 2);
  upstream(t, { hook: () => new Response('{"error":"invalid_grant server-only-password"}', { status: 400 }) });
  assert.deepEqual(code(await finish(hub(), body.args)), [false, "upstream_error", 30]);
  assert.deepEqual(logged, ["jcloud: service login failed (HTTP 400)"]);
  const env2 = hub();
  const refused = upstream(t, { hook: () => new Response("{}", { status: 401 }) });
  for (let i = 0; i < 3; i++) assert.deepEqual(await findStocks(api(env2), "abc"), { ok: false, error: {} });
  assert.equal(refused.urls.length, 1);   // a wrong password is not sent again at once
});

test("a token that is always rejected does not loop", async (t) => {
  const state = upstream(t, { hook: (url) => (url.pathname.startsWith("/oauth") ? null : new Response("{}", { status: 401 })) });
  assert.deepEqual(code(await finish(hub(), body.args)), [false, "upstream_error", 30]);
  assert.equal(state.urls.length, 4);
});

test("429, redirects, timeouts and malformed answers are errors with a pause, cached for that pause", async (t) => {
  const answers = [[() => new Response("", { status: 429, headers: { "retry-after": "90" } }), 90],
    [() => new Response("", { status: 429 }), 30],
    [() => new Response(null, { status: 302, headers: { location: "https://evil.example" } }), 30],
    [() => { throw new DOMException("private detail", "TimeoutError"); }, 30], [() => new Response("<html>"), 30],
    [() => new Response("[]"), 30], [() => new Response(`"${"a".repeat(1048577)}"`), 30]];
  for (const [answer, pause] of answers) {
    const env = hub();
    const state = upstream(t, { hook: (url) => (url.pathname.startsWith("/oauth") ? null : answer()) });
    assert.deepEqual(code(await finish(env, body.args)), [false, "upstream_error", pause]);
    const calls = state.urls.length;
    const again = await finish(env, body.args);
    assert.deepEqual(code(again), [false, "upstream_error", pause]);
    assert.equal(state.urls.length, calls);
    // Only a 429 is a pause (ACL-3655): other failures carry a default wait, not one to show.
    assert.equal(again.error.paused, answers.findIndex(([a]) => a === answer) < 2 ? true : undefined);
  }
});

test("a request that runs out of time answers 504", async (t) => {
  let now = Date.now();
  const start = now;
  t.mock.method(Date, "now", () => now);
  const env = hub();
  upstream(t, { hook: (url) => { if (url.pathname.startsWith("/oauth")) now = start + 22001; return null; } });
  const response = await search(env, body);
  assert.equal(response.status, 504);
  assert.deepEqual(await response.json(), { error: "timeout" });
});

// ── limits of the shared service account (ACL-3640) ──

test("after a 429 on any call nobody calls JCloudFront until the pause ends; cached answers are served", async (t) => {
  t.mock.method(console, "error", () => {});
  let now = Date.now();
  t.mock.method(Date, "now", () => now);
  const rows = [landing(7, "i_1_sa"), landing(8, "zz_top_1")];
  const stocks = { tool: "find_stocks", args: { query: "abc" } };
  const source = { tool: body.tool, args: { source_landing_id: 8, ...GROUPED } };
  const other = { ...body, args: { ...body.args, query: "zz_top_1" } };
  // Where the 429 happens, and the request that meets it.
  for (const [path, first] of [["/stocks", stocks], ["/funnels/8", source], ["/funnels/funnels", other], ["/oauth/v2/token", stocks]]) {
    const env = hub();
    let limited = false;
    const state = upstream(t, { rows, stocks: '[{"id":7,"name":"abc"}]', hook: (url) =>
      (limited && url.pathname.endsWith(path) ? new Response("", { status: 429, headers: { "retry-after": "90" } }) : null) });
    assert.equal((await (await search(env, body)).json()).state, "ready");
    limited = true;
    if (path.startsWith("/oauth")) env.JCLOUD_API_LOGIN += "-new";   // no token yet
    const error = (seconds) => ({ ok: false, error: { code: "upstream_error", retry_after_seconds: seconds, paused: true } });
    assert.deepEqual(await (await search(env, first)).json(), error(90), path);
    limited = false;
    const calls = state.urls.length;
    now += 60_000;
    for (const payload of [stocks, source, other]) {
      assert.deepEqual(await (await search(env, payload, "second@example.org")).json(), error(30), path);
    }
    assert.equal((await (await search(env, body, "second@example.org")).json()).state, "ready");
    assert.equal(state.urls.length, calls, path);
    now += 30_001;
    for (const payload of [stocks, source, other]) {
      const out = await (await search(env, payload, "second@example.org")).json();
      assert.ok(out.ok ?? out.state, `${path} ${JSON.stringify([payload, out])}`);
    }
    now += 3_600_000;
  }
});

test("calls already admitted do not leave after a parallel call got a 429", async (t) => {
  t.mock.method(console, "error", () => {});
  const env = hub();
  const state = upstream(t, { hook: (url) => (url.pathname.includes("/funnels/funnels/") ? new Response("", { status: 429 }) : null) });
  const client = api(env);
  await client.get("stocks");   // signs in
  // D1 admits all four parallel calls, but only the first one hears back before the 429.
  const prepare = env.DB.prepare.bind(env.DB);
  let admitted = 0;
  env.DB.prepare = (sql) => {
    const statement = prepare(sql);
    if (!/SELECT \?1, 1/.test(sql)) return statement;
    return { bind: (...args) => ({ run: async () => {
      const result = await statement.bind(...args).run();
      if (++admitted > 1) while (!client.refusal) await new Promise((r) => setImmediate(r));
      return result;
    } }) };
  };
  const before = state.urls.length;
  await client.each([1, 2, 3, 4], (id) => client.get(`funnels/${id}`));
  assert.deepEqual([admitted, state.urls.length - before], [4, 1]);
});

test("a pause in the middle of a large search keeps what was read", async (t) => {
  t.mock.method(console, "error", () => {});
  let now = Date.now(), limited = "";
  t.mock.method(Date, "now", () => now);
  const env = hub();
  const rows = Array.from({ length: 1000 }, (_, i) => landing(i + 1, `p${i}_i_1_sa`, { funnel_template: "Bulk" }));
  const state = upstream(t, { rows, hook: (url) =>
    (limited && url.href.includes(limited) ? new Response("", { status: 429, headers: { "retry-after": "300" } }) : null) });
  for (const part of ["page=9&", "/funnels/900"]) {
    limited = part;
    assert.deepEqual(code(await finish(env, body.args)), [false, "upstream_error", 300]);
    assert.ok(state.running === 0 && state.urls.some((u) => u.includes(part)));
    limited = "";
    now += 300_001;
  }
  assert.equal((await finish(env, body.args)).matching_landings, 1000);
  const repeated = state.urls.filter((u, i) => state.urls.indexOf(u) !== i);
  assert.deepEqual(repeated.map((u) => /page=9&|funnels\/900$/.test(u)), [true, true]);   // only the refused reads
});

test("a shorter pause does not cut a longer one", async (t) => {
  t.mock.method(console, "error", () => {});
  const env = hub(), pauses = ["300", "30"];
  upstream(t, { hook: () => new Response("", { status: 429, headers: { "retry-after": pauses.shift() } }) });
  await Promise.all([findStocks(api(env), "abc"), findStocks(api(env, "second@example.org"), "abc")]);
  assert.equal(pauses.length, 0);
  assert.ok((await findStocks(api(env), "abc")).error.retry_after_seconds > 290);
});

test("a pause wins over another failure of a parallel read, and a longer stored pause is shown", async (t) => {
  t.mock.method(console, "error", () => {});
  const now = Date.now();
  t.mock.method(Date, "now", () => now);
  const rows = Array.from({ length: 300 }, (_, i) => landing(i + 1, `p${i}_i_1_sa`));
  const env = hub();
  upstream(t, { rows, hook: (url) => (/page=2&/.test(url.search) ? new Response("", { status: 500 })
    : /page=3&/.test(url.search) ? new Response("", { status: 429, headers: { "retry-after": "200" } }) : null) });
  const expected = { ok: false, error: { code: "upstream_error", retry_after_seconds: 200, paused: true } };
  assert.deepEqual(await (await search(env, body)).json(), expected);
  // The failure was not stored with the search: the next request meets the pause itself.
  assert.deepEqual(await (await search(env, body)).json(), expected);

  const other = hub();
  upstream(t, { hook: () => {
    other.DB.raw.prepare("INSERT OR REPLACE INTO jcloud_limits (key, expires_at) VALUES ('pause', ?)").run(now + 300_000);
    return new Response("", { status: 429, headers: { "retry-after": "40" } });
  } });
  assert.equal((await findStocks(api(other), "abc")).error.retry_after_seconds, 300);
});

test("repeated pauses do not keep an old partial list", async (t) => {
  t.mock.method(console, "error", () => {});
  let now = Date.now(), limited = true;
  t.mock.method(Date, "now", () => now);
  const env = hub();
  const rows = Array.from({ length: 120 }, (_, i) => landing(i + 1, `p${i}_i_1_sa`));
  const state = upstream(t, { rows, hook: (url) =>
    (limited && /page=[23]&/.test(url.search) ? new Response("", { status: 429 }) : null) });
  for (let i = 0; i < 20; i++, now += 120_000) await finish(env, body.args);
  limited = false;
  state.rows = rows.map((_, i) => landing(i + 1, `p${i}_i_1_sa`, { title: "renamed" }));
  now += 1_800_000;
  const reads = state.urls.filter((u) => u.includes("page=1&")).length;
  assert.equal(reads, 2);   // read again after 30 minutes of pauses
  assert.equal((await finish(env, body.args)).items[0].representative.title, "renamed");
});

test("one employee over the limit waits, another continues the same search", async (t) => {
  const env = hub();
  const state = upstream(t, { rows: Array.from({ length: 30 }, (_, i) => landing(i + 1, `p${i}_i_1_sa`)), stocks: "[]" });
  assert.equal((await finish(env, { ...body.args, query: "p1_i_1_sa" })).state, "ready");
  const used = () => env.DB.raw.prepare("SELECT used FROM jcloud_limits WHERE key = 'person:employee@example.org'").get().used;
  assert.equal(used(), state.urls.length);
  env.DB.raw.prepare("UPDATE jcloud_limits SET used = 2990").run();
  const before = state.urls.length;
  const refused = await (await search(env, body)).json();
  assert.equal(refused.error.code, "upstream_error");
  assert.ok(refused.error.retry_after_seconds > 590 && refused.error.retry_after_seconds <= 600);
  assert.deepEqual([state.urls.length - before, used()], [10, 3000]);   // exact, although reads are parallel
  const cached = await (await search(env, { ...body, args: { ...body.args, query: "p1_i_1_sa" } })).json();
  assert.deepEqual([cached.state, state.urls.length - before, used()], ["ready", 10, 3000]);
  assert.equal((await (await search(env, body, "second@example.org")).json()).matching_landings, 30);
  assert.equal(new Set(state.urls).size, state.urls.length);
  env.DB.raw.prepare("UPDATE jcloud_limits SET expires_at = 0").run();
  assert.equal((await (await search(env, { tool: "find_stocks", args: { query: "abc" } })).json()).ok, true);
  assert.equal(used(), 1);   // a new window
});

test("paging continues after the cache expires, unless the data changed", async (t) => {
  let now = Date.now();
  t.mock.method(Date, "now", () => now);
  const env = hub();
  const rows = Array.from({ length: 45 }, (_, i) => landing(i + 1, `p${i}_i_1_sa`, { content: { v: i } }));
  const state = upstream(t, { rows });
  const first = await finish(env, body.args);
  const next = (extra = {}) => finish(env, { ...body.args, page: 2, snapshot_id: first.snapshot_id, ...extra });
  now += 3_600_000;
  const calls = state.urls.length;
  const second = await next();
  assert.ok(state.urls.length > calls);
  assert.deepEqual([second.snapshot_id, second.items.length], [first.snapshot_id, 20]);
  assert.deepEqual(code(await next({ page_size: 10 })), [false, "snapshot_changed", null]);
  assert.deepEqual(code(await next({ group_by: "none" })), [false, "snapshot_changed", null]);
  for (const changed of [rows.slice(1), [...rows, landing(46, "new_i_1_sa")], [landing(1, "p0_i_1_sa", { title: "renamed", content: { v: 0 } }), ...rows.slice(1)]]) {
    now += 3_600_000;
    state.rows = changed;
    assert.deepEqual(code(await next()), [false, "snapshot_changed", null]);
  }
});

test("internal errors leave a fixed line in the log", async (t) => {
  const logged = [];
  t.mock.method(console, "error", (...a) => logged.push(a.join(" ")));
  upstream(t, { rows: [landing(7, "i_1_sa")] });
  for (const [breakIt, reason] of [[(db) => db.raw.exec("DROP TABLE jcloud_limits"), "missing migration"],
    [(db) => db.raw.exec("DROP TABLE jcloud_catalogs"), "missing migration"],
    [(db) => { db.batch = async () => { throw new Error("D1_ERROR: i_1_sa server-only-password"); }; }, "database"],
    [(db) => { db.batch = async () => { throw new Error("i_1_sa server-only-password"); }; }, "internal"]]) {
    const env = hub();
    breakIt(env.DB);
    const response = await search(env, body);
    assert.equal(response.status, 502);
    assert.deepEqual(await response.json(), { error: "upstream" });
    assert.deepEqual(logged.splice(0), [`jcloud: search_landing_catalog failed (${reason})`]);
  }
});

// ── large and changing catalogs ──

test("a large search continues over several requests within its limits", async (t) => {
  const env = hub();
  const rows = Array.from({ length: 2130 }, (_, i) => landing(i + 1, `p${i}_i_1_sa`, { content: { v: i % 23 },
    funnel_template: i < 130 ? "Layout" : "Bulk" }));
  const state = upstream(t, { rows });
  const args = { stock_ids: [1], ...GROUPED };
  let seen = 0;
  const stages = [];
  const out = await finish(env, args, (step) => {
    assert.ok(state.urls.length - seen <= 40, `${state.urls.length - seen} calls in one request`);
    seen = state.urls.length;
    stages.push(step.stage ?? step.state);
    if (step.state === "pending") assert.deepEqual([step.retry_after_seconds, "items" in step], [3, false]);
  });
  assert.deepEqual([out.total, out.matching_landings, out.complete, out.has_more], [46, 2130, true, true]);
  assert.deepEqual([...new Set(stages)], ["catalog", "configurations", "ready"]);
  assert.equal(new Set(state.urls).size, state.urls.length);   // nothing is read twice
  assert.ok(state.peak <= 4);
  const second = await finish(env, { ...args, page: 3, snapshot_id: out.snapshot_id });
  assert.deepEqual([second.items.length, second.snapshot_id, state.urls.length], [6, out.snapshot_id, seen]);
});

test("no new upstream work starts after the time budget", async (t) => {
  let now = Date.now();
  t.mock.method(Date, "now", () => now);
  const env = hub();
  const state = upstream(t, { rows: Array.from({ length: 90 }, (_, i) => landing(i + 1, `p${i}_i_1_sa`)),
    hook: (url) => { if (url.pathname.includes("funnels/funnels/")) now += 2000; return null; } });
  assert.equal((await searchLandings(env.DB, api(env), body.args)).state, "pending");
  assert.ok(state.urls.length < 12);
  assert.equal((await finish(env, body.args)).matching_landings, 90);
});

test("two requests for one search do not repeat the work", async (t) => {
  const env = hub();
  const state = upstream(t, { rows: Array.from({ length: 80 }, (_, i) => landing(i + 1, `p${i}_i_1_sa`)) });
  const once = () => searchLandings(env.DB, api(env), body.args);
  const both = await Promise.all([once(), once()]);
  assert.ok(both.every((o) => o.state === "pending"));
  await finish(env, body.args);
  const reads = state.urls.filter((u) => !u.startsWith("/oauth"));
  assert.equal(new Set(reads).size, reads.length);
});

test("a changed configuration invalidates the snapshot", async (t) => {
  const env = hub();
  const state = upstream(t, { rows: [landing(2, "b_i_1_sa"), landing(1, "a_i_1_sa")] });
  const first = await finish(env, body.args);
  assert.equal(first.total, 1);
  assert.equal((await finish(env, { ...body.args, snapshot_id: first.snapshot_id })).ok, true);
  state.rows = [landing(2, "b_i_1_sa", { autoplay_video: true }), landing(1, "a_i_1_sa")];
  // The card expires while its catalog is still valid: only the grouping changes.
  env.DB.raw.prepare("UPDATE jcloud_cards SET expires_at = 0").run();
  assert.deepEqual(code(await finish(env, { ...body.args, page: 2, snapshot_id: first.snapshot_id })), [false, "snapshot_changed", null]);
  assert.equal((await finish(env, body.args)).total, 2);
});

test("an incomplete or changing list is never shown as a result", async (t) => {
  const page = (rows, total) => new Response(`{"data":[${rows}],"pagination":{"total":${total}}}`);
  const many = Array.from({ length: 50 }, (_, i) => landing(i + 1, "i_1_sa"));
  const cases = [["upstream_incomplete", () => page([landing(1, "i_1_sa")], '"1"')], ["upstream_incomplete", () => page([], 3)],
    ["upstream_incomplete", () => page([landing(1, "i_1_sa"), landing(1, "i_1_sa")], 2)],
    ["upstream_incomplete", () => page([landing(1, "i_1_sa"), '{"id":"2"}'], 2)],
    ["upstream_incomplete", () => page(many, 100)],
    ["catalog_changed", (n) => page(n === "1" ? many : many.slice(1), n === "1" ? 99 : 98)],
    ["catalog_changed", (n) => page(n === "1" ? many : [], 99)], ["query_too_broad", () => page(many, 20001)]];
  for (const [expected, answer] of cases) {
    upstream(t, { hook: (url) => (url.pathname.endsWith("/funnels") ? answer(url.searchParams.get("page")) : null) });
    assert.deepEqual(code(await finish(hub(), body.args)), [false, expected, expected === "query_too_broad" ? null : 30]);
  }
});

test("an ID repeated across pages is counted once", async (t) => {
  const rows = Array.from({ length: 60 }, (_, i) => landing(60 - i, `p${i}_i_1_sa`));
  upstream(t, { rows, hook: (url) => (!url.pathname.endsWith("/funnels") ? null : new Response(`{"data":[${
    url.searchParams.get("page") === "1" ? rows.slice(0, 50) : rows.slice(49)}],"pagination":{"total":60}}`)) });
  const out = await finish(hub(), body.args);
  assert.deepEqual([out.matching_landings, out.complete], [60, true]);
});

test("a slow list is not started again while it makes progress", async (t) => {
  let now = Date.now();
  t.mock.method(Date, "now", () => now);
  const state = upstream(t, { rows: [landing(4001, "p"), ...Array.from({ length: 4000 }, (_, i) => landing(i + 1, `p${i}`))],
    hook: (url) => { if (url.pathname.endsWith("/funnels")) now += 6000; return null; } });
  const out = await finish(hub(), { query: "https://a.example/p", kind: "url", page: 1, page_size: 1 });
  assert.equal(out.total, 1);
  const lists = state.urls.filter((u) => u.includes("/funnels?"));
  assert.equal(new Set(lists).size, lists.length);
});

test("the asset is checked again on the returned records", async (t) => {
  upstream(t, { loose: true, rows: [landing(2, "b_i_1_sa", { stock_id_list: [9] }), landing(1, "a_i_1_sa")] });
  assert.deepEqual((await finish(hub(), { ...body.args, stock_ids: [1] })).items.map((g) => g.representative.id), [1]);
});

test("more than 2500 configurations are refused before any card is read", async (t) => {
  const state = upstream(t, { rows: Array.from({ length: 2501 }, (_, i) => landing(i + 1, `p${i}_i_1_sa`)) });
  assert.deepEqual(code(await finish(hub(), body.args)), [false, "query_too_broad", null]);
  assert.ok(!state.urls.some((u) => u.includes("/funnels/funnels/")));
});

test("one unreadable card fails the search, a removed card is counted", async (t) => {
  const rows = [landing(3, "c_i_1_sa"), landing(2, "b_i_1_sa"), landing(1, "a_i_1_sa")];
  upstream(t, { rows, hook: (url) => (url.pathname.endsWith("/2") ? new Response("", { status: 500 }) : null) });
  assert.deepEqual(code(await finish(hub(), body.args)), [false, "upstream_error", 30]);
  upstream(t, { rows, gone: [2] });
  const out = await finish(hub(), body.args);
  assert.deepEqual([out.complete, out.unclassified_count, out.matching_landings], [false, 1, 2]);
});

test("the schedule removes expired results only", async (t) => {
  const env = hub();
  upstream(t, { rows: [landing(1, "i_1_sa")] });
  await finish(env, body.args);
  const count = () => ["jcloud_catalogs", "jcloud_catalog_pages", "jcloud_cards"]
    .map((table) => env.DB.raw.prepare(`SELECT count(*) AS n FROM ${table}`).get().n);
  const limits = () => env.DB.raw.prepare("SELECT count(*) AS n FROM jcloud_limits").get().n;
  await pruneJCloud(env, Date.now());
  assert.deepEqual([...count(), limits()], [1, 1, 1, 1]);
  await pruneJCloud(env, Date.now() + 1_800_001);
  assert.equal(limits(), 0);
  assert.deepEqual(count(), [0, 0, 0]);
  env.DB.raw.prepare("INSERT INTO jcloud_catalogs (scope, snapshot_id, expires_at, lease_until) VALUES ('s', '', 0, ?)").run(Date.now() + 30_000);
  await pruneJCloud(env, Date.now());
  assert.deepEqual(count(), [1, 0, 0]);   // a running read keeps its lease
  env.DB.raw.exec("DROP TABLE jcloud_limits");
  await assert.rejects(pruneJCloud(env, Date.now() + 60_000));
  assert.deepEqual(count(), [0, 0, 0]);   // a missing migration does not stop the rest
});

test("only integer literals become JS numbers", () => {
  assert.deepEqual(parseJson("[1,-0,2]"), [1, 0, 2]);
  assert.equal(typeof parseJson("1.0"), "object");
  assert.equal(typeof parseJson("9007199254740993"), "object");
});
