import { readFileSync } from "node:fs";
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";

const migrations = new URL("../migrations/", import.meta.url);
const migration = (name) => readFileSync(new URL(name, migrations), "utf8");
const instant = "2026-01-01T00:00:00Z";

function addUser(db, email, role, disabled = 0) {
  return db.prepare("INSERT INTO users (email, role, created_at, disabled) VALUES (?, ?, ?, ?)")
    .bind(email, role, instant, disabled).run();
}

test("team migration preserves existing roles, assignments and watch relationships", async () => {
  const db = new FakeD1();
  await db.exec(migration("0008_accounts_per_user.sql"));
  await db.exec(migration("0011_lead_watch.sql"));
  await addUser(db, "admin@example.test", "admin");
  await addUser(db, "lead-a@example.test", "team_lead");
  await addUser(db, "lead-b@example.test", "team_lead");
  await addUser(db, "buyer@example.test", "buyer");
  await addUser(db, "inactive@example.test", "buyer", 1);
  const watch = db.prepare("INSERT INTO lead_watch VALUES (?, ?, ?, ?, ?)");
  await watch.bind("lead-a@example.test", "buyer@example.test", "lead-a@example.test", instant, null).run();
  await watch.bind("lead-b@example.test", "buyer@example.test", "lead-b@example.test", instant, null).run();
  await watch.bind("lead-a@example.test", "inactive@example.test", "lead-a@example.test", instant, instant).run();
  await db.prepare("INSERT INTO account_assignments (user_email, account_name, assigned_at) VALUES (?, ?, ?)")
    .bind("buyer@example.test", "Synthetic account", instant).run();

  const users = db.prepare("SELECT * FROM users ORDER BY email");
  const assignments = db.prepare("SELECT * FROM account_assignments ORDER BY user_email, account_name");
  const watches = db.prepare("SELECT * FROM lead_watch ORDER BY lead_email, buyer_email");
  const before = await Promise.all([users.all(), assignments.all(), watches.all()]);

  await db.exec(migration("0014_teams.sql"));

  assert.deepEqual(await Promise.all([users.all(), assignments.all(), watches.all()]), before);
  assert.deepEqual((await db.prepare("SELECT * FROM teams").all()).results, []);
  assert.deepEqual((await db.prepare("SELECT * FROM team_memberships").all()).results, []);
});

test("one identity can hold explicit roles in multiple teams without changing its Hub role", async () => {
  const db = new FakeD1().applyMigrations(migrations);
  const email = "lead@example.test";
  const buyer = "buyer@example.test";
  await addUser(db, email, "team_lead");
  await addUser(db, buyer, "buyer");
  const team = db.prepare("INSERT INTO teams (id, name, created_at) VALUES (?, ?, ?)");
  await team.bind("team-a", "Alpha", instant).run();
  await team.bind("team-b", "Beta", instant).run();
  const membership = db.prepare(
    "INSERT INTO team_memberships (team_id, user_email, team_role, added_at) VALUES (?, ?, ?, ?)",
  );
  await membership.bind("team-a", email, "lead", instant).run();
  await membership.bind("team-b", email, "member", instant).run();
  await membership.bind("team-a", buyer, "member", instant).run();
  await membership.bind("team-b", buyer, "member", instant).run();

  await assert.rejects(membership.bind("team-a", email, "member", instant).run(), /UNIQUE/);
  await db.prepare("UPDATE team_memberships SET removed_at = ? WHERE team_id = ? AND user_email = ?")
    .bind(instant, "team-b", email).run();
  const memberships = await db.prepare(
    "SELECT team_id, team_role, removed_at FROM team_memberships WHERE user_email = ? ORDER BY team_id",
  ).bind(email).all();
  assert.deepEqual(memberships.results, [
    { team_id: "team-a", team_role: "lead", removed_at: null },
    { team_id: "team-b", team_role: "member", removed_at: instant },
  ]);
  assert.equal(await db.prepare("SELECT role FROM users WHERE email = ?").bind(email).first("role"), "team_lead");
  const buyerTeams = await db.prepare(
    "SELECT team_id FROM team_memberships WHERE user_email = ? AND removed_at IS NULL ORDER BY team_id",
  ).bind(buyer).all();
  assert.deepEqual(buyerTeams.results, [{ team_id: "team-a" }, { team_id: "team-b" }]);
});

test("team memberships require known IDs and an explicit team role", async () => {
  const db = new FakeD1().applyMigrations(migrations);
  const email = "buyer@example.test";
  await addUser(db, email, "buyer");
  await db.prepare("INSERT INTO teams (id, name, created_at) VALUES (?, ?, ?)")
    .bind("team-a", "Alpha", instant).run();
  const membership = db.prepare(
    "INSERT INTO team_memberships (team_id, user_email, team_role, added_at) VALUES (?, ?, ?, ?)",
  );
  await assert.rejects(membership.bind("missing", email, "member", instant).run(), /FOREIGN KEY/);
  await assert.rejects(membership.bind("team-a", "missing@example.test", "member", instant).run(), /FOREIGN KEY/);
  await assert.rejects(membership.bind("team-a", email, "admin", instant).run(), /CHECK/);
  await assert.rejects(membership.bind("team-a", email, null, instant).run(), /NOT NULL/);
});
