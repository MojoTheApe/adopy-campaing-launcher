import { test } from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.js";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";

const buyer = "buyer@example.test", other = "other@example.test", admin = "admin@example.test", lead = "lead@example.test";
const grant = {user_email:buyer, account_name:"SyntheticDoc968", ad_account_id:"96801", country:"CL",
  multilogin_instance:"B", workspace:"synthetic", folder_id:"folder", profile_id:crypto.randomUUID()};

async function fixture(rows=[grant]) {
  const hub = "https://hub.example.test";
  const inventory = {environment:"test", hub, verified_ms: Date.now(),rows};
  const env = {DB:new FakeD1().applyMigrations(new URL("../migrations/",import.meta.url)),
    USER_KEY_SECRET:"synthetic-only", HUB_URL:hub, WEB_ONBOARDING_ENV:"test", WEB_APPROVED_INVENTORY:JSON.stringify(inventory)};
  const keys = {};
  for (const [e,r] of [[admin,"admin"],[lead,"team_lead"],[buyer,"buyer"],[other,"buyer"]]) {
    await env.DB.prepare("INSERT INTO users(email,role,created_at) VALUES (?,?,'old')").bind(e,r).run();
    keys[e]=(await makeUserKey(env,e,Math.floor(Date.now()/1000))).key;
  }
  await env.DB.prepare("INSERT INTO teams(id,name,created_at) VALUES ('a','alpha','old')").run();
  for (const [e,r] of [[buyer,"member"],[lead,"lead"]])
    await env.DB.prepare("INSERT INTO team_memberships(team_id,user_email,team_role,added_at) VALUES ('a',?,?,'old')").bind(e,r).run();
  const send = (body={}, actor=buyer, headers={}) => worker.fetch(new Request(hub+"/v1/web-onboarding", {
    method:"POST",headers:{...headers,Authorization:"Bearer "+keys[actor]},body:JSON.stringify({
      instance:"B",query:"968",environment:"test",action:"preview",...body})}),env);
  return {send,env,inventory};
}

test("synthetic Doc968: grant required, preview then concurrent confirmation, replay and refresh",async()=>{
  const {send,env}=await fixture();
  assert.equal((await send({},other)).status,404);
  assert.equal((await send({target:buyer},other)).status,403);
  assert.equal((await send({target:other},lead)).status,403);
  assert.equal((await send({target:buyer},lead)).status,200);
  assert.equal((await send({target:buyer},admin)).status,200);
  assert.equal((await send({instance:"A"})).status,404);
  assert.equal((await send({profile_id:grant.profile_id})).status,400);
  assert.equal((await send({action:"confirm"})).status,400);
  const preview=await (await send()).json();
  assert.equal(preview.account_name,grant.account_name);
  assert.equal(preview.profile_id,undefined);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM account_assignments").first()).n,0);
  const confirm={action:"confirm",ref:preview.ref};
  assert.equal((await send(confirm,other)).status,404);
  for(const res of await Promise.all([send(confirm),send(confirm)])) {
    assert.equal(res.status,200);
    assert.match((await res.json()).assignment_ref,/^[a-f0-9]{64}$/);
  }
  assert.equal((await send()).status,409);
  assert.equal((await send(confirm)).status,200);
  for (const table of ["account_assignments","assignment_log","operational_assignment_receipts"])
    assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM "+table).first()).n,1);
  await env.DB.prepare("UPDATE account_assignments SET removed_at='later'").run();
  assert.equal((await send(confirm)).status,409);
});

