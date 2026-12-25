import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash, createHmac, randomBytes } from "node:crypto";
import worker from "../src/index.js";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";

const admin = "admin@example.test", lead = "lead@example.test", buyer = "buyer@example.test";
const otherLead = "other-lead@example.test", other = "other@example.test";
const profileFor = (name) => createHash("sha256").update(`synthetic:${name}`).digest("hex").slice(0, 32);

async function fixture() {
  const env = { DB: new FakeD1().applyMigrations(new URL("../migrations/", import.meta.url)),
    USER_KEY_SECRET: "synthetic-user-key", OWNER_KEY: "synthetic-owner-key" };
  const keys = {};
  for (const [email, role] of [[admin, "admin"], [lead, "team_lead"], [buyer, "buyer"], [otherLead, "team_lead"], [other, "buyer"]]) {
    await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, ?, 'old')").bind(email, role).run();
    keys[email] = (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
  }
  for (const team of ["alpha", "beta"]) await env.DB.prepare("INSERT INTO teams (id, name, created_at) VALUES (?, ?, 'old')").bind(team, team).run();
  for (const [team, who, role] of [["alpha", lead, "lead"], ["alpha", buyer, "member"], ["beta", otherLead, "lead"], ["beta", other, "member"], ["beta", lead, "member"]]) {
    await env.DB.prepare("INSERT INTO team_memberships (team_id, user_email, team_role, added_at) VALUES (?, ?, ?, 'old')").bind(team, who, role).run();
  }
  const add = (owner, name, id, profile = profileFor(name)) => env.DB.prepare(`INSERT INTO account_assignments
    (user_email, account_name, ad_account_id, profile_id, multilogin_instance, folder_id, assigned_at) VALUES (?, ?, ?, ?, 'A', 'folder', 'old')`)
    .bind(owner, name, id, profile).run();
  await add(lead, "lead-account", "100");
  await add(buyer, "buyer-account", "200");
  await add(other, "other-account", "300");
  await add(otherLead, "other-lead-account", "400");
  const fetchScope = (key, etag) => worker.fetch(new Request("https://hub.example.test/v1/operational-scope", { headers: { Authorization: `Bearer ${key}`, ...(etag ? {"If-None-Match": etag} : {}) } }), env);
  const mutate = (key, body) => worker.fetch(new Request("https://hub.example.test/v1/operational-assignment", {
    method: "POST", headers: { Authorization: `Bearer ${key}` }, body: JSON.stringify(body),
  }), env);
  return { env, keys, add, fetchScope, mutate };
}

test("two explicit teams, fresh named roles and no owner/watch-based authorization", async () => {
  const f = await fixture();
  for (const [who, expected] of [[admin, ["buyer-account", "lead-account", "other-account", "other-lead-account"]],
    [lead, ["buyer-account", "lead-account"]], [buyer, ["buyer-account"]], [otherLead, ["lead-account", "other-account", "other-lead-account"]], [other, ["other-account"]]]) {
    const response = await f.fetchScope(f.keys[who]);
    assert.equal(response.status, 200);
    const data = await response.json();
    assert.equal(data.actor.email, who);
    assert.deepEqual(data.accounts.map((row) => row.account_name).sort(), expected.sort());
    assert.ok(data.accounts.every((row) => row.ready));
  }
  assert.equal((await f.fetchScope(f.env.OWNER_KEY)).status, 401);
  await f.env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(buyer).run();
  assert.equal((await f.fetchScope(f.keys[buyer])).status, 401);
  assert.deepEqual((await (await f.fetchScope(f.keys[lead])).json()).accounts.map((row) => row.account_name), ["lead-account"]);
});

