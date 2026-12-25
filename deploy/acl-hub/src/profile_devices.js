// The device has no user API key, dashboard access, or coordinator capability.
import { sha256hex } from "./auth.js";
import { json } from "./respond.js";
import { operationalScope } from "./operational_scope.js";
import { bindingOf, holds } from "./operational_state.js";

const reply = (data, status = 200) => json(data, status, { "cache-control": "no-store" });
const denied = () => reply({error:"device not authorized"},403);
const conflict = () => reply({error:"stale device operation"},409);
const TTL = 30000;

// Fences and device registration must all still hold in the write transaction.
function guards(db, version, device, record) {
  return [
    db.prepare("SELECT CASE WHEN version=? THEN 1 ELSE json('stale') END FROM inventory_revision WHERE id=1").bind(version),
    db.prepare(`SELECT CASE WHEN EXISTS(SELECT 1 FROM profile_devices WHERE device=? AND employee=?
      AND revoked=0 AND token_sha=?) THEN 1 ELSE json('revoked') END`)
      .bind(device.device,device.employee,device.token_sha),
    db.prepare(`SELECT CASE WHEN EXISTS(SELECT 1 FROM profile_ownership WHERE profile_id=? AND revision=?
      AND owner=? AND epoch=?) THEN 1 ELSE json('changed') END`)
      .bind(record.profile_id,record.revision,record.owner,record.epoch),
  ];
}

export async function deviceState(db, email, binding, record, input, now) {
  const device = await db.prepare("SELECT * FROM profile_devices WHERE employee=? AND device=?")
    .bind(email,input.owner).first();
  const cmd = await db.prepare("SELECT * FROM profile_commands WHERE profile_id=?").bind(binding.profile_id).first();
  const local = record?.owner?.startsWith("device:");
  const current = local && cmd && holds(record.binding_ref, binding) &&
    cmd.binding_ref === binding.binding_ref && cmd.epoch === record.epoch - Number(record.phase === "closing");
  const online = device && !device.revoked && device.last_seen > now - TTL;
  if (input.operation === "device") {
    if (!local) return reply({state: !device ? null : online ? "available" : "offline"});
    if (!current) return reply({state:null}); // explicitly manual reservation
    if (!device || device.revoked || device.token_sha !== cmd.token_sha || cmd.device !== record.owner)
      return reply({state:"attention"});
    if (!online) return reply({state:"offline"});
    if (record.phase === "closing") {
      const uncertain = ["starting","dispatching","uncertain"].includes(cmd.state) ||
        (cmd.state==="stopping" ? cmd.report_until<=now : record.updated_at+TTL<=now);
      return reply({state:uncertain ? "attention" : "closing"});
    }
    if (cmd.state === "pending" && cmd.deadline <= now) return reply({state:"failed"});
    if (["starting","dispatching"].includes(cmd.state)) return reply({state:cmd.report_until <= now ? "attention" : "pending"});
    return reply({state:cmd.state});
  }
  return denied();
}

// The command belongs to one person's assignment (binding_ref), the profile lease to the profile.
// Executed inside the same transaction that confirms server closure.
export function enqueue(db, employee, record, now) {
  return [
    db.prepare(`INSERT INTO profile_commands
      (profile_id,device,token_sha,epoch,binding_ref,command_id,deadline,state)
      SELECT ?,device,token_sha,?,?,?,?,'pending' FROM profile_devices
      WHERE employee=? AND device=? AND revoked=0 AND last_seen>?
      ON CONFLICT(profile_id) DO UPDATE SET device=excluded.device, token_sha=excluded.token_sha,
      epoch=excluded.epoch, binding_ref=excluded.binding_ref, command_id=excluded.command_id,
      deadline=excluded.deadline, state='pending', receipt=NULL, report_until=NULL
      WHERE profile_commands.epoch < excluded.epoch`)
      .bind(record.profile_id,record.epoch,record.binding_ref,crypto.randomUUID(),now+TTL,employee,record.owner,now-TTL),
    db.prepare("SELECT CASE WHEN changes()=1 THEN 1 ELSE json('offline') END"),
  ];
}