test("grants are scoped, unambiguous, current and bound to the approved environment", async()=>{
  const empty = await fixture([]);
  assert.equal((await empty.send()).status,404);
  const dup=await fixture([grant,{...grant,account_name:"Other968"}]);
  assert.equal((await dup.send()).status,409);
  const {send,env,inventory}=await fixture([{...grant,account_name:"KLD_BFM_968"}]);
  const alias=await (await send({query:"FacebookMKTOBFM968"})).json();
  assert.equal(alias.alias,true);
  assert.equal((await send({environment:"unknown"})).status,503);
  inventory.rows[0].country="PE";
  env.WEB_APPROVED_INVENTORY=JSON.stringify(inventory);
  assert.equal((await send({action:"confirm",ref:alias.ref})).status,409);
  inventory.verified_ms-=3700000;
  env.WEB_APPROVED_INVENTORY=JSON.stringify(inventory);
  assert.equal((await send()).status,409);
});
test("no global access, no silent transfer, no confirmation after revocation", async()=>{
  const {send,env}=await fixture();
  assert.equal((await send({}, "unknown@example.test")).status,401);
  const {ref}=await (await send()).json();
  const confirm = {action:"confirm",ref};
  assert.equal((await send({...confirm,target:buyer},admin)).status,409);
  await env.DB.prepare("INSERT INTO account_assignments(user_email,account_name,ad_account_id,assigned_at) VALUES (?,?,?,'old')")
    .bind(other,"private-example","act_096801").run();
  const conflict=await send(confirm);
  assert.equal(conflict.status,409);
  assert.doesNotMatch(await conflict.text(),/private-example|other@example/);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM assignment_log").first()).n,0);
  delete env.WEB_APPROVED_INVENTORY;
  assert.equal((await send(confirm)).status,404);
});

test("revision change between scope and write rolls back the audit and receipt", async()=>{
  const {send,env}=await fixture();
  const {ref}=await (await send()).json();
  const batch=env.DB.batch.bind(env.DB);
  env.DB.batch=async statements=>{
    if(statements.some(s=>s.sql.includes("INSERT INTO operational_assignment_receipts")))
      await env.DB.prepare("UPDATE inventory_revision SET version=version+1").run();
    return batch(statements);
  };
  assert.equal((await send({action:"confirm",ref})).status,409);
  for(const table of ["account_assignments","assignment_log","operational_assignment_receipts"])
    assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM "+table).first()).n,0);
});


async function liveFixture() {
  const {folder_id, profile_id, workspace, multilogin_instance, ...row} = grant;
  const f = await fixture([{...row, resolve:"multilogin"}]);
  f.env.WEB_ONBOARDING_PROOF_KEY = crypto.randomUUID();
  const key = await crypto.subtle.importKey("raw",new TextEncoder().encode(f.env.WEB_ONBOARDING_PROOF_KEY),
    {name:"HMAC",hash:"SHA-256"},false,["sign"]);
  async function proof(challenge, extra={}) {
    const message = JSON.stringify({name:row.account_name+" - Synthetic",folder_id,profile_id,workspace,instance:multilogin_instance,workspace_id:"ws-b",
      at:Date.now(),action:"preview",ref:"",challenge,...extra});
    const signature = Buffer.from(await crypto.subtle.sign("HMAC",key,new TextEncoder().encode(message))).toString("hex");
    return {message,signature};
  }
  async function builder(body, actor) {
    const at = String(Math.floor(Date.now()/1000));
    const raw = new TextEncoder().encode("builder-add-v1:"+at+":"+actor);
    const signature = Buffer.from(await crypto.subtle.sign("HMAC",key,raw)).toString("hex");
    return f.send({instance:undefined,builder_country:"CL",...body},actor,
      {"X-Builder-Time":at,"X-Builder-Proof":signature});
  }
  return {...f,proof,builder,send:(body,actor)=>f.send({instance:undefined,...body},actor)};
}

