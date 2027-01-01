// ACL-3660: the countries of a KLD account follow it under either spelling; a new assignment brings a country back.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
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
  const assign = (user, country, name) => call(OWNER, "/api/assignments",
    { user_email: user, rows: [{ account_name: name, country }], share: true });
  const link = (user, name, value, removed = false) => call(user, "/v1/my-settings",
    { links: [{ account_name: name, kind: "country", value, removed }] });
  // The countries by buyer, as the company list and the team list of the lead say (they must agree).
  const read = async () => {
    const company = {}, team = {};
    for (const a of (await call(ONE, "/v1/company-accounts")).accounts) {
      if (a.country) (company[a.name] ||= new Set()).add(a.country);
    }
    for (const [cc, { buyers }] of Object.entries((await call(LEAD, "/v1/team/overview")).countries)) {
      for (const b of buyers) if (cc !== "--") (team[b.buyer_email] ||= new Set()).add(cc);
    }
    const sorted = (of, who) => [...(of[who] || [])].sort();
    assert.deepEqual([sorted(company, "Bo One"), sorted(company, "Cy Two")], [sorted(team, ONE), sorted(team, TWO)]);
    return { one: sorted(team, ONE), two: sorted(team, TWO) };
  };
  // What the app of the buyer gets about countries.
  const mine = async (user) => {
    const { links, returned } = await call(user, "/v1/my-settings");
    return { links: links.map((l) => [l.account_name, l.value, l.removed_at ? "off" : "on"]),
      returned: (returned || []).map((r) => [r.account_name, r.value]) };
  };
  return { env, call, assign, link, read, mine };
}

for (const [long, short] of [["FacebookMKTOBFL901", "KLD_BFL_901"], ["FacebookMKTOBFM901", "KLD_BFM_901"]]) {
  for (const [held, written] of [[long, short], [short, long]]) {
    test(`a country is added and removed under ${written} for an account assigned as ${held}`, async () => {
      const h = await hub();
      await h.assign(ONE, "MX", held);
      await h.assign(TWO, "MX", held);
      await h.link(ONE, written, "PE");
      assert.deepEqual(await h.read(), { one: ["MX", "PE"], two: ["MX"] });
      await h.link(ONE, written, "PE", true);
      await h.link(ONE, written, "MX", true);
      assert.deepEqual(await h.read(), { one: [], two: ["MX"] });
    });

    test(`the later write wins between ${held} and ${written}`, async () => {
      const h = await hub();
      await h.assign(ONE, "MX", held);
      await h.link(ONE, held, "PE");
      await h.link(ONE, written, "PE", true);
      assert.deepEqual(await h.read(), { one: ["MX"], two: [] });
      assert.deepEqual(await h.mine(ONE), { links: [[written, "PE", "off"]], returned: [] });
      await h.link(ONE, held, "PE");
      assert.deepEqual(await h.read(), { one: ["MX", "PE"], two: [] });
      assert.deepEqual((await h.mine(ONE)).links.sort(), [[held, "PE", "on"], [written, "PE", "off"]].sort());
    });
  }
}

test("similar but different names stay apart", async () => {
  const h = await hub();
  for (const name of ["KLD_BFL_J33", "Acc 1"]) await h.assign(ONE, "MX", name);
  for (const name of ["KLD_BFL_J330", "FacebookMKTOBFMJ33", "Acc 10"]) await h.link(ONE, name, "MX", true);
  await h.link(ONE, "KLD_BFL_J330", "PE");
  assert.deepEqual(await h.read(), { one: ["MX"], two: [] });
});

test("a new assignment brings the country back, a removal after it stays", async () => {
  const h = await hub();
  await h.assign(ONE, "MX", "KLD_BFM_901");
  await h.assign(TWO, "MX", "KLD_BFM_901");
  await h.link(ONE, "FacebookMKTOBFM901", "MX", true);
  await h.link(TWO, "KLD_BFM_901", "MX", true);
  assert.deepEqual(await h.mine(ONE), { links: [["FacebookMKTOBFM901", "MX", "off"]], returned: [] });

  await h.assign(ONE, "Mexico", "KLD_BFM_901");
  assert.deepEqual(await h.mine(ONE), { links: [], returned: [["FacebookMKTOBFM901", "Mexico"]] });
  assert.deepEqual(await h.mine(TWO), { links: [["KLD_BFM_901", "MX", "off"]], returned: [] });   // not theirs
  assert.equal(h.env.DB.raw.prepare("SELECT COUNT(*) n FROM user_links WHERE removed_at IS NOT NULL").get().n, 2);

  await h.link(ONE, "KLD_BFM_901", "MX", true);
  assert.deepEqual((await h.mine(ONE)).returned, []);
  assert.deepEqual((await h.mine(ONE)).links, [["KLD_BFM_901", "MX", "off"]]);
  assert.deepEqual(await h.read(), { one: [], two: [] });
});
