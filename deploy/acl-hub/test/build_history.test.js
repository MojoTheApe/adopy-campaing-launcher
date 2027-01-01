// ACL-3534: GET /v1/build-history - записи и старые кампании одной страны, без ссылок, одним ограниченным чтением.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import { MAX_CHARS, MAX_ROWS, pick, SPEC as SPEC_FIELDS } from "../src/build_history.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const A = "buyer.one@example.com";
const B = "buyer.two@example.com";
const PERIOD = "&from=2026-11-01&to=2026-12-20";

const makeEnv = async () => {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: "o".repeat(24), USER_KEY_SECRET: ["user", "s".repeat(24)].join("_") };
  for (const [e, name] of [[A, "Buyer One"], [B, null]]) {
    await env.DB.prepare("INSERT INTO users (email, name, role, created_at) VALUES (?, ?, 'buyer', 'x')").bind(e, name).run();
  }
  env.key = (await makeUserKey(env, A, Math.floor(Date.now() / 1000))).key;
  return env;
};
const get = (env, tail = `?country=Chile&country=CL${PERIOD}`, key = env.key) =>
  worker.fetch(new Request(`https://hub/v1/build-history${tail}`, { headers: key ? { Authorization: `Bearer ${key}` } : {} }), env);

const record = (env, n, { email = A, campaign = String(1000 + n), country = "Chile", at = `2026-12-${String(n).padStart(2, "0")}T10:00:00.000Z`, extra = {} } = {}) => {
  const id = `00000000-0000-5000-8000-${String(n).padStart(12, "0")}`;
  const doc = { schema_version: 1, build_id: id, published_at: at, account_name: "UA-1", ad_account_id: "act_1", country, asset: "NVD",
    partial: false, landing: { domain: "landing.example", variants: [{ variant: "x", domain: "landing.example", percent: 100 }] },
    campaign: { id: campaign, name: `C ${n}`, sent: { status: "PAUSED" } },
    ad_sets: [{ id: "2", name: `C ${n}`, targeting: { age_min: 35 }, ads: [{ id: "3", name: "2175 1 - T", primary_texts: ["Text"] }] }],
    form: { fields: { asset: "Nvidia", budget: "50" }, shown: { targeting: "TRD" }, hint: "", hints: [], ads: 1 }, ...extra };
  return env.DB.prepare("INSERT INTO build_records (build_id, user_email, campaign_id, campaign_name, base_name, account_name, ad_account_id, "
    + "country, asset, app, partial, published_at, received_at, schema_version, record) VALUES (?, ?, ?, 'n', 'n', 'UA-1', 'act_1', ?, 'NVD', "
    + "'web', 0, ?, ?, 1, ?)").bind(id, email, campaign, country, at, at, JSON.stringify(doc)).run();
};

const SPEC = { campaign_name: "CL old", country: "CL", daily_budget: 50, language: "es", spec_hash: "h",
  link: { domain: "landing.example", path: "secret-path", params: { sub_id: "secret-param" } },
  adsets: [{ index: 1, name: "CL old", os: "iOS", interest_groups: [["Forex", "Trading"]], hidden: "x" }],
  ads: [{ index: 1, name: "2175 1 - T", kind: "image", body: "See https://landing.example/secret-path?sub=1 now", titles: ["H", "Go landing.example/secret-path?x now"],
    file_size: 10, form_template: { id: "t1", name: "Form", privacy_url: "https://landing.example/secret-path" } }] };
let seq = 0;
const event = (env, type, job, campaign, payload, ts) => env.DB.prepare(
  "INSERT INTO events (event_id, type, ts, job_id, campaign, received_at, payload) VALUES (?, ?, ?, ?, ?, ?, ?)")
  .bind(`e${++seq}`, type, ts, job, campaign, ts, JSON.stringify(payload)).run();
const published = async (env, job, { id = "77", at = "2026-11-10T10:00:00.000+00:00", as = "CL old copy 2", country = "CL", spec = SPEC } = {}) => {
  if (spec) await event(env, "publish.spec", job, "CL old", spec, at);
  await event(env, "publish.stats", job, "CL old", { published_as: as, ad_media: { 1: { ad_id: "9", file_md5: "abc", image_hash: "zz" } } }, at);
  await env.DB.prepare("INSERT INTO runs (run_id, job_id, campaign, manager, account, finished_at, campaign_id, published_as, country) "
    + "VALUES (?, ?, 'CL old', 'Blake', 'UA-2', ?, ?, ?, ?)").bind(`${job}|CL old`, job, at, id, as, country).run();
};

