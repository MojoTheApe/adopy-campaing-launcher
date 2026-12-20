import { test } from "node:test";
import { randomUUID } from "node:crypto";
import assert from "node:assert/strict";
import worker from "../src/index.js";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import { pruneOperationalState } from "../src/operational_state.js";

const BUYER = "buyer@example.test", LEAD = "lead@example.test", ADMIN = "admin@example.test", OTHER = "other@example.test";
const APROFILE = randomUUID(), BPROFILE = randomUUID();
const JOB = randomUUID(), JOB2 = randomUUID();
const iso = (delta = 0) => new Date(Date.now() + delta).toISOString();
const precise = (value) => value.length === 24 ? value.slice(0, -1) + "000Z" : value;
const observation = (n) => String(n).padStart(32, "0");
const campaign = (id, status = "PAUSED") => ({ id, status, effective_status: status });

async function fixture() {
  const env = { DB: new FakeD1().applyMigrations(new URL("../migrations/", import.meta.url)),
    USER_KEY_SECRET: "synthetic-mapping-key", OWNER_KEY: "synthetic-owner-key" };
  const keys = {};
  for (const [email, role] of [[BUYER, "buyer"], [LEAD, "team_lead"], [ADMIN, "admin"], [OTHER, "buyer"]]) {
    await env.DB.prepare("INSERT INTO users (email,role,created_at) VALUES (?,?,?)").bind(email, role, iso()).run();
    keys[email] = (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
  }
  await env.DB.prepare("INSERT INTO teams (id,name,created_at) VALUES ('team','Team',?)").bind(iso()).run();
  await env.DB.prepare("INSERT INTO team_memberships (team_id,user_email,team_role,added_at) VALUES ('team',?,'lead',?)")
    .bind(LEAD, iso()).run();
  await env.DB.prepare("INSERT INTO team_memberships (team_id,user_email,team_role,added_at) VALUES ('team',?,'member',?)")
    .bind(BUYER, iso()).run();
  const add = (owner, name, id, profile, generation) => env.DB.prepare(`INSERT INTO account_assignments
    (user_email,account_name,ad_account_id,profile_id,multilogin_instance,folder_id,assigned_at)
    VALUES (?,?,?,?,'A','folder',?)`).bind(owner, name, id, profile, generation).run();
  await add(BUYER, "fixture account", "100", APROFILE, "generation-a");
  await add(OTHER, "other fixture", "200", BPROFILE, "generation-b");

  const call = (who, path, method = "GET", body = undefined, etag = undefined) => worker.fetch(new Request(`https://hub.example.test${path}`, {
    method, headers: { Authorization: `Bearer ${keys[who] || who}`, ...(etag ? {"If-None-Match": etag} : {}) },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  }), env);
  const accounts = async (who) => (await (await call(who, "/v1/operational-scope")).json()).accounts;
  const state = async (who) => {
    const response = await call(who, "/v1/operational-state");
    const data = await response.json();
    assert.equal(response.status, 200, JSON.stringify(data));
    return data.observations;
  };
  const write = (who, body) => call(who, "/v1/operational-state/events", "POST", body);
  return { env, add, call, accounts, state, write };
}

const event = (assignment, kind, id, revision, time, payload) => ({
  assignment_ref: assignment.assignment_ref, kind, correlation_id: id, revision, source_at: time, payload,
});
const complete = (assignment, id, at, campaigns) => event(assignment, "observation", observation(id), 1, at,
  { outcome: "complete", account_status: 1, campaigns });

test("authoritative same-binding snapshot is shared by buyer, lead and admin without cross-team leakage", async () => {
  const f = await fixture();
  const buyerAssignment = (await f.accounts(BUYER))[0], leadAssignment = (await f.accounts(LEAD))[0];
  assert.notEqual(buyerAssignment.assignment_ref, leadAssignment.assignment_ref);
  assert.equal(buyerAssignment.assigned_at, "generation-a");
  const original = complete(buyerAssignment, 1, iso(-1000), [campaign("501")]);
  assert.equal((await f.write(BUYER, original)).status, 200);
  const buyer = (await f.state(BUYER))[0], lead = (await f.state(LEAD))[0];
  const admin = (await f.state(ADMIN)).find((row) => row.canonical_id === "100");
  assert.deepEqual(buyer, lead);
  assert.deepEqual(buyer, admin);
  assert.equal(buyer.status, "ready");
  assert.equal(buyer.stale, false);
  assert.deepEqual(buyer.campaigns, [{ ...campaign("501"), desired_status: null, observed_at: precise(original.source_at) }]);
  assert.equal((await f.state(OTHER))[0].canonical_id, "200");
  assert.equal((await f.state(OTHER))[0].status, "unknown");
  assert.equal((await f.write(OTHER, original)).status, 403);
  assert.equal((await f.write(BUYER, { ...original, actor_email: LEAD })).status, 400);
  assert.equal((await f.call(f.env.OWNER_KEY, "/v1/operational-state")).status, 401);
  assert.equal((await f.call(OTHER, `/v1/operational-state/audit?binding_ref=${buyer.binding_ref}`)).status, 403);
  const audit = await (await f.call(LEAD, `/v1/operational-state/audit?binding_ref=${buyer.binding_ref}`)).json();
  assert.equal(audit.events[0].actor_email, BUYER);
  assert.ok(!("payload" in audit.events[0]) && !("body_digest" in audit.events[0]));
});

test("partial and failed reads preserve last good observations, duplicates and late events are stable", async () => {
  const f = await fixture(), row = (await f.accounts(BUYER))[0];
  const good = complete(row, 2, iso(-3000), [campaign("501")]);
  assert.deepEqual(await (await f.write(BUYER, good)).json(), { ok: true, duplicate: false });
  const first = (await f.state(BUYER))[0];
  assert.deepEqual(await (await f.write(BUYER, good)).json(), { ok: true, duplicate: true });
  assert.equal((await f.state(BUYER))[0].version, first.version);
  assert.equal((await f.write(BUYER, { ...good, payload: { ...good.payload, campaigns: [] } })).status, 409);
  const incomplete = event(row, "observation", observation(3), 1, iso(-1000),
    { outcome: "failed", account_status: null });
  assert.equal((await f.write(BUYER, incomplete)).status, 200);
  assert.equal((await f.write(BUYER, complete(row, 4, iso(-4000), [campaign("999")]))).status, 200);
  const current = (await f.state(BUYER))[0];
  assert.equal(current.status, "needs_attention");
  assert.equal(current.stale, true);
  assert.equal(current.observed_at, first.observed_at);
  assert.deepEqual(current.campaigns, first.campaigns);
  assert.ok(current.version > first.version);
  assert.equal(current.latest_attempt, "failed");
  const before = current.version;
  await pruneOperationalState(f.env, Date.now() + 31 * 86400000);
  const retained = (await f.state(BUYER))[0];
  assert.equal(retained.version, before);
  assert.deepEqual(retained.campaigns, first.campaigns);
  assert.equal((await f.write(BUYER, complete(row, 5, iso(), []))).status, 200);
  const recovered = (await f.state(BUYER))[0];
  assert.equal(recovered.status, "ready");
  assert.deepEqual(recovered.campaigns, []);
});

test("job revisions, current hold and verified Graph campaign observations combine deterministically", async () => {
  const f = await fixture(), row = (await f.accounts(BUYER))[0];
  await f.write(BUYER, complete(row, 6, iso(-5000), []));
  const put = (id, rev, phase, at) => f.write(BUYER, event(row, "job", id, rev, at, { phase }));
  await put(JOB, 3, "done", iso(-3000));
  await put(JOB, 2, "running", iso(-4000));
  assert.equal((await f.state(BUYER))[0].status, "ready");
  await put(JOB2, 1, "verifying", iso(-2000));
  assert.equal((await f.state(BUYER))[0].status, "verifying");
  await put(JOB2, 2, "running", iso(-1500));
  assert.equal((await f.state(BUYER))[0].status, "running");
  await f.write(BUYER, event(row, "hold", observation(7), 1, iso(-1000), { held_until: iso(60000) }));
  assert.equal((await f.state(BUYER))[0].status, "held_locally");
  await f.write(BUYER, event(row, "hold", observation(8), 1, iso(-900), { held_until: null }));
  const creation = event(row, "campaign", JOB2 + ":502", 1, iso(-800), { ...campaign("502"), desired_status: "PAUSED" });
  await f.write(BUYER, creation);
  await put(JOB2, 3, "done", iso(-700));
  assert.deepEqual((await f.state(BUYER))[0].campaigns,
    [{ ...creation.payload, observed_at: precise(creation.source_at) }]);
  const laterRead = complete(row, 9, iso(-600), [campaign("502", "ACTIVE")]);
  await f.write(BUYER, laterRead);
  assert.deepEqual((await f.state(BUYER))[0].campaigns,
    [{ ...campaign("502", "ACTIVE"), desired_status: "PAUSED", observed_at: precise(laterRead.source_at) }]);
  await f.write(BUYER, complete(row, 90, iso(-300), []));
  assert.deepEqual((await f.state(BUYER))[0].campaigns, []);
  const invalid = event(row, "campaign", JOB2 + ":503", 1, iso(), { ...campaign("503", "ACTIVE"), desired_status: "PAUSED" });
  assert.equal((await f.write(BUYER, invalid)).status, 400);
});

test("current reassignment invalidates old binding and the actor is rechecked atomically", async () => {
  const f = await fixture(), prior = (await f.accounts(BUYER))[0];
  await f.write(BUYER, complete(prior, 10, iso(), [campaign("501")]));
  await f.env.DB.prepare("UPDATE account_assignments SET removed_at=? WHERE user_email=? AND account_name='fixture account'")
    .bind(iso(), BUYER).run();
  await f.add(OTHER, "fixture account", "100", APROFILE, "generation-c");
  assert.equal((await f.write(BUYER, complete(prior, 11, iso(), []))).status, 403);
  const current = (await f.accounts(OTHER)).find((row) => row.canonical_id === "100");
  const newState = (await f.state(OTHER)).find((row) => row.canonical_id === "100");
  assert.equal(newState.status, "unknown");
  assert.deepEqual(newState.campaigns, []);

  const originalBatch = f.env.DB.batch.bind(f.env.DB);
  let revoked = false;
  f.env.DB.batch = async (statements) => {
    if (!revoked && statements.some((statement) => statement.sql.includes("CASE WHEN version ="))) {
      revoked = true;
      await f.env.DB.prepare("UPDATE users SET disabled=1 WHERE email=?").bind(OTHER).run();
    }
    return originalBatch(statements);
  };
  assert.equal((await f.write(OTHER, complete(current, 12, iso(), []))).status, 409);
  assert.equal(revoked, true);
  const count = await f.env.DB.prepare("SELECT COUNT(*) AS count FROM operational_state_events").first("count");
  assert.equal(count, 1);
});


test("same-millisecond complete observations retain precise original ordering and legacy timestamp retries deduplicate", async () => {
  const f = await fixture(), row = (await f.accounts(BUYER))[0];
  const at = iso(-1000);
  const earlierAt = at.slice(0, -1) + "100Z";
  const laterAt = at.slice(0, -1) + "900Z";
  const earlier = complete(row, 21, earlierAt, [campaign("501")]);
  const later = complete(row, 22, laterAt, [campaign("502")]);
  assert.equal((await f.write(BUYER, later)).status, 200);
  assert.equal((await f.write(BUYER, earlier)).status, 200);
  const latest = (await f.state(BUYER))[0];
  assert.equal(latest.observed_at, laterAt);
  assert.deepEqual(latest.campaigns.map((c) => c.id), ["502"]);
  const oldForm = complete(row, 23, at, []);
  assert.deepEqual(await (await f.write(BUYER, oldForm)).json(), { ok: true, duplicate: false });
  const normalized = { ...oldForm, source_at: precise(at) };
  assert.deepEqual(await (await f.write(BUYER, normalized)).json(), { ok: true, duplicate: true });
  assert.equal((await f.state(BUYER))[0].observed_at, laterAt);
});


test("ACL-3373 scoped state validator tracks confirmed revisions and not another binding's observations", async () => {
  const f = await fixture();
  const path = "/v1/operational-state";
  const original = await f.call(BUYER, path);
  const tag = original.headers.get("etag");
  assert.equal((await f.call(BUYER, path, "GET", undefined, tag)).status, 304);
  const otherRow = (await f.accounts(OTHER))[0];
  assert.equal((await f.write(OTHER, complete(otherRow, 99, iso(), [campaign("599")]))).status, 200);
  assert.equal((await f.call(BUYER, path, "GET", undefined, tag)).status, 304);
  const own = (await f.accounts(BUYER))[0];
  const observationEvent = complete(own, 98, iso(), [campaign("501")]);
  assert.equal((await f.write(BUYER, observationEvent)).status, 200);
  const current = await f.call(BUYER, path, "GET", undefined, tag);
  assert.equal(current.status, 200);
  const newerTag = current.headers.get("etag");
  assert.notEqual(newerTag, tag);
  assert.equal((await current.json()).observations[0].campaigns[0].id, "501");
  assert.equal((await f.write(BUYER, observationEvent)).status, 200);
  assert.equal((await f.call(BUYER, path, "GET", undefined, newerTag)).status, 304);
  await f.env.DB.prepare("UPDATE users SET disabled=1 WHERE email=?").bind(BUYER).run();
  assert.equal((await f.call(BUYER, path, "GET", undefined, newerTag)).status, 401);
});
