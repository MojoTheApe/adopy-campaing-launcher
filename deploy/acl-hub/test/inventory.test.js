import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import worker from "../src/index.js";
import { makeUserKey } from "../src/users.js";
import { FakeD1 } from "./fake-d1.js";
import accountNameRules from "../../../config/account_name_rules.json" with { type: "json" };

const admin = "admin@example.test";
const buyer = "buyer@example.test";
const other = "other@example.test";
const sourceAt = "2025-01-01T00:00:00.000Z";
const row = (name, id, owner = buyer, extra = {}) => ({ source: "desktop_map", account_name: name,
  owner, ad_account_id: id, profile_id: `profile-${name}`, scope: "operational", binding_verified: true, ...extra });
const plan = (rows, id = "review-one") => ({ plan_id: id, source_at: sourceAt, rows });
const migrations = new URL("../migrations/", import.meta.url);
const inventoryMigration = "0015_inventory_imports.sql";
async function fixture(beforeMigration = false) {
  const db = new FakeD1();
  for (const name of readdirSync(migrations).filter((name) => name.endsWith(".sql")).sort()) {
    if (!beforeMigration || name !== inventoryMigration) db.raw.exec(readFileSync(new URL(name, migrations), "utf8"));
  }
  const env = { DB: db,
    USER_KEY_SECRET: "synthetic-user-key", OWNER_KEY: "synthetic-owner-key" };
  const keys = {};
  for (const [email, role] of [[admin, "admin"], [buyer, "buyer"], [other, "buyer"]]) {
    await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, ?, 't')").bind(email, role).run();
    keys[email] = (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
  }
  await env.DB.prepare("INSERT INTO teams (id, name, created_at) VALUES ('team-a', 'Team A', 't')").run();
  await env.DB.prepare("INSERT INTO team_memberships (team_id, user_email, team_role, added_at) VALUES ('team-a', ?, 'member', 't')").bind(buyer).run();
  const call = (path, body, key = keys[admin], method = "POST") => worker.fetch(new Request(`https://hub.example.test${path}`, {
    method, headers: { Authorization: `Bearer ${key}` }, body: body === undefined ? undefined : JSON.stringify(body),
  }), env);
  const preview = (body, key) => call("/api/inventory/reconcile", body, key);
  const apply = (body, key) => call("/api/inventory/import", body, key);
  const addExisting = (email, name, id, removed = null) => env.DB.prepare(`INSERT INTO account_assignments
    (user_email, account_name, ad_account_id, profile_id, assigned_at, assigned_by, removed_at, page_name)
    VALUES (?, ?, ?, ?, 'old', 'seed', ?, 'existing metadata')`).bind(email, name, id, `profile-${name}`, removed).run();
  const all = async (table = "account_assignments") => (await env.DB.prepare(`SELECT * FROM ${table}`).all()).results;
  return { env, keys, call, preview, apply, addExisting, all };
}

test("read-only reconciliation identifies source, hub, and ambiguous ownership without disclosing identifiers", async () => {
  const f = await fixture();
  await f.addExisting(buyer, "existing", "act_100");
  await f.addExisting(other, "retired", "200", "removed");
  const rows = [row("new", "300"), row("existing", "100"), row("alias", "100"), row("retired", "200"),
    row("missing", ""), row("unbound", "400", buyer, { profile_id: "" }), row("unknown", "500", null),
    row("profileonly", "600", buyer, { source: "profile_mapping" }), row("conflict", "100", other)];
  const before = await f.all();
  const res = await f.preview(plan(rows));
  assert.equal(res.status, 200);
  const report = await res.json();
  assert.deepEqual(report.rows.map((r) => r.status), ["eligible", "source_alias_requires_review", "source_alias_requires_review",
    "removed_requires_review", "missing_or_invalid_id", "invalid_profile_binding", "unassigned", "ownership_unverified", "source_alias_requires_review"]);
  assert.equal(report.before.total, 1);
  assert.equal(report.after.total, 2);
  assert.equal(Object.values(report.after.teams)[0], 2);
  assert.deepEqual(report.hub.map((r) => r.status), ["matched", "removed"]);
  assert.ok(!JSON.stringify(report).includes(buyer));
  assert.ok(!JSON.stringify(report).includes("existing metadata"));
  assert.deepEqual(await f.all(), before);
  assert.deepEqual(await f.all("inventory_imports"), []);
});

