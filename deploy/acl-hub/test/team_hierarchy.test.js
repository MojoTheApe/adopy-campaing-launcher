import { test } from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.js";
import { makeUserKey } from "../src/users.js";
import { FakeD1 } from "./fake-d1.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const SECRET = ["user", "secret", "x".repeat(20)].join("_");
const OWNER = ["owner", "secret", "y".repeat(20)].join("_");
const ADMIN_A = "admin-a@example.test";
const ADMIN_B = "admin-b@example.test";
const ADMIN_C = "admin-c@example.test";
const LEAD_A = "lead-a@example.test";
const LEAD_B = "lead-b@example.test";
const BUYER_A = "buyer-a@example.test";
const BUYER_B = "buyer-b@example.test";
const SHARED = "buyer-shared@example.test";
const UNASSIGNED = "unassigned@example.test";
const DISABLED = "disabled@example.test";

async function company() {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), USER_KEY_SECRET: SECRET, OWNER_KEY: OWNER };
  const keys = {};
  for (const [email, role, disabled = 0] of [
    [ADMIN_A, "admin"], [ADMIN_B, "admin"], [ADMIN_C, "admin"],
    [LEAD_A, "team_lead"], [LEAD_B, "team_lead"], [BUYER_A, "buyer"], [BUYER_B, "buyer"],
    [SHARED, "buyer"], [UNASSIGNED, "buyer"], [DISABLED, "buyer", 1],
  ]) {
    await env.DB.prepare("INSERT INTO users (email, role, disabled, created_at) VALUES (?, ?, ?, 't')")
      .bind(email, role, disabled).run();
    keys[email] = (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
  }
  return { env, keys };
}

const call = (env, method, path, key, body) => worker.fetch(new Request("https://hub" + path, {
  method, headers: key ? { Authorization: "Bearer " + key } : {},
  body: body === undefined ? undefined : JSON.stringify(body),
}), env);
const members = (...rows) => rows.map(([email, team_role]) => ({ email, team_role }));
const plan = (id, name, assign, dry_run = false, remove = []) => ({ id, name, assign, remove, dry_run });
const update = (env, key, body) => call(env, "POST", "/api/teams/memberships", key, body);
async function seeded() {
  const { env, keys } = await company();
  const alpha = plan("alpha", "Alpha", members([LEAD_A, "lead"], [BUYER_A, "member"], [SHARED, "member"]));
  const beta = plan("beta", "Beta", members([LEAD_B, "lead"], [BUYER_B, "member"], [SHARED, "member"]));
  for (const [admin, body] of [[ADMIN_A, alpha], [ADMIN_B, beta]]) {
    const response = await update(env, keys[admin], body);
    assert.equal(response.status, 200);
    assert.equal((await response.json()).changed, 4);
  }
  return { env, keys };
}
const hierarchy = async (env, key) => {
  const res = await call(env, "GET", "/v1/teams", key);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("cache-control"), "no-store");
  return res.json();
};

test("all admins have equal scope, leads have own team, buyers have self only", async () => {
  const { env, keys } = await seeded();
  const admin = await hierarchy(env, keys[ADMIN_A]);
  assert.deepEqual(admin, await hierarchy(env, keys[ADMIN_B]));
  assert.deepEqual(admin, await hierarchy(env, keys[ADMIN_C]));
  assert.deepEqual(admin.teams.map((t) => t.id), ["alpha", "beta"]);
  assert.equal(admin.users.find((u) => u.email === UNASSIGNED).assigned, false);
  assert.equal(admin.users.find((u) => u.email === DISABLED).active, false);
  const leadA = await hierarchy(env, keys[LEAD_A]);
  assert.deepEqual(leadA.teams.map((t) => t.id), ["alpha"]);
  assert.deepEqual(leadA.teams[0].members.map((m) => m.email), [LEAD_A, BUYER_A, SHARED]);
  const leadB = await hierarchy(env, keys[LEAD_B]);
  assert.deepEqual(leadB.teams.map((t) => t.id), ["beta"]);
  assert.deepEqual(leadB.teams[0].members.map((m) => m.email), [LEAD_B, BUYER_B, SHARED]);
  const buyer = await hierarchy(env, keys[SHARED]);
  assert.deepEqual(buyer.teams.map((t) => t.id), ["alpha", "beta"]);
  assert.deepEqual(buyer.teams.map((t) => t.members.map((m) => m.email)), [[SHARED], [SHARED]]);
  assert.deepEqual(buyer.users.map((u) => u.email), [SHARED]);
  assert.equal((await call(env, "GET", "/v1/teams", keys[DISABLED])).status, 401);
  assert.equal((await call(env, "GET", "/v1/teams", OWNER)).status, 401);
});

