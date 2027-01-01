// Схема D1, поддельная D1 и роутер. Запуск: cd deploy/acl-hub && node --test
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);

test("migration creates all tables", async () => {
  const db = new FakeD1(); db.applyMigrations(MIGRATIONS);
  const { results } = await db.prepare("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").all();
  // Assert this additive migration independently so the baseline inventory remains strict.
  assert.equal(results.filter((r) => r.name === "operational_assignment_receipts").length, 1);
  results.splice(results.findIndex((r) => r.name === "operational_assignment_receipts"), 1);
  const names = results.map((r) => r.name).filter((n) => !n.startsWith("sqlite_"));
  assert.deepEqual(names, ["access_revision", "account_assignments", "account_snapshots", "alert_log", "assignment_binding_log", "assignment_log", "bi_accounts", "bi_cm", "bi_ftd", "bi_loads", "bot_state", "build_records", "events", "failure_hints", "hidden_conversion", "hidden_conversion_backup", "inventory_imports", "inventory_revision", "jcloud_cards", "jcloud_catalog_pages", "jcloud_catalogs", "jcloud_limits", "jobs", "lead_watch", "legacy_segments", "machines", "mutes", "operational_state_events", "profile_commands", "profile_devices", "profile_ownership", "profile_ownership_audit", "runs", "task_requests", "team_audit", "team_memberships", "teams", "tokens", "user_hidden", "user_links", "users"]);
});

// ACL-3249: журнал назначений — колонки, допустимые действия и индексы для фильтров чтения.
test("assignment_log: columns, allowed actions, indexes", async () => {
  const db = new FakeD1(); db.applyMigrations(MIGRATIONS);
  const cols = (await db.prepare("SELECT name, \"notnull\" AS nn FROM pragma_table_info('assignment_log') ORDER BY cid").all())
    .results.map((c) => `${c.name}${c.nn ? "!" : ""}`);
  assert.deepEqual(cols, ["id", "at!", "actor_email!", "action!", "user_email!", "account_name", "lead_email", "extra"]);
  const ins = (action) => db.prepare("INSERT INTO assignment_log (at, actor_email, action, user_email) VALUES ('t', 'a', ?, 'u')")
    .bind(action).run();
  for (const a of ["add", "remove", "self_add", "transfer", "watch_add", "watch_remove"]) await ins(a);
  await assert.rejects(ins("delete"), /CHECK/);
  const idx = (await db.prepare("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='assignment_log' ORDER BY name")
    .all()).results.map((r) => r.name);
  assert.deepEqual(idx, ["idx_assignment_log_account", "idx_assignment_log_from", "idx_assignment_log_lead",
    "idx_assignment_log_user"]);
  // имя аккаунта без учёта регистра, как в account_assignments
  await db.prepare("INSERT INTO assignment_log (at, actor_email, action, user_email, account_name) VALUES ('t', 'a', 'add', 'u', 'Acc9')").run();
  assert.equal((await db.prepare("SELECT count(*) AS n FROM assignment_log WHERE account_name = 'acc9'").first()).n, 1);
});

test("batch rolls back on error", async () => {
  const db = new FakeD1(); db.applyMigrations(MIGRATIONS);
  const ins = (id) => db.prepare("INSERT INTO events (event_id, type, ts, received_at, payload) VALUES (?, 't', 'x', 'x', '{}')").bind(id);
  await assert.rejects(db.batch([ins("a"), ins("a")]));
  const row = await db.prepare("SELECT count(*) AS n FROM events").first();
  assert.equal(row.n, 0);
});

test("run reports changes and first returns null when empty", async () => {
  const db = new FakeD1(); db.applyMigrations(MIGRATIONS);
  const r = await db.prepare("INSERT OR IGNORE INTO tokens VALUES (?, ?)").bind("s", 1).run();
  assert.equal(r.meta.changes, 1);
  const again = await db.prepare("INSERT OR IGNORE INTO tokens VALUES (?, ?)").bind("s", 1).run();
  assert.equal(again.meta.changes, 0);
  assert.equal(await db.prepare("SELECT * FROM jobs").first(), null);
});

test("unknown path is 404", async () => {
  const db = new FakeD1(); db.applyMigrations(MIGRATIONS);
  const res = await worker.fetch(new Request("https://h/nope"), { DB: db });
  assert.equal(res.status, 404);
  assert.deepEqual(await res.json(), { error: "not found" });
});

test("account_snapshots: one row per account and day, name without case, retention index on day", async () => {
  const db = new FakeD1(); db.applyMigrations(MIGRATIONS);
  const cols = (await db.prepare("PRAGMA table_info(account_snapshots)").all()).results;
  assert.deepEqual(cols.map((c) => c.name),
    ["account_name", "day", "state", "state_reason", "spend", "leads", "ftd", "currency", "user_email", "at"]);
  assert.deepEqual(cols.filter((c) => c.pk).sort((a, b) => a.pk - b.pk).map((c) => c.name), ["account_name", "day"]);
  assert.ok(!cols.some((c) => /proxy|tracking/.test(c.name)));
  const ins = db.prepare("INSERT INTO account_snapshots (account_name, day, state, user_email, at) VALUES (?, '2026-01-01', 'active', 'a@example.com', 'x')");
  await ins.bind("UA-1").run();
  await assert.rejects(ins.bind("ua-1").run());
  const idx = (await db.prepare("PRAGMA index_list(account_snapshots)").all()).results.map((i) => i.name);
  assert.ok(idx.includes("idx_account_snapshots_day"), idx.join(","));
});
