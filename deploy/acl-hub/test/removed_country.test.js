// ACL-3651: a country a buyer removed from an account in ACM does not come back from the assignment.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { countriesOf, countryKey } from "../src/countries.js";
import { makeUserKey } from "../src/users.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const LEAD = "lead@example.test";
const ONE = "one@example.test";
const TWO = "two@example.test";
const OWNER = ["owner", "key", "q".repeat(20)].join("_");

async function hub() {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: OWNER, USER_KEY_SECRET: ["user", "w".repeat(24)].join("_"),
    ALLOWED_EMAIL_DOMAINS: "example.test" };
  const keys = { [OWNER]: OWNER };
  for (const [email, name, role] of [[LEAD, "Lee Lead", "team_lead"], [ONE, "Bo One", "buyer"], [TWO, "Cy Two", "buyer"]]) {
    await env.DB.prepare("INSERT INTO users (email, name, role, created_at) VALUES (?, ?, ?, 'x')").bind(email, name, role).run();
    keys[email] = (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
    if (email !== LEAD) {
      await env.DB.prepare("INSERT INTO lead_watch (lead_email, buyer_email, added_by, added_at) VALUES (?, ?, 'x', 'x')").bind(LEAD, email).run();
    }
  }
  const call = async (who, path, body) => {
    await new Promise((done) => setTimeout(done, 3));                 // every write has its own time
    const res = await worker.fetch(new Request(`https://hub${path}`, { method: body ? "POST" : "GET",
      headers: { Authorization: `Bearer ${keys[who]}` }, ...(body ? { body: JSON.stringify(body) } : {}) }), env);
    assert.equal(res.status, 200, `${path} ${await res.clone().text()}`);
    return res.json();
  };
  const assign = (user, country, name = "Acc 1") => call(OWNER, "/api/assignments",
    { user_email: user, rows: [{ account_name: name, country }], share: true });
  const link = (user, value, removed = false, name = "Acc 1") => call(user, "/v1/my-settings",
    { links: [{ account_name: name, kind: "country", value, removed }] });
  // The countries of the account by buyer, as the company list and the team list of the lead say.
  const read = async () => {
    const company = {}, team = {};
    for (const a of (await call(ONE, "/v1/company-accounts")).accounts) (company[a.name] ||= []).push(a.country);
    for (const [cc, { buyers }] of Object.entries((await call(LEAD, "/v1/team/overview")).countries)) {
      for (const b of buyers) (team[b.buyer_email] ||= []).push(cc);
    }
    return { company, team };
  };
  return { env, call, assign, link, read };
}

const same = async (h, company, team) => {
  for (let i = 0; i < 2; i += 1) assert.deepEqual(await h.read(), { company, team });     // read again: the same
};

test("a removed country stays removed, the other buyer keeps it, the assignment does not change", async () => {
  const h = await hub();
  await h.assign(ONE, "MX"); await h.assign(TWO, "MX");
  await h.link(ONE, "MX");                                            // the app sends the country it placed
  await same(h, { "Bo One": ["MX"], "Cy Two": ["MX"] }, { [ONE]: ["MX"], [TWO]: ["MX"] });
  const before = h.env.DB.raw.prepare("SELECT * FROM account_assignments").all();
  await h.link(ONE, "MX", true);
  await same(h, { "Bo One": [""], "Cy Two": ["MX"] }, { [ONE]: ["--"], [TWO]: ["MX"] });
  assert.deepEqual(h.env.DB.raw.prepare("SELECT * FROM account_assignments").all(), before);
});

test("a country is recognised by its name and its code, and only that country goes", async () => {
  const h = await hub();
  await h.assign(ONE, "Mexico");
  await h.link(ONE, "PE"); await h.link(ONE, "CL"); await h.link(ONE, "CL", true);
  await same(h, { "Bo One": ["Mexico", "PE"] }, { [ONE]: ["MEXICO", "PE"] });
  await h.link(ONE, " mx ", true, "ACC 1");
  await same(h, { "Bo One": ["PE"] }, { [ONE]: ["PE"] });
});

test("adding the country again brings it back", async () => {
  const h = await hub();
  await h.assign(ONE, "MX");
  await h.link(ONE, "MX", true);
  await h.link(ONE, "MX");
  await same(h, { "Bo One": ["MX"] }, { [ONE]: ["MX"] });
});

test("a new assignment brings it back, a changed binding does not", async () => {
  const h = await hub();
  await h.assign(ONE, "MX");
  await h.link(ONE, "MX", true);
  await h.env.DB.prepare("UPDATE account_assignments SET page_id = '5'").run();
  await same(h, { "Bo One": [""] }, { [ONE]: ["--"] });
  await h.call(OWNER, "/api/assignments/remove", { user_email: ONE, account_names: ["Acc 1"] });
  await h.assign(ONE, "MX");
  await same(h, { "Bo One": ["MX"] }, { [ONE]: ["MX"] });
});

test("unknown names are compared as written; an active row never hides the assignment", () => {
  assert.equal(countryKey(" United   Arab Emirates"), "AE");
  assert.equal(countryKey("uae"), "AE");
  assert.equal(countryKey("Atlantis"), "atlantis");
  assert.equal(countryKey("constructor"), "constructor");
  assert.equal(countryKey(null), "");
  const row = { country: "Atlantis", assigned_at: "2026-01-02" };
  assert.deepEqual(countriesOf(row, [{ value: "atlantis", removed_at: "2026-01-03" }]), []);
  assert.deepEqual(countriesOf(row, [{ value: "atlantis", removed_at: "2026-01-01" }]), ["Atlantis"]);
  assert.deepEqual(countriesOf(row, [{ value: "PE", removed_at: null }]), ["Atlantis", "PE"]);
});