test("dry-run reports exact changes, confirmed apply is idempotent and auditable", async () => {
  const { env, keys } = await company();
  const change = plan("alpha", "Alpha", members([LEAD_A, "lead"], [BUYER_A, "member"]), true);
  const preview = await (await update(env, keys[ADMIN_B], change)).json();
  assert.deepEqual(preview.actions.map((a) => a.action), ["team_create", "member_set", "member_set"]);
  assert.equal(await env.DB.prepare("SELECT count(*) AS n FROM teams").first("n"), 0);
  assert.equal(await env.DB.prepare("SELECT count(*) AS n FROM team_audit").first("n"), 0);
  const applied = await (await update(env, keys[ADMIN_B], { ...change, dry_run: false })).json();
  assert.equal(applied.changed, 3);
  assert.equal((await (await update(env, keys[ADMIN_B], { ...change, dry_run: false })).json()).changed, 0);
  const events = (await env.DB.prepare("SELECT action, actor_email FROM team_audit ORDER BY id").all()).results;
  assert.deepEqual(events.map((e) => e.action), ["team_create", "member_set", "member_set"]);
  assert.ok(events.every((e) => e.actor_email === ADMIN_B));
});

test("write permission, disabled and invalid membership checks fail closed", async () => {
  const { env, keys } = await company();
  const valid = plan("alpha", "Alpha", members([LEAD_A, "lead"]));
  for (const key of [keys[LEAD_A], keys[BUYER_A]]) {
    assert.equal((await update(env, key, valid)).status, 403);
  }
  assert.equal((await update(env, OWNER, valid)).status, 401);
  for (const bad of [members([BUYER_A, "lead"]), members([DISABLED, "member"]), members([ADMIN_A, "member"])]) {
    assert.equal((await update(env, keys[ADMIN_A], { ...valid, assign: bad })).status, 400);
  }
  assert.equal(await env.DB.prepare("SELECT count(*) AS n FROM teams").first("n"), 0);
  await env.DB.prepare("UPDATE users SET role = 'buyer' WHERE email = ?").bind(ADMIN_A).run();
  assert.equal((await update(env, keys[ADMIN_A], valid)).status, 403);
});

test("membership removal and global role change revoke explicit scope while retaining history", async () => {
  const { env, keys } = await seeded();
  const remove = plan("alpha", "Alpha", [], false, [SHARED]);
  assert.equal((await (await update(env, keys[ADMIN_C], remove)).json()).changed, 1);
  assert.equal((await (await update(env, keys[ADMIN_C], remove)).json()).changed, 0);
  assert.deepEqual((await hierarchy(env, keys[SHARED])).teams.map((t) => t.id), ["beta"]);
  const record = await env.DB.prepare("SELECT removed_at FROM team_memberships WHERE team_id = 'alpha' AND user_email = ?")
    .bind(SHARED).first();
  assert.ok(record.removed_at);
  const demotion = await call(env, "POST", "/api/users/role", keys[ADMIN_B], { email: LEAD_A, role: "buyer" });
  assert.equal(demotion.status, 200);
  assert.deepEqual((await hierarchy(env, keys[LEAD_A])).teams, []);
  const roleAudit = await env.DB.prepare("SELECT actor_email, user_email, old_value, new_value FROM team_audit WHERE action = 'role_change'").first();
  assert.deepEqual(roleAudit, { actor_email: ADMIN_B, user_email: LEAD_A, old_value: "team_lead", new_value: "buyer" });
  assert.ok(await env.DB.prepare("SELECT * FROM team_memberships WHERE team_id = 'alpha' AND user_email = ?").bind(LEAD_A).first());
});

