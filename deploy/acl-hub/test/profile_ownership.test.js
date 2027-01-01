import { test } from "node:test";
import assert from "node:assert/strict";
import { randomUUID, createHmac } from "node:crypto";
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
  return { env, pid, call, scope, keys };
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
  let assignment = await scope();
  assert.equal((await call("check", SERVER, 1)).status, 403);
  // The profile is the same, so its holder stays; the old reference above no longer opens anything.
  assert.equal((await call("check", SERVER, 1, {}, { assignment })).status, 200);
  await env.DB.prepare("UPDATE account_assignments SET folder_id='another-folder' WHERE profile_id=?").bind(pid).run();
  assignment = await scope();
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

async function managedFixture() {
  const f=await fixture();
  const {sha256hex}=await import("../src/auth.js");
  const token=(randomUUID()+randomUUID()).replaceAll("-","");
  const send=async (body={},key=token) => {
    const response=await worker.fetch(new Request("https://hub.example.test/v1/profile-device",{
      method:"POST",headers:{Authorization:"Bearer "+key},
      body:JSON.stringify({protocol:1,device:LOCAL,employee:USER,op:"poll",...body})}),f.env);
    return {status:response.status,...await response.json()};
  };
  await f.env.DB.prepare("INSERT INTO profile_devices (device,employee,token_sha) VALUES (?,?,?)")
    .bind(LOCAL,USER,await sha256hex(token)).run();
  await f.call("bootstrap",SERVER,0,{confirmed_closed:true});
  await f.call("begin",SERVER,1,{target:LOCAL});
  return {...f,send,finish:()=>f.call("finish",SERVER,2,{confirmed_closed:true,managed:true})};
}

test("managed handoff blocks offline, stale, replayed and wrong device commands",async()=>{
  const {send,finish,call,env,pid}=await managedFixture();
  assert.equal((await finish()).status,409);
  assert.equal((await call("inspect")).data.phase,"closing");
  assert.equal((await send({device:SECOND})).status,403);
  assert.equal((await send({employee:OTHER})).status,403);
  assert.equal((await send({},"invalid")).status,403);
  assert.equal((await send()).command,null);
  assert.equal((await finish()).status,200);
  const first=(await send()).command;
  assert.equal(first.profile,pid);
  assert.equal(first.action,"open");
  assert.equal((await send({...first,op:"redeem",epoch:2})).status,409);
  const attempts=await Promise.all([send({...first,op:"redeem"}),send({...first,op:"redeem"})]);
  assert.deepEqual(attempts.map(a=>a.status).sort(),[200,409]);
  const receipt=attempts.find(a=>a.receipt).receipt;
  assert.ok((await send({...first,op:"confirm",receipt})).ok);
  assert.equal((await send({...first,op:"confirm",receipt})).status,409);
  assert.equal((await send({...first,op:"report",receipt,result:"closed"})).status,409);
  assert.ok((await send({...first,op:"report",receipt,result:"opened"})).ok);
  assert.equal((await call("device",LOCAL,3)).data.state,"opened");
  assert.equal((await send({...first,op:"report",receipt,result:"opened"})).status,409);
  assert.equal((await call("begin",LOCAL,3,{target:SERVER})).status,200);
  const back=(await send()).command;
  assert.equal(back.action,"close");
  const close=await send({...back,op:"redeem"});
  assert.equal((await send({...back,op:"report",receipt,result:"closed"})).status,409);
  assert.equal((await call("check",SERVER,5)).status,409);
  assert.ok((await send({...back,op:"report",receipt:close.receipt,result:"closed"})).ok);
  assert.equal((await call("check",SERVER,5)).status,200);
  assert.equal((await send()).command,null);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) AS n FROM profile_ownership_audit WHERE operation='device_return'").first()).n,1);
});

test("expiry, interrupted launch, revocation and manual fallback never silently reopen",async()=>{
  for (const scenario of ["expire","manual","revoked","interrupted","reassigned"]) {
    const {send,finish,call,env}=await managedFixture();
    await send();
    if (scenario==="manual") {
      assert.equal((await call("finish",SERVER,2,{confirmed_closed:true})).status,200);
      assert.equal((await send()).command,null);
      continue;
    }
    assert.equal((await finish()).status,200);
    const first=(await send()).command;
    if (scenario==="expire") await env.DB.prepare("UPDATE profile_commands SET deadline=0").run();
    if (scenario==="revoked") await env.DB.prepare("UPDATE profile_devices SET revoked=1").run();
    if (scenario==="reassigned") await env.DB.prepare("UPDATE account_assignments SET assigned_at='new'").run();
    if (scenario==="interrupted") {
      assert.ok((await send({...first,op:"redeem"})).receipt);
      await call("begin",LOCAL,3,{target:SERVER});
    }
    assert.notEqual((await send({...first,op:"redeem"})).status,200);
    assert.ok(!(await send()).command);
    assert.notEqual((await call("check",SERVER,5)).status,200);
  }
});


test("shared Builder only coordinates authorized server work without handoff rights", async () => {
  const {env, keys} = await fixture();
  env.WEB_BUILDER_ALL_ACCOUNTS = "1";
  env.WEB_ONBOARDING_PROOF_KEY = randomUUID();
  const at = Math.floor(Date.now()/1000);
  const sign = purpose => createHmac("sha256", env.WEB_ONBOARDING_PROOF_KEY)
    .update(purpose+":"+at+":"+OTHER).digest("hex");
  const headers = {Authorization:"Bearer "+keys[OTHER], "X-Builder-Time": String(at),
    "X-Builder-Proof": sign("builder-v1")};
  const scope = await worker.fetch(new Request("https://hub.example.test/v1/builder-scope",{headers}),env);
  const ref = (await scope.json()).accounts[0].assignment_ref;
  const call = async (operation, owner, epoch, signed = operation) => {
    const req = new Request("https://hub.example.test/v1/profile-ownership", {
      method:"POST",headers:{...headers, "X-ACL-Profile-Coordinator":SERVICE,
        "X-Builder-Proof":sign("builder-lease:"+signed+":"+ref)},
      body:JSON.stringify({operation,owner,epoch,assignment_ref:ref,confirmed_closed:true})
    });
    return (await worker.fetch(req,env)).status;
  };
  assert.equal(await call("inspect"),200);
  assert.equal(await call("bootstrap",SERVER,0,"inspect"),403);
  assert.equal(await call("bootstrap",SERVER,0),200);
  assert.equal(await call("check",SERVER,1),200);
  assert.equal(await call("renew",LOCAL,1),403);
  assert.equal(await call("recover",SERVER,1),403);
  assert.equal(await call("device",LOCAL,1),403);
  env.WEB_BUILDER_ALL_ACCOUNTS = "0";
  assert.equal(await call("inspect"),403);
});