test("reassignment, role revocation and ambiguous bindings cannot retain stale operational grant", async () => {
  const f = await fixture();
  const old = (await (await f.fetchScope(f.keys[lead])).json()).accounts.find((row) => row.account_name === "buyer-account");
  await f.env.DB.prepare("UPDATE account_assignments SET removed_at = 'removed' WHERE user_email = ? AND account_name = 'buyer-account'").bind(buyer).run();
  await f.add(other, "buyer-account", "act_200");
  assert.ok(!(await (await f.fetchScope(f.keys[lead])).json()).accounts.some((row) => row.account_name === "buyer-account"));
  const current = (await (await f.fetchScope(f.keys[other])).json()).accounts.find((row) => row.account_name === "buyer-account");
  assert.notEqual(current.assignment_ref, old.assignment_ref);
  await f.add(buyer, "conflict", "200", profileFor("conflict"));
  assert.equal((await (await f.fetchScope(f.keys[other])).json()).accounts.find((row) => row.account_name === "buyer-account").ready, false);
  await f.env.DB.prepare("UPDATE users SET role = 'buyer' WHERE email = ?").bind(lead).run();
  const revoked = await (await f.fetchScope(f.keys[lead])).json();
  assert.equal(revoked.actor.role, "buyer");
  assert.deepEqual(revoked.accounts.map((row) => row.account_name), ["lead-account"]);
});

test("named lead transfer uses explicit team scope and atomic actor/target audit", async () => {
  const f = await fixture();
  const scope = await (await f.fetchScope(f.keys[lead])).json();
  const account = scope.accounts.find((row) => row.account_name === "buyer-account");
  const body = { action: "transfer", assignment_ref: account.assignment_ref, target: lead };
  assert.equal((await f.mutate(f.env.OWNER_KEY, body)).status, 401);
  assert.equal((await f.mutate(f.keys[buyer], body)).status, 403);
  assert.equal((await f.mutate(f.keys[lead], { ...body, target: other })).status, 403);
  assert.equal((await f.mutate(f.keys[lead], body)).status, 200);
  const rows = (await f.env.DB.prepare("SELECT * FROM account_assignments WHERE account_name = 'buyer-account' ORDER BY user_email").all()).results;
  assert.equal(rows.length, 2);
  assert.equal(rows[0].user_email, buyer);
  assert.ok(rows[0].removed_at);
  assert.equal(rows[1].user_email, lead);
  assert.equal(rows[1].profile_id, rows[0].profile_id);
  const audit = await f.env.DB.prepare("SELECT * FROM assignment_log").first();
  assert.equal(audit.actor_email, lead);
  assert.equal(audit.user_email, lead);
  assert.equal(JSON.parse(audit.extra).from_email, buyer);
  assert.equal((await f.mutate(f.keys[lead], body)).status, 403);
});

test("revocation during an assignment transaction is rejected without mutation or audit", async () => {
  const f = await fixture();
  const scope = await (await f.fetchScope(f.keys[lead])).json();
  const account = scope.accounts.find((row) => row.account_name === "buyer-account");
  const batch = f.env.DB.batch.bind(f.env.DB);
  f.env.DB.batch = async (statements) => {
    if (statements[0].sql.startsWith("SELECT CASE")) {
      await f.env.DB.prepare("UPDATE users SET role = 'buyer' WHERE email = ?").bind(lead).run();
    }
    return batch(statements);
  };
  assert.equal((await f.mutate(f.keys[lead], { action: "remove", assignment_ref: account.assignment_ref })).status, 409);
  assert.equal((await f.env.DB.prepare("SELECT removed_at FROM account_assignments WHERE account_name = 'buyer-account'").first()).removed_at, null);
  assert.equal(await f.env.DB.prepare("SELECT count(*) AS n FROM assignment_log").first("n"), 0);
});

test("membership revoke/restore invalidates the previous grant and invalid instance is never operational", async () => {
  const f = await fixture();
  const before = (await (await f.fetchScope(f.keys[lead])).json()).accounts.find((row) => row.account_name === "buyer-account");
  await f.env.DB.prepare("UPDATE team_memberships SET removed_at = 'removed' WHERE team_id = 'alpha' AND user_email = ?").bind(buyer).run();
  assert.ok(!(await (await f.fetchScope(f.keys[lead])).json()).accounts.some((row) => row.account_name === "buyer-account"));
  await f.env.DB.prepare("UPDATE team_memberships SET removed_at = NULL WHERE team_id = 'alpha' AND user_email = ?").bind(buyer).run();
  const restored = (await (await f.fetchScope(f.keys[lead])).json()).accounts.find((row) => row.account_name === "buyer-account");
  assert.notEqual(restored.assignment_ref, before.assignment_ref);
  await f.env.DB.prepare("UPDATE account_assignments SET multilogin_instance = 'unknown' WHERE account_name = 'buyer-account'").run();
  assert.equal((await (await f.fetchScope(f.keys[buyer])).json()).accounts[0].ready, false);
});


