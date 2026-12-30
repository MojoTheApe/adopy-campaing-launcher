import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import worker from "../src/index.js";
import { makeUserKey } from "../src/users.js";
import { FakeD1 } from "./fake-d1.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const SECRET = ["user", "secret", "x".repeat(20)].join("_");
const OWNER = ["owner", "secret", "y".repeat(20)].join("_");
const mail = (name) => `${name}@example.test`;
const match = (name) => createHash("sha256").update(`acl-company-teams:${mail(name)}`).digest("hex");

async function company() {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), USER_KEY_SECRET: SECRET, OWNER_KEY: OWNER };
  const keys = {};
  for (const [id, name, role, disabled = 0] of [
    ["admin", "Ada Admin", "admin"], ["lead", "Lee Lead", "team_lead"], ["one", "Bo One", "buyer"],
    ["noname", null, "buyer"], ["odd", "odd@example.test", "buyer"], ["gone", "Ed Gone", "buyer", 1],
  ]) {
    await env.DB.prepare("INSERT INTO users (email, name, role, disabled, created_at) VALUES (?, ?, ?, ?, 't')")
      .bind(mail(id), name, role, disabled).run();
    keys[id] = (await makeUserKey(env, mail(id), Math.floor(Date.now() / 1000))).key;
  }
  for (const [id, account, country, removed = null] of [
    ["one", "Acc B", "Mexico"], ["one", "acc a", null], ["lead", "Acc C", "Peru"], ["noname", "Acc D", "Chile"],
    ["odd", "Acc E", "Chile"], ["one", "Acc Removed", "Chile", "t"], ["gone", "Acc Gone", "Chile"],
    ["admin", "Acc Admin", "Chile"], ["one", "who@example.test", "Chile"],
  ]) {
    await env.DB.prepare("INSERT INTO account_assignments (user_email, account_name, ad_account_id, page_id, page_name, "
      + "country, multilogin_instance, folder_id, profile_id, assigned_by, assigned_at, removed_at) "
      + "VALUES (?, ?, 'act_555', 'page555', 'Some Page', ?, 'inst555', 'folder555', 'profile555', 'owner', 't', ?)")
      .bind(mail(id), account, country, removed).run();
  }
  return { env, keys };
}

const get = (env, key, method = "GET") => worker.fetch(new Request("https://hub/v1/company-accounts", {
  method, headers: key ? { Authorization: "Bearer " + key } : {},
}), env);

test("buyer, team lead and admin receive the same accounts in a fixed order", async () => {
  const { env, keys } = await company();
  const bodies = [];
  for (const who of ["one", "lead", "admin"]) {
    const res = await get(env, keys[who]);
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("cache-control"), "no-store");
    bodies.push(await res.json());
  }
  assert.deepEqual(bodies[1], bodies[0]);
  assert.deepEqual(bodies[2], bodies[0]);
  assert.deepEqual(bodies[0].accounts, [
    { account: "acc a", country: "", match: match("one"), name: "Bo One" },
    { account: "Acc B", country: "Mexico", match: match("one"), name: "Bo One" },
    { account: "Acc C", country: "Peru", match: match("lead"), name: "Lee Lead" },
    { account: "Acc D", country: "Chile", match: match("noname"), name: null },
    { account: "Acc E", country: "Chile", match: match("odd"), name: null },
  ]);
});

test("the answer carries only account, country, match and name", async () => {
  const { env, keys } = await company();
  const body = await (await get(env, keys.one)).json();
  assert.deepEqual(Object.keys(body), ["accounts"]);
  for (const a of body.accounts) assert.deepEqual(Object.keys(a), ["account", "country", "match", "name"]);
  const text = JSON.stringify(body);
  for (const bad of ["@", "example.test", "act_", "page555", "inst555", "folder555", "profile555", "Some Page", "role", "Removed", "Gone", "Acc Admin"]) {
    assert.equal(text.includes(bad), false, bad);
  }
});

test("countries set in ACM are returned, one entry per country", async () => {
  const { env, keys } = await company();
  for (const [id, account, kind, value, removed = null] of [
    ["one", "ACC A", "country", "MX"], ["one", "acc a", "country", "PE"], ["one", "acc a", "asset", "Asset1"],
    ["one", "Acc B", "country", "mexico"], ["one", "Acc B", "country", "CL", "t"],
    ["lead", "acc a", "country", "BR"], ["lead", "Acc C", "country", "CO"], ["one", "Acc Removed", "country", "MX"],
  ]) {
    await env.DB.prepare("INSERT INTO user_links (user_email, account_name, kind, value, updated_at, removed_at) "
      + "VALUES (?, ?, ?, ?, 't', ?)").bind(mail(id), account, kind, value, removed).run();
  }
  const { accounts } = await (await get(env, keys.one)).json();
  assert.deepEqual(accounts.map((a) => [a.account, a.country]), [
    ["acc a", "MX"], ["acc a", "PE"], ["Acc B", "Mexico"], ["Acc C", "Peru"], ["Acc C", "CO"],
    ["Acc D", "Chile"], ["Acc E", "Chile"],
  ]);
});

test("disabled people and requests without a valid session receive nothing", async () => {
  const { env, keys } = await company();
  const expired = (await makeUserKey(env, mail("one"), 0)).key;
  for (const key of [undefined, "junk", expired, keys.gone, OWNER]) {
    const res = await get(env, key);
    assert.equal(res.status, 401);
    assert.deepEqual(await res.json(), { error: "unauthorized" });
  }
  assert.equal((await get(env, keys.one, "POST")).status, 404);
});

test("a database failure is a plain unavailable answer", async () => {
  const { env, keys } = await company();
  const prepare = env.DB.prepare.bind(env.DB);
  env.DB.prepare = (sql) => {
    if (sql.includes("account_assignments")) throw new Error("boom");
    return prepare(sql);
  };
  const res = await get(env, keys.one);
  assert.equal(res.status, 503);
  assert.deepEqual(await res.json(), { error: "unavailable" });
});
