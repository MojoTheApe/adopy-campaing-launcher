import { test } from "node:test";
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import worker from "../src/index.js";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import { handleProfileOwnership } from "../src/profile_ownership.js";

const SERVER = "server:fixture", LOCAL = "device:buyer-pc", SECOND = "device:second-pc";
const USER = "buyer@example.test", OTHER = "outside@example.test";
const SERVICE = "synthetic-coordinator";
const iso = () => new Date().toISOString();

async function fixture() {
  const env = { DB: new FakeD1().applyMigrations(new URL("../migrations/", import.meta.url)),
    USER_KEY_SECRET: "synthetic-user-key", PROFILE_COORDINATOR_KEY: SERVICE };
  const keys = {};
  for (const email of [USER, OTHER]) {
    await env.DB.prepare("INSERT INTO users (email,role,created_at) VALUES (?,'buyer',?)").bind(email, iso()).run();
    keys[email] = (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
  }
  const pid = randomUUID();
  await env.DB.prepare(`INSERT INTO account_assignments
    (user_email,account_name,ad_account_id,profile_id,multilogin_instance,folder_id,assigned_at)
    VALUES (?,'fixture account','900',?,'A','folder','generation-1')`).bind(USER, pid).run();
  const scope = async () => {
    const resp = await worker.fetch(new Request("https://hub.example.test/v1/operational-scope",
      { headers: { Authorization: `Bearer ${keys[USER]}` } }), env);
    assert.equal(resp.status, 200);
    return (await resp.json()).accounts[0].assignment_ref;
  };
  const ref = await scope();
  const call = async (operation, owner, epoch, extras = {}, { user = USER, service = SERVICE, now, assignment = ref } = {}) => {
    const body = operation === "inspect" ? { assignment_ref: assignment, operation } :
      { assignment_ref: assignment, operation, owner, epoch, ...extras };
    const req = new Request("https://hub.example.test/v1/profile-ownership", { method: "POST",
      headers: { Authorization: `Bearer ${keys[user]}`, "X-ACL-Profile-Coordinator": service },
      body: JSON.stringify(body) });
    const resp = now === undefined ? await worker.fetch(req, env) : await handleProfileOwnership(req, env, now);
    return { status: resp.status, data: await resp.json() };
  };
  return { env, pid, call, scope };
}

test("separate devices cannot start while a previous owner is held or closing", async () => {
  const { call, env } = await fixture();
  const live = new Set();
  async function start(owner, epoch) {
    const grant = await call("check", owner, epoch);
    if (grant.status !== 200) return false;
    assert.equal(live.size, 0);
    live.add(owner);
    return true;
  }
  assert.equal((await call("bootstrap", SERVER, 0)).status, 409);
  assert.equal((await call("bootstrap", SERVER, 0, { confirmed_closed: true })).status, 200);
  assert.equal(await start(SERVER, 1), true);
  assert.equal(await start(LOCAL, 1), false);
  const proposals = await Promise.all([call("begin", SERVER, 1, { target: LOCAL }),
    call("begin", SERVER, 1, { target: SECOND })]);
  assert.deepEqual(proposals.map((result) => result.status).sort(), [200, 409]);
  const closing = proposals.find((result) => result.status === 200).data;
  assert.equal(await start(closing.target, 2), false);
  assert.equal(await start(SERVER, 1), false);
  assert.equal((await call("finish", SERVER, 2)).status, 409);
  live.delete(SERVER);
  const local = await call("finish", SERVER, 2, { confirmed_closed: true });
  assert.equal(local.status, 200);
  assert.equal(local.data.epoch, 3);
  assert.equal(await start(local.data.owner, 3), true);
  assert.equal(await start(SERVER, 3), false);
  assert.equal((await call("finish", SERVER, 2, { confirmed_closed: true })).status, 409);
  assert.equal((await call("begin", local.data.owner, 3, { target: SERVER })).status, 200);
  assert.equal(await start(SERVER, 4), false);
  live.clear();
  assert.equal((await call("finish", local.data.owner, 4, { confirmed_closed: true })).status, 200);
  assert.equal(await start(SERVER, 1), false); // delayed pre-transfer grant
  assert.equal(await start(SERVER, 5), true);
  assert.equal((await env.DB.prepare("SELECT count(*) AS n FROM profile_ownership_audit").first()).n, 5);
});

test("crash and expiry never grant another owner; reconcile only after confirmed stop", async () => {
  const { call } = await fixture();
  const now = Date.now();
  const opened = await call("bootstrap", SERVER, 0, { confirmed_closed: true }, { now });
  const expired = opened.data.expires_at + 1;
  assert.equal((await call("check", SERVER, 1, {}, { now: expired })).status, 409);
  assert.equal((await call("renew", SERVER, 1, {}, { now: expired })).status, 409);
  assert.equal((await call("inspect", null, null, {}, { now: expired })).data.phase, "expired");
  assert.equal((await call("recover", SERVER, 1, {}, { now: expired })).status, 409);
  assert.equal((await call("bootstrap", SERVER, 0, { confirmed_closed: true }, { now: expired })).status, 409);
  assert.equal((await call("recover", SERVER, 1, { confirmed_closed: true }, { now: expired })).data.epoch, 2);
  assert.equal((await call("begin", SERVER, 2, { target: LOCAL }, { now: expired })).status, 200);
  assert.equal((await call("check", LOCAL, 3, {}, { now: expired })).status, 409);
  assert.equal((await call("recover", SERVER, 3, {}, { now: expired })).status, 409);
  assert.equal((await call("recover", SERVER, 3, { confirmed_closed: true }, { now: expired })).data.epoch, 4);
  assert.equal((await call("finish", SERVER, 3, { confirmed_closed: true }, { now: expired })).status, 409);
});

test("named identity and trusted closure capability are both required", async () => {
  const { call, env, pid, scope } = await fixture();
  assert.equal((await call("bootstrap", SERVER, 0, { confirmed_closed: true }, { service: "" })).status, 403);
  assert.equal((await call("bootstrap", SERVER, 0, { confirmed_closed: true }, { user: OTHER })).status, 403);
  assert.equal((await call("bootstrap", SERVER, 0, { confirmed_closed: true })).status, 200);
  await env.DB.prepare("UPDATE account_assignments SET assigned_at='generation-2' WHERE profile_id=?").bind(pid).run();
  const assignment = await scope();
  assert.equal((await call("check", SERVER, 1)).status, 403);
  assert.equal((await call("check", SERVER, 1, {}, { assignment })).status, 409);
  assert.equal((await call("inspect", null, null, {}, { assignment })).data.phase, "binding_changed");
  assert.equal((await call("recover", SERVER, 1, { confirmed_closed: true }, { assignment, service: "" })).status, 403);
  assert.equal((await call("recover", SERVER, 1, { confirmed_closed: true }, { assignment })).data.epoch, 2);
  assert.equal((await call("check", SERVER, 1, {}, { assignment })).status, 409);
});

test("renewal leaves the epoch unchanged and cannot renew an already expired grant", async () => {
  const { call } = await fixture();
  const now = Date.now();
  const opened = await call("bootstrap", SERVER, 0, { confirmed_closed: true }, { now });
  const renewed = await call("renew", SERVER, 1, {}, { now: now + 1000 });
  assert.equal(renewed.status, 200);
  assert.equal(renewed.data.epoch, 1);
  assert.ok(renewed.data.expires_at > opened.data.expires_at);
  assert.equal((await call("renew", SERVER, 1, {}, { now: renewed.data.expires_at })).status, 409);
});