test("requires current named admin; refuses extra fields and unresolved selection", async () => {
  const f = await fixture();
  const body = plan([row("new", "300"), row("unknown", "500", null)]);
  assert.equal((await f.preview(body, f.env.OWNER_KEY)).status, 401);
  assert.equal((await f.preview(body, f.keys[buyer])).status, 403);
  assert.equal((await f.preview(plan([row("new", "300", buyer, { proxy_password: "excluded" })]))).status, 400);
  const preview = (await (await f.preview(body)).json()).preview;
  assert.equal((await f.apply({ ...body, preview, selected: [1] })).status, 409);
  assert.deepEqual(await f.all(), []);
});

test("unreviewed hidden, local-only and profile binding rows remain excluded", async () => {
  const f = await fixture();
  const body = plan([row("hidden", "100", buyer, { scope: "hidden" }), row("local", "200", buyer, { scope: "local_only" }),
    row("unverified", "300", buyer, { binding_verified: false }), row("unknown", "400", buyer, { scope: "unknown" })]);
  const result = await (await f.preview(body)).json();
  assert.deepEqual(result.rows.map((r) => r.status), ["scope_requires_review", "scope_requires_review", "binding_unverified", "scope_requires_review"]);
  assert.equal((await f.apply({ ...body, preview: result.preview, selected: [0] })).status, 409);
  assert.deepEqual(await f.all(), []);
});

test("known name aliases and changed profile folder bindings do not create a second assignment", async () => {
  const f = await fixture();
  const [first, second] = accountNameRules.rules[0].prefixes;
  const name = `${first}Synthetic123`;
  await f.addExisting(buyer, name, "100");
  const body = plan([row(`${second}Synthetic123`, "200"), row("other-name", "300", other, {
    profile_id: `profile-${name}`, folder_id: "changed-folder",
  })]);
  const result = await (await f.preview(body)).json();
  assert.deepEqual(result.rows.map((r) => r.status), ["ownership_or_identity_conflict", "ownership_or_identity_conflict"]);
  assert.equal((await f.apply({ ...body, preview: result.preview, selected: [0, 1] })).status, 409);
  assert.equal((await f.all()).length, 1);
});

test("selected import preserves history, metadata, settings and legacy account read; replay is durable", async () => {
  const f = await fixture();
  await f.addExisting(buyer, "existing", "100");
  await f.addExisting(other, "retired", "200", "removed");
  await f.env.DB.prepare("INSERT INTO user_hidden (user_email, account_name, hidden, updated_at) VALUES (?, 'existing', 1, 'old')").bind(buyer).run();
  await f.env.DB.prepare("INSERT INTO user_links (user_email, account_name, kind, value, updated_at) VALUES (?, 'existing', 'asset', 'old-asset', 'old')").bind(buyer).run();
  const old = await f.all();
  const hidden = await f.all("user_hidden");
  const links = await f.all("user_links");
  const body = plan([row("new", "act_300"), row("existing", "100"), row("retired", "200")]);
  const report = await (await f.preview(body)).json();
  assert.deepEqual(report.rows.map((r) => r.status), ["eligible", "already_assigned", "removed_requires_review"]);
  const request = { ...body, preview: report.preview, selected: [0] };
  const applied = await f.apply(request);
  assert.equal(applied.status, 200);
  assert.equal((await applied.json()).applied, 1);
  assert.deepEqual((await f.all()).slice(0, 2), old);
  assert.deepEqual(await f.all("user_hidden"), hidden);
  assert.deepEqual(await f.all("user_links"), links);
  assert.equal((await f.all("assignment_log")).length, 1);
  assert.equal((await f.all("inventory_imports")).length, 1);
  assert.equal((await (await f.apply(request)).json()).replayed, true);
  assert.equal((await f.apply({ ...request, selected: [] })).status, 409);
  assert.equal((await f.all()).length, 3);
  const read = await f.call("/v1/my-accounts", undefined, f.keys[buyer], "GET");
  assert.equal(read.status, 200);
  assert.equal((await read.json()).accounts.find((account) => account.account_name === "new").ad_account_id, "300");
  const seed = await f.call("/v1/my-accounts/seed", { rows: [{ account_name: "seeded" }] }, f.keys[other]);
  assert.equal(seed.status, 409); // A soft-removed row still prevents first sign-in seeding.
});

