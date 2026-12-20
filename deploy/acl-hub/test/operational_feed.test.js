import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import worker from "../src/index.js";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";

const admin = "admin@example.test", lead = "lead@example.test", buyer = "buyer@example.test";
const lead2 = "lead2@example.test", buyer2 = "buyer2@example.test", lone = "lone@example.test";
const pid = (value) => createHash("sha256").update(`synthetic:${value}`).digest("hex").slice(0,32);
const from = "2026-12-01", to = "2026-12-07";
const flatten = (body) => body.groups.flatMap(group => group.people.flatMap(person => person.accounts));

async function fixture() {
  const env = { DB: new FakeD1().applyMigrations(new URL("../migrations/", import.meta.url)),
    USER_KEY_SECRET: "synthetic-user-key", OWNER_KEY: "synthetic-owner-key" };
  const keys = {};
  for (const [email,role] of [[admin,"admin"],[lead,"team_lead"],[buyer,"buyer"],
      [lead2,"team_lead"],[buyer2,"buyer"],[lone,"buyer"]]) {
    await env.DB.prepare("INSERT INTO users (email,name,role,created_at) VALUES (?,?,?,'2026-12-01')")
      .bind(email,email.split('@')[0],role).run();
    keys[email] = (await makeUserKey(env,email,Math.floor(Date.now()/1000))).key;
  }
  for (const team of ["alpha","beta","empty"]) await env.DB.prepare("INSERT INTO teams (id,name,created_at) VALUES (?,?,'2026-12-01')").bind(team,team).run();
  for (const [team,who,role] of [["alpha",lead,"lead"],["alpha",buyer,"member"],
      ["beta",lead2,"lead"],["beta",buyer2,"member"],["beta",buyer,"member"]]) {
    await env.DB.prepare("INSERT INTO team_memberships (team_id,user_email,team_role,added_at) VALUES (?,?,?,'2026-12-01')")
      .bind(team,who,role).run();
  }
  const add = (owner,name,id,profile=pid(name)) => env.DB.prepare(`INSERT INTO account_assignments
    (user_email,account_name,ad_account_id,profile_id,folder_id,multilogin_instance,country,assigned_at)
    VALUES (?,?,?,?,'folder','A','MX','2026-12-01')`).bind(owner,name,id,profile).run();
  for (const [owner,name,id] of [[admin,"admin-account","10"],[lead,"lead-account","20"],[buyer,"buyer-account","30"],
      [lead2,"lead2-account","40"],[buyer2,"buyer2-account","50"],[lone,"lone-account","60"]]) await add(owner,name,id);
  await add(buyer,"needs-review",null,null);
  const daily = (owner,name,currency,spend,leads,ftd,day=from) => env.DB.prepare(`INSERT INTO account_snapshots
    (account_name,day,state,spend,leads,ftd,currency,user_email,at) VALUES (?,?,'unknown',?,?,?,?,?,'2026-12-08')`)
    .bind(name,day,spend,leads,ftd,currency,owner).run();
  await daily(buyer,"buyer-account","USD",10,2,1);
  await daily(buyer,"buyer-account","EUR",20,3,2,"2026-12-02");
  await daily(lead,"lead-account","USD",5,1,0);
  await daily(lead,"lead-account",null,12,1,0,"2026-12-03");
  // A row recorded by a former owner is not current-owner analytics.
  await daily(buyer2,"lead-account","USD",999,9,9,"2026-12-04");
  await daily(buyer,"needs-review","USD",700,3,3);
  const request = (key, suffix=`?from=${from}&to=${to}`) => worker.fetch(new Request(`https://hub.example.test/v1/operational-feed${suffix}`,
    {headers:{Authorization:`Bearer ${key}`}}),env);
  return {env,keys,request,add};
}

async function feed(f,email) {
  const response = await f.request(f.keys[email]);
  assert.equal(response.status,200,await response.clone().text());
  return response.json();
}

test("current role hierarchy, unique multi-team accounts, unknown data and explicit currency totals", async () => {
  const f = await fixture();
  const view = await feed(f,admin), rows = flatten(view);
  assert.equal(rows.length,7);
  assert.equal(new Set(rows.map(row=>row.key)).size,7);
  assert.equal(view.summary.accounts,7);
  assert.equal(view.summary.ready,6);
  assert.deepEqual(view.summary.metrics.spend.sort((a,b)=>a.currency.localeCompare(b.currency)),
    [{currency:"EUR",value:20},{currency:"USD",value:15}]);
  assert.equal(view.summary.metrics.unknown_spend,true);
  assert.equal(view.summary.metrics.leads,7);
  assert.equal(view.summary.known_metrics,2);
  assert.equal(view.groups.find(group=>group.id==='team:empty').people.length,0);
  const buyerPerson = view.groups.flatMap(group=>group.people).find(person=>person.id===buyer);
  assert.deepEqual(buyerPerson.memberships.map(m=>m.name),["alpha","beta"]);
  assert.equal(rows.find(row=>row.account_name==='needs-review').actions.open_profile,false);
  assert.equal(rows.find(row=>row.account_name==='needs-review').metrics,null);
  assert.ok(rows.find(row=>row.account_name==='lead-account').assignment_ref);
  assert.ok(view.groups.find(group=>group.kind==='admin_owned').people.some(person=>person.id===admin));
  assert.ok(view.groups.find(group=>group.kind==='unassigned_team').people.some(person=>person.id===lone));
  const forLead = await feed(f,lead);
  assert.equal(forLead.groups[0].kind,"self");
  assert.deepEqual(flatten(forLead).map(row=>row.account_name).sort(),["buyer-account","lead-account","needs-review"]);
  const forBuyer = await feed(f,buyer);
  assert.deepEqual(forBuyer.groups.map(group=>group.kind),["self"]);
  assert.deepEqual(flatten(forBuyer).map(row=>row.account_name).sort(),["buyer-account","needs-review"]);
  assert.equal((await f.request(f.env.OWNER_KEY)).status,401);
});