test("saved records of everyone and older campaigns of the country come in one answer", async () => {
  const env = await makeEnv();
  await record(env, 1); await record(env, 2, { email: B, country: "CL" }); await record(env, 3, { country: "Peru" });
  await published(env, "j1"); await published(env, "j2", { id: "78", country: "PE" });
  const res = await get(env);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("cache-control"), "no-store");
  const data = await res.json();
  assert.equal(data.me, "Buyer One");
  assert.deepEqual(data.records.map((r) => [r.person, r.build.campaign.id]), [[B, "1002"], ["Buyer One", "1001"]]);
  assert.equal(data.records[0].build.form.fields.asset, "Nvidia");
  assert.equal(data.truncated, false);
  assert.equal(data.records[0].first_published_at, "2026-12-02T10:00:00.000Z");
  assert.deepEqual(data.specs, [{ person: "Blake", account_name: "UA-2", campaign_id: "77", name: "CL old copy 2",
    published_at: "2026-11-10T10:00:00.000+00:00", first_published_at: "2026-11-10T10:00:00.000+00:00",
    spec: { campaign_name: "CL old", country: "CL", daily_budget: 50, language: "es",
      adsets: [{ index: 1, name: "CL old", os: "iOS", interest_groups: [["Forex", "Trading"]] }],
      ads: [{ index: 1, name: "2175 1 - T", kind: "image", body: "See https://landing.example now", titles: ["H", "Go landing.example now"],
        form_template: { id: "t1", name: "Form" } }] },
    media: { 1: { ad_id: "9", file_md5: "abc" } } }]);
});

test("only listed fields leave the Hub: no landing, link, query or sent parameters", async () => {
  const env = await makeEnv();
  await record(env, 1, { extra: { surprise: "https://landing.example/secret-path" } });
  await published(env, "j1");
  const text = await (await get(env)).text();
  for (const word of ["secret", "landing\"", "surprise", "sent", "privacy_url", "hidden", "spec_hash", "image_hash"]) assert.ok(!text.includes(word), word);
});

test("a campaign with a record is not repeated from the events, and only its last record is given", async () => {
  const env = await makeEnv();
  await record(env, 1, { campaign: "77" }); await record(env, 5, { campaign: "77" });
  await published(env, "j1");
  const data = await (await get(env)).json();
  assert.deepEqual(data.records.map((r) => r.build.campaign.name), ["C 5"]);
  assert.deepEqual(data.specs, []);
});

test("a run without a campaign or without its plan is left out; an unknown final name is empty", async () => {
  const env = await makeEnv();
  await published(env, "j1", { id: null }); await published(env, "j2", { id: "78", spec: null }); await published(env, "j3", { id: "79", as: "" });
  const data = await (await get(env)).json();
  assert.deepEqual(data.specs.map((s) => [s.campaign_id, s.name]), [["79", ""]]);
});

test("the period and the size of the answer are bounded", async () => {
  const env = await makeEnv();
  await record(env, 1); await record(env, 19); await published(env, "j1");
  const day = await (await get(env, "?country=Chile&country=CL&from=2026-12-01&to=2026-12-01")).json();
  assert.deepEqual([day.records.length, day.specs.length], [1, 0]);
  for (const bad of ["", "?country=Chile", `?country=${PERIOD}`, "?country=CL&from=2026-02-31&to=2026-03-01", "?country=CL&from=2026-12-02&to=2026-12-01",
    `?country=a&country=b&country=c&country=d&country=e${PERIOD}`]) {
    assert.equal((await get(env, bad)).status, 400, bad);
  }
  const big = "x".repeat(MAX_CHARS / 2);
  await record(env, 17, { extra: { asset: big } }); await record(env, 18, { extra: { asset: big } });
  const cut = await (await get(env)).json();
  assert.deepEqual(cut.records.map((r) => r.build.campaign.name), ["C 19", "C 18"]);
  assert.equal(cut.truncated, true);
});

test("a campaign completed later keeps the day of its first publication", async () => {
  const env = await makeEnv();
  await record(env, 1, { campaign: "5" }); await record(env, 9, { campaign: "5" });
  await published(env, "j1", { id: "6", at: "2026-11-10T10:00:00.000+00:00" }); await record(env, 8, { campaign: "6" });   // начата ещё до записей
  await published(env, "j2", { id: "7", at: "2026-11-11T10:00:00.000+00:00" }); await published(env, "j3", { id: "7", at: "2026-11-15T10:00:00.000+00:00" });
  const data = await (await get(env)).json();
  assert.deepEqual(data.records.map((r) => [r.build.campaign.id, r.build.published_at, r.first_published_at]), [
    ["5", "2026-12-09T10:00:00.000Z", "2026-12-01T10:00:00.000Z"], ["6", "2026-12-08T10:00:00.000Z", "2026-11-10T10:00:00.000+00:00"]]);
  assert.deepEqual(data.specs.map((s) => [s.published_at.slice(0, 10), s.first_published_at.slice(0, 10)]), [["2026-11-15", "2026-11-11"], ["2026-11-11", "2026-11-11"]]);
});

