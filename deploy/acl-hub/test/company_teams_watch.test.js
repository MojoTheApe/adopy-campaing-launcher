// ACL-3593: with no explicit team, a team lead's "My buyers" list is shown as a team in the Home filter.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import worker from "../src/index.js";
import { makeUserKey } from "../src/users.js";
import { FakeD1 } from "./fake-d1.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const SECRET = ["user", "secret", "x".repeat(20)].join("_");
const mail = (name) => `${name}@example.test`;
const match = (name) => createHash("sha256").update(`acl-company-teams:${mail(name)}`).digest("hex");

const PEOPLE = [
  ["admin", "Ada Admin", "admin"], ["lee", "Lee Lead", "team_lead"], ["max", "Max Lead", "team_lead"],
  ["idle", "Ira Idle", "team_lead"], ["anon", null, "team_lead"], ["addr", "addr@example.test", "team_lead"],
  ["off", "Ola Off", "team_lead", 1], ["one", "Bo One", "buyer"], ["two", "Cy Two", "buyer"],
  ["three", "Di Three", "buyer"], ["four", "Ed Four", "buyer"], ["gone", "Fi Gone", "buyer", 1],
  ["free", "Gu Free", "buyer"],
];

// Lee watches three buyers, Max one. Everybody else's rows must not give a team.
const WATCH = [
  ["lee", "one"], ["lee", "two"], ["lee", "three"], ["max", "four"],
  ["lee", "free", "t"], ["lee", "gone"], ["lee", "admin"],
  ["idle", "free", "t"], ["idle", "gone"], ["idle", "idle"],
  ["anon", "one"], ["addr", "one"], ["off", "one"], ["one", "two"],
];

async function company() {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), USER_KEY_SECRET: SECRET };
  const keys = {};
  for (const [id, name, role, disabled = 0] of PEOPLE) {
    await env.DB.prepare("INSERT INTO users (email, name, role, disabled, created_at) VALUES (?, ?, ?, ?, 't')")
      .bind(mail(id), name, role, disabled).run();
    keys[id] = (await makeUserKey(env, mail(id), Math.floor(Date.now() / 1000))).key;
  }
  for (const [lead, buyer, removed = null] of WATCH) {
    await env.DB.prepare("INSERT INTO lead_watch (lead_email, buyer_email, added_by, added_at, removed_at) "
      + "VALUES (?, ?, 'x', 't', ?)").bind(mail(lead), mail(buyer), removed).run();
  }
  return { env, keys };
}

async function explicitTeam(env, id, name, lead, archived = null) {
  await env.DB.prepare("INSERT INTO teams (id, name, created_at) VALUES (?, ?, 't')").bind(id, name).run();
  await env.DB.prepare("INSERT INTO team_memberships (team_id, user_email, team_role, added_at) VALUES (?, ?, 'lead', 't')")
    .bind(id, mail(lead)).run();
  if (archived) await env.DB.prepare("UPDATE teams SET archived_at = ? WHERE id = ?").bind(archived, id).run();
}

const get = async (env, key, path = "/v1/company-teams") => {
  const res = await worker.fetch(new Request("https://hub" + path, { headers: { Authorization: "Bearer " + key } }), env);
  assert.equal(res.status, 200);
  return res.json();
};

// Team name -> sorted names of the people who carry its id.
const rosters = (body) => Object.fromEntries(body.teams.map((team) => [team.name,
  body.buyers.filter((b) => b.team_ids.includes(team.id)).map((b) => b.name).sort()]));

test("with no explicit team a lead with three watched buyers gets one team of four people", async () => {
  const { env, keys } = await company();
  const body = await get(env, keys.free);
  assert.deepEqual(body.teams.map((t) => t.name), ["Lee Lead's team", "Max Lead's team"]);
  assert.deepEqual(rosters(body)["Lee Lead's team"], ["Bo One", "Cy Two", "Di Three", "Lee Lead"]);
  assert.deepEqual(rosters(body)["Max Lead's team"], ["Ed Four", "Max Lead"]);
});

test("an explicit team led by that person replaces the derived one and other leads keep theirs", async () => {
  const { env, keys } = await company();
  await explicitTeam(env, "alpha", "Alpha", "lee");
  await explicitTeam(env, "old", "Old", "max", "t");
  const body = await get(env, keys.free);
  assert.deepEqual(body.teams.map((t) => t.name), ["Alpha", "Max Lead's team"]);
  assert.deepEqual(rosters(body), { Alpha: ["Lee Lead"], "Max Lead's team": ["Ed Four", "Max Lead"] });
});

test("removed rows, disabled people and an empty list give no member and no team", async () => {
  const { env, keys } = await company();
  const body = await get(env, keys.free);
  assert.equal(body.teams.length, 2);
  const free = body.buyers.find((b) => b.match === match("free"));
  assert.deepEqual(free.team_ids, []);
  assert.equal(body.buyers.some((b) => b.match === match("gone") || b.match === match("off")), false);
  assert.equal(body.buyers.some((b) => b.match === match("admin")), false);
  for (const id of ["idle", "anon", "addr"]) assert.deepEqual(body.buyers.find((b) => b.match === match(id)).team_ids, []);
});

test("no e-mail address is returned and the derived id is the same in two requests", async () => {
  const { env, keys } = await company();
  const first = await get(env, keys.one);
  assert.deepEqual(await get(env, keys.lee), first);
  assert.equal(first.teams.length, 2);
  const text = JSON.stringify(first);
  for (const bad of ["@", "example.test"]) assert.equal(text.includes(bad), false, bad);
  // "lead:" has a character that no explicit team id may have (TEAM_ID in team_memberships.js).
  for (const { id } of first.teams) assert.match(id, /^lead:[0-9a-f]{32}$/);
  assert.equal(new Set(first.teams.map((t) => t.id)).size, 2);
});

test("reading derived teams writes nothing and leaves the operational scope of every role as it was", async () => {
  const { env, keys } = await company();
  const dump = async () => Promise.all(["users", "lead_watch", "teams", "team_memberships", "team_audit"]
    .map(async (table) => (await env.DB.prepare(`SELECT * FROM ${table}`).all()).results));
  const people = async () => Object.fromEntries(await Promise.all(["admin", "lee", "max", "one"]
    .map(async (id) => [id, (await get(env, keys[id], "/v1/operational-scope")).users.map((u) => u.email)])));
  const before = [await dump(), await people()];
  await get(env, keys.lee);
  assert.deepEqual([await dump(), await people()], before);
  assert.deepEqual(before[1].lee, ["lee", "one", "three", "two"].map(mail));
  assert.deepEqual(before[1].max, [mail("four"), mail("max")]);
  assert.deepEqual(before[1].one, [mail("one")]);
});