test("legacy mapping preview preserves watch edges, identifies unresolved relationships and never grants access", async () => {
  const { env, keys } = await seeded();
  const watch = env.DB.prepare("INSERT INTO lead_watch VALUES (?, ?, ?, 't', ?)");
  await watch.bind(LEAD_A, SHARED, LEAD_A, null).run();
  await watch.bind(LEAD_B, SHARED, LEAD_B, null).run();
  await watch.bind(LEAD_A, BUYER_B, LEAD_A, null).run();
  await watch.bind(LEAD_A, UNASSIGNED, LEAD_A, "t").run();
  await watch.bind(LEAD_B, DISABLED, LEAD_B, null).run();
  const get = () => call(env, "GET", "/api/teams/migration-preview", keys[ADMIN_A]);
  const before = await env.DB.prepare("SELECT * FROM lead_watch ORDER BY lead_email, buyer_email").all();
  const result = await (await get()).json();
  assert.equal(result.relationships.length, 5);
  assert.deepEqual(result.relationships.map((r) => r.status).sort(), ["inactive", "removed", "represented", "represented", "unmapped"]);
  assert.equal((await call(env, "GET", "/api/teams/migration-preview", keys[LEAD_A])).status, 403);
  assert.deepEqual((await hierarchy(env, keys[LEAD_A])).teams[0].members.map((m) => m.email), [LEAD_A, BUYER_A, SHARED]);
  assert.deepEqual(await env.DB.prepare("SELECT * FROM lead_watch ORDER BY lead_email, buyer_email").all(), before);
});

test("failed membership write rolls back the team, memberships and audit together", async () => {
  const { env, keys } = await company();
  await env.DB.exec("CREATE TRIGGER synthetic_failure BEFORE INSERT ON team_memberships "
    + "WHEN NEW.team_role = 'member' BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END");
  const body = plan("alpha", "Alpha", members([LEAD_A, "lead"], [BUYER_A, "member"]));
  assert.equal((await update(env, keys[ADMIN_A], body)).status, 503);
  for (const table of ["teams", "team_memberships", "team_audit"]) {
    assert.equal(await env.DB.prepare("SELECT count(*) AS n FROM " + table).first("n"), 0);
  }
});

test("revocation between preview and write blocks the entire mutation", async () => {
  const { env, keys } = await company();
  const originalBatch = env.DB.batch.bind(env.DB);
  env.DB.batch = async (statements) => {
    if (statements.some((s) => s.sql.startsWith("INSERT INTO team_audit"))) {
      await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(ADMIN_A).run();
    }
    return originalBatch(statements);
  };
  const body = plan("alpha", "Alpha", members([LEAD_A, "lead"]));
  assert.equal((await update(env, keys[ADMIN_A], body)).status, 403);
  for (const table of ["teams", "team_memberships", "team_audit"]) {
    assert.equal(await env.DB.prepare("SELECT count(*) AS n FROM " + table).first("n"), 0);
  }
});

test("role audit records the separate service owner and omits unchanged role writes", async () => {
  const { env } = await company();
  const body = { email: BUYER_A, role: "team_lead" };
  assert.equal((await call(env, "POST", "/api/users/role", OWNER, body)).status, 200);
  assert.equal((await call(env, "POST", "/api/users/role", OWNER, body)).status, 200);
  const events = (await env.DB.prepare("SELECT actor_email, old_value, new_value FROM team_audit").all()).results;
  assert.deepEqual(events, [{ actor_email: "owner", old_value: "buyer", new_value: "team_lead" }]);
});