test("a long period is answered: only rows and size limit it", async () => {
  const env = await makeEnv();
  await record(env, 1); await published(env, "j1", { at: "2026-10-31T10:00:00.000+00:00" });
  const data = await (await get(env, "?country=Chile&country=CL&from=2026-10-30&to=2027-12-20")).json();
  assert.deepEqual([data.records.length, data.specs.length, data.truncated], [1, 1, false]);
});

test("old plans are measured before they are read, together with their files", async () => {
  const env = await makeEnv();
  const half = "x".repeat(MAX_CHARS / 2);
  await published(env, "j1", { id: "71", at: "2026-11-10T10:00:00.000+00:00" });
  await published(env, "j2", { id: "72", at: "2026-11-11T10:00:00.000+00:00", as: half });          // большой publish.stats
  await published(env, "j3", { id: "73", at: "2026-11-12T10:00:00.000+00:00", spec: { ...SPEC, hidden: half } });
  const read = [];
  const prepare = env.DB.prepare.bind(env.DB);
  env.DB.prepare = (sql) => {
    const st = prepare(sql);
    if (!/^SELECT seq_id, .*FROM events/.test(sql)) return st;
    const bind = st.bind.bind(st);
    st.bind = (...a) => {
      const bound = bind(...a);
      const all = bound.all.bind(bound);
      bound.all = async (...b) => { const out = await all(...b); read.push(out.results.reduce((n, r) => n + (r.payload || "").length, 0)); return out; };
      return bound;
    };
    return st;
  };
  const data = await (await get(env)).json();
  assert.deepEqual(data.specs.map((s) => s.campaign_id), ["73"]);
  assert.equal(data.truncated, true);
  assert.equal(read[0], 0);
  assert.ok(Math.max(...read) <= MAX_CHARS, String(read));
});

test("a link of the campaign's site is cut with a port, encoded separators and any letter case", () => {
  for (const site of ["landing.bet", "Landing.BET", "landing.bet:443"]) {
    for (const tail of ["/secret?x=1", ":443/secret", "%2Fsecret", "%252fsecret", "%3Fx=secret", "%3A443%2Fsecret", ":443%2Fsecret"]) {
      for (const text of [`Go landing.bet${tail} now`, `Go LANDING.bet${tail} now`]) {
        const cut = pick({ campaign_name: text }, SPEC_FIELDS, site).campaign_name;
        assert.equal(cut.toLowerCase(), "go landing.bet now", `${site} ${text}`);
      }
    }
  }
  assert.equal(pick({ campaign_name: "landing.bet: 50% off / now" }, SPEC_FIELDS, "landing.bet").campaign_name, "landing.bet: 50% off / now");
});

test("no more than the stated number of campaigns", async () => {
  const env = await makeEnv();
  for (let i = 0; i <= MAX_ROWS; i++) await record(env, 1000 + i, { at: "2026-12-05T10:00:00.000Z" });
  const data = await (await get(env)).json();
  assert.equal(data.records.length, MAX_ROWS);
  assert.equal(data.truncated, true);
});

test("nothing without an active person", async () => {
  const env = await makeEnv();
  await record(env, 1);
  assert.equal((await get(env, undefined, null)).status, 401);
  assert.equal((await get(env, undefined, "bad")).status, 401);
  await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(A).run();
  const res = await get(env);
  assert.equal(res.status, 401);
  assert.deepEqual(await res.json(), { error: "unauthorized" });
});

test("of the sent parameters of an ad set only the bid amount is given, with bid strategy and target (ACL-3691)", async () => {
  const env = await makeEnv();
  await record(env, 1, { extra: { source: "meta",
    campaign: { id: "1001", name: "C 1", bid_strategy: "COST_CAP", target_cpa: "500", sent: { bid_amount: "900" } },
    ad_sets: [{ id: "2", name: "C 1", sent: { bid_amount: "500", optimization_goal: "OFFSITE_CONVERSIONS",
      promoted_object: { custom_event_type: "LEAD" } }, ads: [] }, { id: "3", name: "C 1 b", sent: { bid_amount: 700 }, ads: [] }] } });
  const { records: [{ build }] } = await (await get(env)).json();
  assert.deepEqual([build.campaign.bid_strategy, build.campaign.target_cpa], ["COST_CAP", "500"]);
  assert.equal(build.campaign.sent, undefined);
  assert.deepEqual(build.ad_sets.map((s) => s.sent), [{ bid_amount: "500" }, { bid_amount: 700 }]);
});
