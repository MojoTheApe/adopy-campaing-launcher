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
  const send = (body={}, actor=buyer) => worker.fetch(new Request(hub+"/v1/web-onboarding", {
    method:"POST",headers:{Authorization:"Bearer "+keys[actor]},body:JSON.stringify({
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

function liveFixture(t) {
  const {folder_id, profile_id, ...row} = grant;
  const profile = {name: row.account_name + " - Synthetic", folder_id, profile_id};
  const state = {calls:0, profiles:[profile], folders:[{folderID:folder_id}]};
  t.mock.method(globalThis, "fetch", async (url, options) => {
    state.calls++;
    assert.equal(options.redirect,"error");
    if (url === "https://api.multilogin.com/profile/search") {
      assert.equal(JSON.parse(options.body).search_text,row.account_name);
      return Response.json({data:{profiles:state.profiles}});
    }
    assert.equal(url,"https://api.multilogin.com/workspace/folders");
    return Response.json({data:{folders:state.folders}});
  });
  return fixture([{...row, resolve:"multilogin"}]).then(f => {
    Object.assign(f.env,{WEB_MLX_READ_B:"fixture",WEB_MLX_WORKSPACE_B:row.workspace});
    return {...f,state,profile};
  });
}

test("admin resolves only approved provider metadata and assigns after confirmation",async t=>{
  const {send,state,profile,env}=await liveFixture(t);
  const target={target:buyer};
  for (const actor of [lead,buyer]) assert.equal((await send(target,actor)).status,404);
  assert.equal((await send({...target,query:"123"},admin)).status,404);
  assert.equal((await send({...target,instance:"A"},admin)).status,404);
  assert.equal(state.calls,0);
  const preview=await (await send(target,admin)).json();
  assert.equal(preview.account_name,profile.name);
  assert.equal(preview.profile_id,undefined);
  assert.equal(preview.folder_id,undefined);
  const confirm={...target,action:"confirm",ref:preview.ref};
  state.profiles=[{...profile,profile_id:crypto.randomUUID()}];
  assert.equal((await send(confirm,admin)).status,409);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM account_assignments").first()).n,0);
  state.profiles=[profile];
  assert.equal((await send(confirm,admin)).status,200);
  assert.equal((await send(confirm,admin)).status,200);
  const {results}=await env.DB.prepare("SELECT * FROM account_assignments").all();
  assert.equal(results.length,1);
  for(const field of ["user_email","folder_id","profile_id","ad_account_id","country"])
    assert.equal(results[0][field],grant[field]);
});

test("provider ambiguity, wrong workspace, absent folder or missing grant fail closed",async t=>{
  const {send,state,profile,env}=await liveFixture(t);
  const preview=()=>send({target:buyer},admin);
  env.WEB_MLX_WORKSPACE_B="other";
  assert.equal((await preview()).status,503);
  assert.equal(state.calls,0);
  env.WEB_MLX_WORKSPACE_B=grant.workspace;
  state.profiles=[profile,profile];
  assert.equal((await preview()).status,503);
  state.profiles=[{...profile,name:"Other968"}];
  assert.equal((await preview()).status,404);
  state.profiles=[profile];
  state.folders=[];
  assert.equal((await preview()).status,503);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM account_assignments").first()).n,0);
});