test("fresh role/membership changes refuse old scope and reject invalid dates", async () => {
  const f = await fixture();
  assert.equal((await f.request(f.keys[admin],"?from=2026-02-30&to=2026-03-01")).status,400);
  await f.env.DB.prepare("UPDATE team_memberships SET removed_at='2026-12-09' WHERE team_id='alpha' AND user_email=?").bind(buyer).run();
  const view = await feed(f,lead);
  assert.deepEqual(flatten(view).map(row=>row.account_name),["lead-account"]);
  await f.env.DB.prepare("UPDATE users SET disabled=1 WHERE email=?").bind(lead).run();
  assert.equal((await f.request(f.keys[lead])).status,401);
});

test("scope revision changing between hierarchy and authorized roster is refused", async () => {
  const f = await fixture(), original = f.env.DB.batch.bind(f.env.DB);
  let calls = 0;
  f.env.DB.batch = async (queries) => {
    const result = await original(queries);
    if (++calls === 1) await f.env.DB.prepare("UPDATE team_memberships SET removed_at='changed' WHERE team_id='alpha' AND user_email=?").bind(buyer).run();
    return result;
  };
  const response = await f.request(f.keys[lead]);
  assert.equal(response.status,409);
  assert.deepEqual(await response.json(),{error:"scope_changed"});
});

test("current ownership changes Feed without exposing another device identifier", async () => {
  const f = await fixture();
  const row = flatten(await feed(f,buyer)).find(r=>r.account_name==="buyer-account");
  assert.deepEqual(row.transfer, {phase:"uninitialized", epoch:0});
  await f.env.DB.prepare(`INSERT INTO profile_ownership
    (profile_id,binding_ref,epoch,revision,phase,owner,expires_at,updated_at)
    VALUES (?,?,3,3,'owned','device:fixture',?,?)`)
    .bind(row.profile_id,row.key,Date.now()+60000,Date.now()).run();
  for (const actor of [buyer, lead, admin]) {
    const entry = flatten(await feed(f,actor)).find(r=>r.key===row.key);
    assert.deepEqual(entry.transfer,{phase:"local",epoch:3});
    assert.ok(!JSON.stringify(entry).includes("device:fixture"));
  }
  assert.ok(!flatten(await feed(f,buyer2)).some(r=>r.key===row.key));
  for (const [update,phase] of [["expires_at=0","attention"],["phase='closing'","returning"],
      ["owner='server:fixture'","taking"],["binding_ref='stale'","attention"]]) {
    await f.env.DB.prepare("UPDATE profile_ownership SET "+update).run();
    assert.equal(flatten(await feed(f,buyer)).find(r=>r.key===row.key).transfer.phase,phase);
  }
});

test("ACL-3379 pilot keeps three admin views consistent through removal from one of two teams and revocation", async () => {
  const f = await fixture();
  const admins = [admin, "second@example.test", "third@example.test"];
  for (const email of admins.slice(1)) {
    await f.env.DB.prepare("INSERT INTO users (email,name,role,created_at) VALUES (?,?,'admin','2026-12-01')")
      .bind(email,email.split("@")[0]).run();
    f.keys[email] = (await makeUserKey(f.env,email,Math.floor(Date.now()/1000))).key;
  }
  const check = async (email, accounts, leads) => {
    const view = await feed(f,email);
    assert.deepEqual(flatten(view).map(row => row.account_name).sort(), accounts);
    assert.equal(view.summary.accounts,accounts.length);
    assert.equal(view.summary.metrics.leads, leads);
  };
  const all = ["admin-account","buyer-account","buyer2-account","lead-account","lead2-account","lone-account","needs-review"];
  const beta = ["buyer-account","buyer2-account","lead2-account","needs-review"];
  for (const email of admins) await check(email,all,7);
  await check(lead,["buyer-account","lead-account","needs-review"],7);
  await check(lead2,beta,5);
  await check(buyer,["buyer-account","needs-review"],5);
  await f.env.DB.prepare("UPDATE team_memberships SET removed_at = '2026-12-09' WHERE team_id='alpha' AND user_email=?").bind(buyer).run();
  await check(lead,["lead-account"],2);
  await check(lead2,beta,5);
  await check(buyer,["buyer-account","needs-review"],5);
  for (const email of admins) await check(email,all,7);
  await f.env.DB.prepare("UPDATE users SET disabled=1 WHERE email=?").bind(admins[1]).run();
  assert.equal((await f.request(f.keys[admins[1]])).status,401);
  assert.equal((await f.request("invalid")).status,401);
  await check(admins[2],all,7);
});