async function exchange(request, env) {
  const db=env.DB;
  const auth=request.headers.get("Authorization") || "";
  if (!/^Bearer [a-f0-9]{64}$/.test(auth)) return denied();
  const hash=await sha256hex(auth.slice(7));
  const device=await db.prepare("SELECT * FROM profile_devices WHERE token_sha=? AND revoked=0").bind(hash).first();
  if (!device) return denied();
  const input=await request.json();
  if (input?.device !== device.device || input.employee !== device.employee || input.protocol !== 1 ||
      !["poll","redeem","confirm","report"].includes(input.op)) return denied();
  const scope=await operationalScope(env,device.employee);
  if (!scope) return denied();
  const now=Date.now();
  if (now - device.last_seen >= 10000)
    await db.prepare("UPDATE profile_devices SET last_seen=? WHERE token_sha=? AND revoked=0").bind(now,hash).run();
  const candidates=await db.prepare(`SELECT c.*, p.epoch AS live_epoch,p.phase,p.expires_at,p.owner,
    p.target,p.revision,p.updated_at FROM profile_commands c JOIN profile_ownership p ON p.profile_id=c.profile_id
    AND p.owner=c.device
    WHERE c.device=? AND c.token_sha=? AND (p.epoch=c.epoch OR p.epoch=c.epoch+1)
    ORDER BY p.updated_at`).bind(device.device,hash).all();
  for (const cmd of candidates.results) {
    if (input.op !== "poll" && input.id !== cmd.command_id) continue;
    const closing=cmd.phase === "closing" && cmd.live_epoch === cmd.epoch+1 && cmd.target?.startsWith("server:");
    if (!closing && (cmd.phase !== "owned" || cmd.epoch !== cmd.live_epoch || cmd.expires_at<=now)) continue;
    const rows=scope.accounts.filter(r=>r.user_email===device.employee);
    const binding=(await Promise.all(rows.map(row=>bindingOf(row)))).find(b=>b?.binding_ref===cmd.binding_ref);
    if (!binding || binding.profile_id !== cmd.profile_id) continue;
    const action=closing ? "close" : "open";
    const record={...cmd,epoch:cmd.live_epoch};
    const fence=guards(db,scope.version,device,record);
    const dispatchable=closing ? ["opened","pending","failed"].includes(cmd.state) &&
      now < cmd.updated_at+TTL : cmd.state==="pending" && now<cmd.deadline;
    if (input.op==="poll") {
      if (!dispatchable) continue;
      return reply({command:{id:cmd.command_id,epoch:cmd.live_epoch,action,profile:cmd.profile_id}});
    }
    if (input.epoch!==cmd.live_epoch || input.action!==action) return conflict();
    if (input.op==="redeem") {
      if (!dispatchable) return conflict();
      const receipt=crypto.randomUUID();
      const until=Math.min(closing ? cmd.updated_at+TTL : Math.min(cmd.deadline,cmd.expires_at), now+10000);
      const update=db.prepare(`UPDATE profile_commands SET receipt=?,report_until=?,state=?
        WHERE command_id=? AND state=?`).bind(receipt,now+180000,closing?"stopping":"starting",cmd.command_id,cmd.state);
      await db.batch([...fence,update,db.prepare("SELECT CASE WHEN changes()=1 THEN 1 ELSE json('busy') END")]);
      return reply({receipt,until,device:device.device,employee:device.employee,action,epoch:cmd.live_epoch,
        profile:cmd.profile_id,folder:binding.folder_id,instance:binding.multilogin_instance});
    }
    if (input.op==="confirm") {
      if (closing || cmd.state!=="starting" || !cmd.receipt || input.receipt!==cmd.receipt ||
          now >= cmd.deadline || now >= cmd.report_until) return conflict();
      await db.batch([...fence,db.prepare("UPDATE profile_commands SET state='dispatching' WHERE command_id=? AND receipt=? AND state='starting'")
        .bind(cmd.command_id,cmd.receipt),db.prepare("SELECT CASE WHEN changes()=1 THEN 1 ELSE json('duplicate') END")]);
      return reply({ok:true});
    }
    const reportable=closing ? cmd.state==="stopping" :
      cmd.state==="dispatching" || (cmd.state==="starting" && input.result==="failed");
    if (!reportable || !cmd.receipt || cmd.receipt!==input.receipt ||
        now>=cmd.report_until || ![closing?"closed":"opened","failed"].includes(input.result)) return conflict();
    const state=closing && input.result==="failed" ? "uncertain" : input.result;
    const update=db.prepare("UPDATE profile_commands SET state=?,receipt=NULL WHERE command_id=? AND receipt=?")
      .bind(state,cmd.command_id,cmd.receipt);
    const batch=[...fence,update,db.prepare("SELECT CASE WHEN changes()=1 THEN 1 ELSE json('duplicate') END")];
    if (input.result==="closed") {
      batch.push(db.prepare(`UPDATE profile_ownership SET owner=target,target=NULL,epoch=epoch+1,revision=revision+1,
        phase='owned',updated_at=?,expires_at=? WHERE profile_id=?`).bind(now,now+28800000,cmd.profile_id));
      batch.push(db.prepare(`INSERT INTO profile_ownership_audit
        (profile_id,binding_ref,epoch,revision,actor,operation,phase,owner,target,accepted_at)
        VALUES (?,?,?,?,?,'device_return','owned',?,NULL,?)`)
        .bind(cmd.profile_id,cmd.binding_ref,cmd.live_epoch+1,cmd.revision+1,device.employee,cmd.target,now));
    }
    await db.batch(batch);
    return reply({ok:true});
  }
  return input.op==="poll" ? reply({command:null}) : conflict();
}

export async function deviceExchange(request,env) {
  try { return await exchange(request,env); } catch { return conflict(); }
}