test("admin resolves only approved provider metadata and assigns after confirmation",async()=>{
  const {send,env,proof}=await liveFixture();
  const target={target:buyer};
  for (const actor of [lead,buyer]) assert.equal((await send(target,actor)).status,404);
  assert.equal((await send({...target,query:"123"},admin)).status,404);
  assert.equal((await send({...target,instance:"A"},admin)).status,404);
  const {challenge}=await (await send(target,admin)).json();
  assert.match(challenge,/^[a-f0-9]{64}$/);
  const preview=await (await send({...target,proof:await proof(challenge)},admin)).json();
  assert.equal(preview.account_name,grant.account_name+" - Synthetic");
  assert.equal(preview.profile_id,undefined);
  const c={action:"confirm",ref:preview.ref};
  assert.equal((await send({...target,...c},admin)).status,403);
  assert.equal((await send({...target,...c,proof:await proof(challenge)},admin)).status,403);
  assert.equal((await send({...target,...c,proof:await proof(challenge,{...c,profile_id:crypto.randomUUID()})},admin)).status,409);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM account_assignments").first()).n,0);
  const moved=await proof(challenge,{...c,workspace_id:"another-id"});
  assert.equal((await send({...target,...c,proof:moved},admin)).status,409);
  const confirm={...target,...c,proof:await proof(challenge,c)};
  assert.equal((await send(confirm,admin)).status,200);
  assert.equal((await send(confirm,admin)).status,200);
  const {results}=await env.DB.prepare("SELECT * FROM account_assignments").all();
  assert.equal(results.length,1);
  for(const field of ["user_email","folder_id","profile_id","ad_account_id","country"])
    assert.equal(results[0][field],grant[field]);
});

test("wrong workspace, stale proof, forged binding or grant expiry fail closed",async()=>{
  const {send,proof,env,inventory}=await liveFixture();
  const {challenge}=await (await send({target:buyer},admin)).json();
  const preview=p=>send({target:buyer,proof:p},admin);
  for(const extra of [{workspace_id:""},{at:Date.now()-70000},{name:"Other968"},{challenge:"wrong"}])
    assert.equal((await preview(await proof(challenge,extra))).status,403);
  const good=await proof(challenge);
  assert.equal((await preview({...good,signature:"0".repeat(64)})).status,403);
  inventory.verified_ms-=3700000;
  env.WEB_APPROVED_INVENTORY=JSON.stringify(inventory);
  assert.equal((await preview(good)).status,409);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM account_assignments").first()).n,0);
});

for(const actor of [other,lead,admin]) test("Builder onboarding keeps registered owner for "+actor,async()=>{
  const {builder,env,proof,send}=await liveFixture();
  env.WEB_BUILDER_ALL_ACCOUNTS="1";
  assert.equal((await builder({},actor)).status,403);
  env.WEB_BUILDER_ONBOARDING="1";
  assert.equal((await send({builder_country:"CL"},actor)).status,403);
  assert.equal((await builder({target:actor},actor)).status,403);
  assert.equal((await builder({builder_country:"PE"},actor)).status,409);
  assert.equal((await builder({query:"missing"},actor)).status,404);
  const {challenge}=await (await builder({},actor)).json();
  assert.ok(challenge);
  const result=await (await builder({proof:await proof(challenge)},actor)).json();
  assert.equal(result.target,buyer);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM account_assignments").first()).n,0);
  const confirm={action:"confirm",ref:result.ref};
  confirm.proof=await proof(challenge,confirm);
  for (const r of await Promise.all([builder(confirm,actor),builder(confirm,actor)])) {
    assert.equal(r.status,200);
    assert.ok((await r.json()).assignment_ref);
  }
  const {results}=await env.DB.prepare("SELECT user_email,assigned_by FROM account_assignments").all();
  assert.equal(results.length,1);
  assert.equal(results[0].user_email,buyer);
  assert.equal(results[0].assigned_by,actor);
  const {operationalScope}=await import("../src/operational_scope.js");
  assert.equal((await operationalScope(env,other)).accounts.length,0);
  assert.equal((await operationalScope(env,other,true)).accounts.length,1);
});