test("additive migration preserves pre-existing account rows, settings, teams and legacy seed behavior", async () => {
  const f = await fixture(true);
  const fresh = "fresh@example.test";
  await f.env.DB.prepare("INSERT INTO users (email, created_at) VALUES (?, 'old')").bind(fresh).run();
  const freshKey = (await makeUserKey(f.env, fresh, Math.floor(Date.now() / 1000))).key;
  await f.addExisting(buyer, "existing", "100");
  await f.addExisting(other, "retired", "200", "removed");
  await f.env.DB.prepare("INSERT INTO user_hidden (user_email, account_name, hidden, updated_at) VALUES (?, 'existing', 1, 'old')").bind(buyer).run();
  const tables = ["account_assignments", "users", "teams", "team_memberships", "user_hidden", "user_links", "assignment_log"];
  const before = await Promise.all(tables.map((name) => f.all(name)));
  f.env.DB.raw.exec(readFileSync(new URL(inventoryMigration, migrations), "utf8"));
  assert.deepEqual(await Promise.all(tables.map((name) => f.all(name))), before);
  const seed = await f.call("/v1/my-accounts/seed", { rows: [{ account_name: "seeded", ad_account_id: "500" }] }, freshKey);
  assert.equal(seed.status, 200);
  assert.equal((await seed.json()).seeded, 1);
  const read = await f.call("/v1/my-accounts", undefined, freshKey, "GET");
  assert.equal((await read.json()).accounts[0].account_name, "seeded");
});

test("interrupted transaction rolls back assignments/audit/receipt; identical retry succeeds", async () => {
  const f = await fixture();
  const body = plan([row("first", "100"), row("second", "200")]);
  const request = { ...body, preview: (await (await f.preview(body)).json()).preview, selected: [0, 1] };
  await f.env.DB.exec("CREATE TRIGGER test_interrupt BEFORE INSERT ON account_assignments WHEN NEW.account_name = 'second' BEGIN SELECT RAISE(ABORT, 'synthetic interruption'); END;");
  assert.equal((await f.apply(request)).status, 409);
  assert.deepEqual(await f.all(), []);
  assert.deepEqual(await f.all("assignment_log"), []);
  assert.deepEqual(await f.all("inventory_imports"), []);
  await f.env.DB.exec("DROP TRIGGER test_interrupt;");
  assert.equal((await f.apply(request)).status, 200);
  assert.equal((await f.all()).length, 2);
});

test("stale previews cannot race existing assignment or admin revocation", async () => {
  const f = await fixture();
  const body = plan([row("new", "100")]);
  const request = { ...body, preview: (await (await f.preview(body)).json()).preview, selected: [0] };
  const batch = f.env.DB.batch.bind(f.env.DB);
  f.env.DB.batch = async (statements) => {
    if (statements.length === 4 && statements[0].sql.startsWith("SELECT CASE")) {
      await f.addExisting(other, "racing", "100");
    }
    return batch(statements);
  };
  assert.equal((await f.apply(request)).status, 409);
  assert.equal((await f.all()).length, 1);
  assert.deepEqual(await f.all("inventory_imports"), []);
  await f.env.DB.prepare("UPDATE users SET role = 'buyer' WHERE email = ?").bind(admin).run();
  assert.equal((await f.preview(body)).status, 403);
  assert.equal((await f.apply(request)).status, 403);
});

test("team archive invalidates the count preview and preserves explicit operational ownership", async () => {
  const f = await fixture();
  const body = plan([row("new", "100")]);
  const before = await (await f.preview(body)).json();
  assert.equal(Object.values(before.after.teams)[0], 1);
  await f.env.DB.prepare("UPDATE teams SET archived_at = 'archived' WHERE id = 'team-a'").run();
  assert.equal((await f.apply({ ...body, preview: before.preview, selected: [0] })).status, 409);
  const fresh = await (await f.preview(body)).json();
  assert.deepEqual(fresh.after.teams, { unassigned: 1 });
  assert.equal((await f.apply({ ...body, preview: fresh.preview, selected: [0] })).status, 200);
  assert.equal((await f.all())[0].user_email, buyer);
});

test("full reconciliation catches duplicates across bounded import selections", async () => {
  const f = await fixture();
  const rows = Array.from({ length: 22 }, (_, index) => row(`account-${index}`, String(100 + index)));
  rows[21] = row("alias", "100");
  const body = plan(rows);
  const preview = await (await f.preview(body)).json();
  assert.equal(preview.rows[0].status, "source_alias_requires_review");
  assert.equal(preview.rows[21].status, "source_alias_requires_review");
  assert.equal(preview.rows.filter((r) => r.status === "eligible").length, 20);
  assert.equal((await f.apply({ ...body, preview: preview.preview, selected: rows.slice(0, 21).map((_, index) => index) })).status, 400);
  assert.equal((await f.apply({ ...body, preview: preview.preview, selected: rows.slice(1, 21).map((_, index) => index + 1) })).status, 200);
  assert.equal((await f.all()).length, 20);
});