test("ACL-3373 revisioned scope conditional reads refresh authorization before response", async () => {
  const f = await fixture();
  const first = await f.fetchScope(f.keys[lead]);
  const tag = first.headers.get("etag");
  assert.ok(tag);
  const repeat = await f.fetchScope(f.keys[lead], tag);
  assert.equal(repeat.status, 304);
  assert.equal(await repeat.text(), "");
  assert.equal((await f.fetchScope(f.keys[other], tag)).status, 200);
  await f.env.DB.prepare("UPDATE team_memberships SET removed_at='removed' WHERE team_id='alpha' AND user_email=?").bind(buyer).run();
  const changed = await f.fetchScope(f.keys[lead], tag);
  assert.equal(changed.status, 200);
  assert.notEqual(changed.headers.get("etag"), tag);
  assert.ok(!(await changed.json()).accounts.some(row => row.user_email === buyer));
  await f.env.DB.prepare("UPDATE users SET disabled=1 WHERE email=?").bind(lead).run();
  assert.equal((await f.fetchScope(f.keys[lead], tag)).status, 401);
});

test("ACL-3373 competing assignment changes and same receipt replay preserve single committed mutation", async () => {
  const f = await fixture();
  const first = (await (await f.fetchScope(f.keys[lead])).json()).accounts.find(row => row.user_email === buyer);
  const body = {action: "transfer", assignment_ref: first.assignment_ref, target: lead, idempotency_key: "a".repeat(32)};
  const replies = await Promise.all([f.mutate(f.keys[lead], body), f.mutate(f.keys[lead], body)]);
  assert.deepEqual(replies.map(reply => reply.status), [200, 200]);
  const result = await Promise.all(replies.map(reply => reply.json()));
  assert.equal(result.filter(row => row.replayed).length, 1);
  assert.equal(await f.env.DB.prepare("SELECT COUNT(*) AS n FROM assignment_log").first("n"), 1);
  assert.equal(await f.env.DB.prepare("SELECT COUNT(*) AS n FROM operational_assignment_receipts").first("n"), 1);
  assert.equal((await f.mutate(f.keys[lead], {...body, idempotency_key: "b".repeat(32)})).status, 409);
  assert.equal((await f.mutate(f.keys[lead], {...body, action: "remove"})).status, 409);
  assert.equal((await f.mutate(f.keys[otherLead], body)).status, 409);
  assert.equal((await f.mutate(f.keys[lead], body)).status, 200);
  await f.env.DB.prepare("UPDATE users SET role='buyer' WHERE email=?").bind(lead).run();
  assert.equal((await f.mutate(f.keys[lead], body)).status, 403);
  assert.equal(await f.env.DB.prepare("SELECT COUNT(*) AS n FROM assignment_log").first("n"), 1);
});


test("shared Builder requires fresh server proof and preserves reporting scope", async () => {
  const f = await fixture();
  const key = randomBytes(32).toString("hex");
  f.env.WEB_ONBOARDING_PROOF_KEY = key;
  const read = (who, actor = who, at = Math.floor(Date.now()/1000)) => worker.fetch(
    new Request("https://hub.example.test/v1/builder-scope", {headers: {
      Authorization: "Bearer " + f.keys[who], "X-Builder-Time": String(at),
      "X-Builder-Proof": createHmac("sha256", key).update("builder-v1:"+at+":"+actor).digest("hex")
    }}), f.env);
  assert.equal((await read(buyer)).status,403);
  f.env.WEB_BUILDER_ALL_ACCOUNTS = "1";
  assert.equal((await read(buyer,admin)).status,403);
  assert.equal((await read(buyer,buyer,1000000000)).status,403);
  for (const who of [buyer,lead,admin]) {
    const result = await read(who);
    assert.equal(result.status,200);
    const data = await result.json();
    assert.equal(data.actor.email,who);
    assert.equal(data.accounts.length,4);
    assert.equal(data.accounts.find(r=>r.account_name==="other-account").user_email,other);
    assert.equal(data.users,undefined);
  }
  assert.deepEqual((await (await f.fetchScope(f.keys[buyer])).json()).accounts.map(r=>r.account_name),["buyer-account"]);
  await f.env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(buyer).run();
  assert.equal((await read(buyer)).status,401);
});