test("archived team history stays visible only to admin", async () => {
  const { env, keys } = await seeded();
  await env.DB.prepare("UPDATE teams SET archived_at = 't' WHERE id = 'alpha'").run();
  assert.deepEqual((await hierarchy(env, keys[LEAD_A])).teams, []);
  assert.deepEqual((await hierarchy(env, keys[SHARED])).teams.map((t) => t.id), ["beta"]);
  const team = (await hierarchy(env, keys[ADMIN_A])).teams[0];
  assert.equal(team.archived_at, "t");
  assert.ok(team.members.every((m) => !m.active));
  assert.equal((await update(env, keys[ADMIN_A], plan("alpha", "Alpha", []))).status, 409);
});

test("role and disabled-state round trips require explicit membership regrant", async () => {
  const { env, keys } = await seeded();
  for (const role of ["buyer", "team_lead"]) {
    const response = await call(env, "POST", "/api/users/role", keys[ADMIN_A], { email: LEAD_A, role });
    assert.equal(response.status, 200);
  }
  assert.deepEqual((await hierarchy(env, keys[LEAD_A])).teams, []);
  for (const disabled of [1, 0]) {
    await env.DB.prepare("UPDATE users SET disabled = ? WHERE email = ?").bind(disabled, SHARED).run();
  }
  assert.deepEqual((await hierarchy(env, keys[SHARED])).teams, []);
  const revoked = (await env.DB.prepare(
    "SELECT team_id, user_email, removed_at FROM team_memberships WHERE user_email IN (?, ?) ORDER BY team_id, user_email",
  ).bind(LEAD_A, SHARED).all()).results;
  assert.equal(revoked.length, 3);
  assert.ok(revoked.every((m) => m.removed_at));
  const audits = (await env.DB.prepare(
    "SELECT actor_email, old_value FROM team_audit WHERE action = 'member_revoke' ORDER BY id",
  ).all()).results;
  assert.deepEqual(audits, [
    { actor_email: "system", old_value: "lead" },
    { actor_email: "system", old_value: "member" },
    { actor_email: "system", old_value: "member" },
  ]);
  const restore = plan("alpha", "Alpha", members([LEAD_A, "lead"], [SHARED, "member"]));
  assert.equal((await (await update(env, keys[ADMIN_B], restore)).json()).changed, 2);
  assert.deepEqual((await hierarchy(env, keys[LEAD_A])).teams.map((t) => t.id), ["alpha"]);
  assert.deepEqual((await hierarchy(env, keys[SHARED])).teams.map((t) => t.id), ["alpha"]);
});

test("admin responsibility is presentation only, with equal scope and no non-admin exposure", async () => {
  const { env, keys } = await seeded();
  assert.equal((await update(env, keys[ADMIN_A], plan("alpha", "Alpha", members([ADMIN_A, "responsible_admin"])))).status, 200);
  assert.equal((await update(env, keys[ADMIN_B], plan("beta", "Beta", members([ADMIN_B, "responsible_admin"])))).status, 200);
  const view = await hierarchy(env, keys[ADMIN_A]);
  assert.deepEqual(view, await hierarchy(env, keys[ADMIN_B]));
  assert.deepEqual(view, await hierarchy(env, keys[ADMIN_C]));
  assert.deepEqual(view.teams.map((t) => t.responsible_admins.map((m) => m.email)), [[ADMIN_A], [ADMIN_B]]);
  assert.equal(view.users.find((u) => u.email === ADMIN_C).assigned, false);
  for (const key of [keys[LEAD_A], keys[SHARED]]) {
    const data = await hierarchy(env, key);
    assert.ok(data.teams.every((team) => team.responsible_admins.length === 0));
    assert.ok(!JSON.stringify(data).includes(ADMIN_A));
    assert.ok(!JSON.stringify(data).includes(ADMIN_B));
  }
  assert.equal((await update(env, keys[ADMIN_C], plan("alpha", "Alpha", members([BUYER_A, "responsible_admin"])))).status, 400);
  for (const role of ["buyer", "admin"]) {
    assert.equal((await call(env, "POST", "/api/users/role", keys[ADMIN_C], { email: ADMIN_A, role })).status, 200);
  }
  const restored = await hierarchy(env, keys[ADMIN_A]);
  assert.equal(restored.teams.length, 2);
  assert.equal(restored.teams[0].responsible_admins[0].active, false);
});