async function firstUse() {
  const f = await liveFixture();
  const {env,inventory} = f;
  env.WEB_BUILDER_ALL_ACCOUNTS = env.WEB_BUILDER_ONBOARDING = "1";
  const row = inventory.rows[0];
  delete row.ad_account_id;
  row.ad_account_source = "desktop_map";
  const {user_email, workspace, ...account} = grant;
  f.source = {hub:inventory.hub, environment:inventory.environment,
    plan:{plan_id:"test", source_at:new Date().toISOString(),
      rows:[{...account, source:"desktop_map", owner:buyer,
        scope:"operational", binding_verified:true, ad_account_id:"act_096801"}]}};
  env.WEB_DESKTOP_INVENTORY = JSON.stringify(f.source);
  env.WEB_APPROVED_INVENTORY = JSON.stringify(inventory);
  return f;
}

test("first use needs an operator grant, trusted Desktop evidence and fresh provider match",async()=>{
  const {env,builder,proof,source,send} = await firstUse();
  assert.equal((await send({target:buyer},admin)).status,404);
  assert.equal((await builder({ad_account_id:"96801"},admin)).status,400);
  assert.equal((await builder({builder_country:"PE"},admin)).status,409);
  const {challenge} = await (await builder({},admin)).json();
  for (const suffix of ["Synthetic","Other"]) {
    const query = grant.account_name + " - " + suffix;
    const check = await (await builder({query},admin)).json();
    const preview = await builder({query,proof:await proof(check.challenge)},admin);
    assert.equal(preview.status,suffix === "Synthetic" ? 200 : 404);
  }
  const mismatch = await proof(challenge,{folder_id:"other"});
  assert.equal((await builder({proof:mismatch},admin)).status,409);
  const preview = await (await builder({proof:await proof(challenge)},admin)).json();
  assert.equal(preview.meta_suffix,"6801");
  assert.equal(preview.ad_account_id,undefined);
  const c = {action:"confirm",ref:preview.ref};
  const confirm = {...c,proof:await proof(challenge,c)};
  assert.equal((await builder(confirm,other)).status,403);
  const [row] = source.plan.rows;
  const original = env.WEB_DESKTOP_INVENTORY;
  for (const invalid of [null,{...source,environment:"wrong"},
      {...source,plan:{...source.plan,source_at:"2020-01-01T00:00:00Z"}}]) {
    env.WEB_DESKTOP_INVENTORY = JSON.stringify(invalid);
    assert.equal((await builder(confirm,admin)).status,409);
  }
  for (const rows of [[],[row,row],[{...row,binding_verified:false}],[{...row,owner:other}],
      [{...row,scope:"hidden"}],[{...row,country:"PE"}],[{...row,ad_account_id:"wrong"}],
      [row,{...row,account_name:"Alias"}]]) {
    env.WEB_DESKTOP_INVENTORY = JSON.stringify({...source,plan:{...source.plan,rows}});
    assert.equal((await builder(confirm,admin)).status,409);
  }
  env.WEB_DESKTOP_INVENTORY = original;
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM account_assignments").first()).n,0);
  await Promise.all([builder(confirm,admin),builder(confirm,admin)]);
  const {results} = await env.DB.prepare("SELECT * FROM account_assignments").all();
  assert.equal(results.length,1);
  assert.equal(results[0].ad_account_id,"96801");
  assert.equal(results[0].user_email,buyer);
});

test("first use invalidates preview after actor role or owner availability changes",async()=>{
  const {env,builder,proof} = await firstUse();
  const {challenge} = await (await builder({},admin)).json();
  const {ref} = await (await builder({proof:await proof(challenge)},admin)).json();
  const c = {action:"confirm",ref};
  await env.DB.prepare("UPDATE users SET role='buyer' WHERE email=?").bind(admin).run();
  const fresh = await (await builder({},admin)).json();
  assert.equal((await builder({...c,proof:await proof(fresh.challenge,c)},admin)).status,409);
  await env.DB.prepare("UPDATE users SET disabled=1 WHERE email=?").bind(buyer).run();
  assert.equal((await builder({...c,proof:await proof(challenge,c)},admin)).status,404);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM account_assignments").first()).n,0);
});
