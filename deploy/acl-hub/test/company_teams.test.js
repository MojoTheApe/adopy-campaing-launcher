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
    ["two", "Cy Two", "buyer"], ["solo", "Di Solo", "buyer"], ["noname", null, "buyer"],
    ["odd", "odd@example.test", "buyer"], ["gone", "Ed Gone", "buyer", 1],
  ]) {
    await env.DB.prepare("INSERT INTO users (email, name, role, disabled, created_at) VALUES (?, ?, ?, ?, 't')")
      .bind(mail(id), name, role, disabled).run();
    keys[id] = (await makeUserKey(env, mail(id), Math.floor(Date.now() / 1000))).key;
  }
  for (const [id, name, archived = null] of [["beta", "Beta"], ["alpha", "Alpha"], ["empty", "Empty"], ["old", "Old"]]) {
    await env.DB.prepare("INSERT INTO teams (id, name, created_at, archived_at) VALUES (?, ?, 't', ?)")
      .bind(id, name, archived).run();
  }
  for (const [team, id, role, removed = null] of [
    ["alpha", "lead", "lead"], ["alpha", "one", "member"], ["alpha", "two", "member"], ["beta", "two", "member"],
    ["alpha", "admin", "responsible_admin"], ["beta", "solo", "member", "t"], ["old", "solo", "member"],
  ]) {
    await env.DB.prepare("INSERT INTO team_memberships (team_id, user_email, team_role, added_at, removed_at) "
      + "VALUES (?, ?, ?, 't', ?)").bind(team, mail(id), role, removed).run();
  }
  await env.DB.prepare("UPDATE teams SET archived_at = 't' WHERE id = 'old'").run();
  return { env, keys };
}

const get = (env, key, method = "GET") => worker.fetch(new Request("https://hub/v1/company-teams", {
  method, headers: key ? { Authorization: "Bearer " + key } : {},
}), env);

test("buyer, team lead and admin receive the same teams and names", async () => {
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
  assert.deepEqual(bodies[0].teams, [
    { id: "alpha", name: "Alpha" }, { id: "beta", name: "Beta" }, { id: "empty", name: "Empty" },
  ]);
  const by = new Map(bodies[0].buyers.map((b) => [b.match, b]));
  assert.equal(by.size, 6);
  assert.deepEqual(by.get(match("two")), { match: match("two"), name: "Cy Two", team_ids: ["alpha", "beta"] });
  assert.deepEqual(by.get(match("lead")).team_ids, ["alpha"]);
  assert.deepEqual(by.get(match("solo")).team_ids, []);
  assert.equal(by.get(match("noname")).name, null);
  assert.equal(by.get(match("odd")).name, null);
  assert.equal(by.has(match("admin")), false);
  assert.equal(by.has(match("gone")), false);
});

test("the answer carries no email, account, assignment or role", async () => {
  const { env, keys } = await company();
  const body = await (await get(env, keys.one)).json();
  assert.deepEqual(Object.keys(body), ["teams", "buyers"]);
  for (const b of body.buyers) assert.deepEqual(Object.keys(b), ["match", "name", "team_ids"]);
  const text = JSON.stringify(body);
  for (const bad of ["@", "example.test", "role", "account", "assign", "Ed Gone"]) assert.equal(text.includes(bad), false, bad);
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
  env.DB.batch = async () => { throw new Error("boom"); };
  const res = await get(env, keys.one);
  assert.equal(res.status, 503);
  assert.deepEqual(await res.json(), { error: "unavailable" });
});
