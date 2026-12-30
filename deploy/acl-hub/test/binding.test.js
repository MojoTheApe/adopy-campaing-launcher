import { test } from "node:test";
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const SECRET = ["user", "secret", "z".repeat(20)].join("_");
const COORD = "coordinator-" + "c".repeat(30);
const [ADMIN, LEAD, ME, OTHER] = ["admin", "lead", "me", "other"].map((n) => `${n}@example.com`);
const P1 = randomUUID(), P2 = randomUUID();

async function setup() {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: "o".repeat(30), USER_KEY_SECRET: SECRET,
    ALLOWED_EMAIL_DOMAINS: "example.com", PROFILE_COORDINATOR_KEY: COORD };
  for (const [email, role] of [[ADMIN, "admin"], [LEAD, "team_lead"], [ME, "buyer"], [OTHER, "buyer"]])
    await env.DB.prepare("INSERT INTO users (email, name, role, created_at, disabled) VALUES (?, ?, ?, 'x', 0)").bind(email, email, role).run();
  await env.DB.prepare("INSERT INTO teams (id, name, created_at) VALUES ('t1', 'T', 'x')").run();
  for (const [email, role] of [[LEAD, "lead"], [ME, "member"]])
    await env.DB.prepare("INSERT INTO team_memberships (team_id, user_email, team_role, added_at) VALUES ('t1', ?, ?, 'x')").bind(email, role).run();
  const key = Object.fromEntries(await Promise.all([ADMIN, LEAD, ME, OTHER].map(async (e) =>
    [e, (await makeUserKey(env, e, Math.floor(Date.now() / 1000))).key])));
  const call = async (who, method, path, body, headers = {}) => {
    const res = await worker.fetch(new Request("https://hub" + path, { method,
      headers: { ...(who ? { Authorization: `Bearer ${key[who]}` } : {}), ...headers },
      ...(body ? { body: JSON.stringify(body) } : {}) }), env);
    return { status: res.status, body: await res.json() };
  };
  const bind = (who, account_name, fields) => call(who, "POST", "/v1/my-accounts/binding", { account_name, fields });
  const scope = async (who) => (await call(who, "GET", "/v1/operational-scope")).body.accounts;
  return { env, call, bind, scope };
}

test("added account becomes ready in two steps: profile, then the ad account read inside it", async () => {
  const { env, call, bind, scope } = await setup();
  await call(ME, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Doc1", country: "BR" }] });
  let [row] = await scope(ME);
  assert.deepEqual([row.ready, row.preparable], [false, undefined]);
  assert.equal((await bind(ME, "doc1", { profile_id: P1, folder_id: "f1", multilogin_instance: "a" })).status, 200);
  [row] = await scope(ME);
  assert.deepEqual([row.ready, row.preparable, row.country], [false, true, "BR"]);

  // The server opens the profile to read the number, and keeps it afterwards.
  const own = (ref, operation, extra = {}) => call(ME, "POST", "/v1/profile-ownership",
    { assignment_ref: ref, operation, ...extra }, { "X-ACL-Profile-Coordinator": COORD });
  const owner = "server:web1";
  assert.equal((await own(row.assignment_ref, "inspect")).body.phase, "uninitialized");
  assert.equal((await own(row.assignment_ref, "bootstrap", { owner, epoch: 0, confirmed_closed: true })).body.phase, "owned");
  assert.equal((await own(row.assignment_ref, "device", { owner: "device:x", epoch: 1 })).status, 403);

  const done = await bind(ME, "Doc1", { ad_account_id: "101" });
  assert.equal(done.body.row.ad_account_id, "act_101");
  [row] = await scope(ME);
  assert.deepEqual([row.ready, row.preparable, row.canonical_id], [true, undefined, "101"]);
  assert.equal((await own(row.assignment_ref, "check", { owner, epoch: 1 })).body.phase, "owned");
  assert.equal((await bind(ME, "Doc1", { ad_account_id: "act_101" })).body.changed, false);
  const log = (await env.DB.prepare("SELECT * FROM assignment_binding_log ORDER BY id").all()).results;
  assert.equal(log.length, 2);
  assert.equal(JSON.parse(log[1].before_json).ad_account_id, null);
});

test("a buyer cannot touch another person's account; lead and admin reach their scope", async () => {
  const { call, bind, scope } = await setup();
  await call(ME, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Mine" }] });
  await call(OTHER, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Theirs" }] });
  assert.equal((await bind(ME, "Theirs", { country: "BR" })).status, 403);
  assert.equal((await bind(ME, "Unknown", { country: "BR" })).status, 403);
  assert.equal((await bind(null, "Mine", { country: "BR" })).status, 401);
  assert.equal((await bind(LEAD, "Mine", { country: "BR" })).status, 200);
  assert.equal((await bind(LEAD, "Theirs", { country: "BR" })).status, 403);
  assert.equal((await bind(ADMIN, "Theirs", { country: "CL" })).status, 200);
  assert.equal((await scope(OTHER))[0].country, "CL");
});

test("an ad account that works through another profile is refused, and nothing is written", async () => {
  const { call, bind, scope } = await setup();
  await call(OTHER, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Theirs" }] });
  await bind(OTHER, "Theirs", { profile_id: P1, folder_id: "f", ad_account_id: "act_7" });
  await call(ME, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Mine" }] });
  assert.equal((await bind(ME, "Mine", { profile_id: P2, folder_id: "f", ad_account_id: "0007" })).body.code, "ad_account_taken");
  assert.equal((await bind(ME, "Mine", { profile_id: P1, folder_id: "f", ad_account_id: "8" })).body.code, "profile_taken");
  assert.equal((await scope(ME))[0].profile_id, null);
  assert.equal((await scope(OTHER))[0].ready, true);
});

test("a profile of an account with another name is refused with that name; under the right name it is shared", async () => {
  const { call, bind, scope } = await setup();
  await call(OTHER, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Theirs" }] });
  await bind(OTHER, "Theirs", { profile_id: P1, folder_id: "f", multilogin_instance: "A", ad_account_id: "act_7" });
  await call(ME, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Mine" }] });
  const wrong = await bind(ME, "Mine", { profile_id: P1.replaceAll("-", "").toUpperCase(), folder_id: "f" });
  assert.deepEqual([wrong.status, wrong.body.code, wrong.body.account_name], [409, "profile_taken", "Theirs"]);
  assert.deepEqual((await scope(ME)).map((r) => [r.profile_id, r.ready]), [[null, false]]);
  const add = async (row) => (await call(ME, "POST", "/v1/my-accounts/add", { share: true, rows: [row] })).body.results[0].status;
  assert.equal(await add({ account_name: "Other", profile_id: P1, folder_id: "f" }), "taken");
  assert.equal(await add({ account_name: "Theirs" }), "added");
  const mine = (await scope(ME)).find((r) => r.account_name === "Theirs");
  assert.deepEqual([mine.canonical_id, mine.ready], ["7", true]);
  assert.equal((await scope(OTHER))[0].ready, true);
});

test("one account of two people: ready for both, completed for both, changed only by someone who sees both", async () => {
  const { env, call, bind, scope } = await setup();
  const share = async (who, row) => (await call(who, "POST", "/v1/my-accounts/add", { share: true, rows: [row] })).body.results[0];
  assert.equal((await share(OTHER, { account_name: "KLD_BFL_B98" })).status, "added");
  assert.deepEqual(await share(ME, { account_name: "kld_bfl_b98" }), { account_name: "kld_bfl_b98", status: "added", shared: true, by_name: OTHER });
  assert.equal((await share(ME, { account_name: "KLD_BFL_B98" })).status, "already_mine");
  // One person links it: the other one gets the same profile and ad account.
  assert.equal((await bind(ME, "kld_bfl_b98", { profile_id: P1, folder_id: "f", multilogin_instance: "A", ad_account_id: "7", country: "CL" })).status, 200);
  const [mine] = await scope(ME), [theirs] = await scope(OTHER);
  assert.deepEqual([mine.ready, theirs.ready, theirs.canonical_id, theirs.country], [true, true, "7", null]);
  assert.notEqual(mine.assignment_ref, theirs.assignment_ref);
  // A colleague outside the scope keeps working with the same profile.
  assert.equal((await bind(ME, "kld_bfl_b98", { profile_id: P2, folder_id: "f" })).body.code, "shared");
  assert.deepEqual(await scope(OTHER), [theirs]);
  await env.DB.prepare("UPDATE users SET role = 'admin' WHERE email = ?").bind(ME).run();
  assert.equal((await bind(ME, "kld_bfl_b98", { profile_id: P2, folder_id: "f" })).status, 200);
  assert.deepEqual((await scope(OTHER)).map((r) => [r.profile_id, r.ready]), [[P2, true]]);
  // Taking it from one person leaves it with the other.
  await env.DB.prepare("UPDATE account_assignments SET removed_at = 'x' WHERE user_email = ?").bind(ME).run();
  assert.equal((await scope(OTHER))[0].ready, true);
});

test("sharing takes the binding from the holder; a contradicting row never breaks the holder", async () => {
  const { call, bind, scope } = await setup();
  await call(OTHER, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "KLD_BFL_B98", country: "BR" }] });
  await bind(OTHER, "KLD_BFL_B98", { profile_id: P1, folder_id: "f1", multilogin_instance: "A", ad_account_id: "7" });
  const before = await scope(OTHER);
  const add = async (row) => (await call(ME, "POST", "/v1/my-accounts/add", { share: true, rows: [row] })).body.results[0].status;
  assert.equal(await add({ account_name: "KLD_BFL_B98", profile_id: P2, folder_id: "f1" }), "taken");
  assert.equal(await add({ account_name: "Else", ad_account_id: "7", profile_id: P2 }), "taken");
  assert.equal(await add({ account_name: "FacebookMKTOBFLB98" }), "added");
  assert.deepEqual((await scope(ME)).map((r) => [r.profile_id, r.canonical_id, r.country, r.ready]), [[P1, "7", "BR", true]]);
  assert.deepEqual(await scope(OTHER), before);
  assert.equal((await call(ME, "POST", "/v1/my-accounts/add", { share: "yes", rows: [{ account_name: "Z" }] })).status, 400);
});

test("an admin gives a held account to one more person; without share it is still refused", async () => {
  const { call, bind, scope } = await setup();
  await call(OTHER, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Acc" }] });
  await bind(OTHER, "Acc", { profile_id: P1, folder_id: "f1", multilogin_instance: "A", ad_account_id: "7" });
  const body = { user_email: ME, rows: [{ account_name: "Acc" }] };
  assert.equal((await call(ADMIN, "POST", "/api/assignments", body)).status, 409);
  assert.equal((await call(ADMIN, "POST", "/api/assignments", { ...body, share: true })).status, 200);
  assert.deepEqual([(await scope(ME))[0].ready, (await scope(OTHER))[0].ready], [true, true]);
});

test("one account under two names of one person, one for each country, works under both", async () => {
  const { env, call, bind, scope } = await setup();
  const add = async (who, name) => (await call(who, "POST", "/v1/my-accounts/add", { share: true, rows: [{ account_name: name, country: name.slice(-2) }] })).body.results[0].status;
  assert.equal(await add(ME, "Elf191 SA"), "added");
  await bind(ME, "Elf191 SA", { profile_id: P1, folder_id: "f", multilogin_instance: "A", ad_account_id: "7" });
  assert.equal(await add(ME, "Elf191 PE"), "added");
  // The name alone copies nothing and blocks nothing; the same profile makes it the same account.
  assert.deepEqual((await scope(ME)).map((r) => [r.account_name, r.profile_id, r.ready]), [["Elf191 PE", null, false], ["Elf191 SA", P1, true]]);
  assert.equal((await bind(ME, "Elf191 PE", { profile_id: P1 })).body.row.ad_account_id, "act_7");
  const view = async (who) => (await scope(who)).map((r) => [r.account_name, r.country, r.profile_id, r.ready]).sort();
  assert.deepEqual(await view(ME), [["Elf191 PE", "PE", P1, true], ["Elf191 SA", "SA", P1, true]]);
  // A colleague shares it, and a new profile reaches every row.
  assert.equal(await add(OTHER, "Elf191"), "added");
  assert.equal((await scope(OTHER))[0].profile_id, null);
  assert.equal((await bind(OTHER, "Elf191", { profile_id: P1 })).status, 200);
  assert.deepEqual((await view(OTHER)).map((r) => r[3]), [true]);
  // Changing one name alone would silently move the other one: refused, for the person and for an admin.
  const before = [await scope(ME), await scope(OTHER)];
  for (const who of [ME, ADMIN]) for (const fields of [{ profile_id: P2, folder_id: "f", ad_account_id: "55" }, { ad_account_id: "55" }, { profile_id: P2 }]) {
    const refused = await bind(who, "Elf191 PE", fields);
    assert.deepEqual([refused.status, refused.body.code, refused.body.account_name], [409, "two_names", "Elf191 SA"], JSON.stringify(fields));
  }
  assert.deepEqual([await scope(ME), await scope(OTHER)], before);
  assert.equal((await bind(ME, "Elf191 PE", { page_id: "9" })).status, 200);       // personal fields stay free
  // Without the colleague both names move together in one assign.
  const assign = (rows, who = ADMIN) => call(who, "POST", "/api/assignments", { user_email: ME, share: true, rows });
  assert.equal((await assign([{ account_name: "Elf191 SA", profile_id: P2 }, { account_name: "Elf191 PE", profile_id: P2 }])).status, 409);
  await env.DB.prepare("UPDATE account_assignments SET removed_at = 'x' WHERE user_email = ?").bind(OTHER).run();
  assert.equal((await assign([{ account_name: "Elf191 SA", profile_id: P2 }, { account_name: "Elf191 PE", profile_id: P2 }])).status, 200);
  assert.deepEqual((await view(ME)).map((r) => [r[2], r[3]]), [[P2, true], [P2, true]]);
  // The same request again, with names only and with one name only, changes nothing.
  for (const rows of [[{ account_name: "Elf191 SA" }, { account_name: "Elf191 PE" }], [{ account_name: "Elf191 PE" }], [{ account_name: "Elf191 SA", profile_id: P2, ad_account_id: "7" }, { account_name: "Elf191 PE", profile_id: P2, ad_account_id: "7" }]]) {
    assert.equal((await assign(rows)).status, 200);
    assert.deepEqual((await view(ME)).map((r) => [r[2], r[3]]), [[P2, true], [P2, true]]);
  }
  // Two names that already contradict each other: bringing one back into agreement moves nothing else.
  await env.DB.prepare("UPDATE account_assignments SET ad_account_id = 'act_8' WHERE account_name = 'Elf191 PE' AND user_email = ?").bind(ME).run();
  assert.deepEqual((await view(ME)).map((r) => r[3]), [false, false]);
  assert.equal((await bind(ME, "Elf191 PE", { ad_account_id: "7" })).status, 200);
  assert.deepEqual((await view(ME)).map((r) => [r[2], r[3]]), [[P2, true], [P2, true]]);
  // Two new names of one account that contradict each other.
  assert.equal((await assign([{ account_name: "Doc7 SA", profile_id: P1, ad_account_id: "8" }, { account_name: "Doc7 PE", profile_id: P1, ad_account_id: "9" }])).status, 409);
  // Self-add never takes values of an existing name that it does not write.
  const both = await call(ME, "POST", "/v1/my-accounts/add", { share: true, rows: [{ account_name: "Elf191 SA", profile_id: P1 }, { account_name: "Elf191 MX", ad_account_id: "7" }] });
  assert.deepEqual(both.body.results.map((r) => r.status), ["already_mine", "added"]);
  assert.deepEqual((await view(ME)).map((r) => [r[2], r[3]]), [[P2, true], [P2, true], [P2, true]]);
  // The same ad account with another profile contradicts the first name and changes nothing.
  const res = await call(ADMIN, "POST", "/api/assignments", { user_email: ME, share: true, rows: [{ account_name: "Elf191 CO", profile_id: P1, ad_account_id: "7" }] });
  assert.equal(res.status, 409);
  assert.equal((await view(ME)).length, 3);
  // Another account number under the same first word is an account of its own.
  assert.equal((await assign([{ account_name: "Elf191 CO", profile_id: P1, ad_account_id: "88", folder_id: "f" }])).status, 200);
  assert.deepEqual((await view(ME)).map((r) => r[3]), [true, true, true, true]);
});

test("accounts that share only the first word are different accounts", async () => {
  const { call, bind, scope } = await setup();
  const add = async (who, row) => (await call(who, "POST", "/v1/my-accounts/add", { share: true, rows: [row] })).body.results[0];
  await add(OTHER, { account_name: "KLD B90" });
  await bind(OTHER, "KLD B90", { profile_id: P1, folder_id: "f", multilogin_instance: "A", ad_account_id: "9090" });
  const [theirs] = await scope(OTHER);
  assert.deepEqual(await add(ME, { account_name: "KLD B93" }), { account_name: "KLD B93", status: "added" });
  assert.deepEqual((await scope(ME)).map((r) => [r.account_name, r.profile_id, r.ad_account_id, r.ready]), [["KLD B93", null, null, false]]);
  // The colleague's profile or ad account cannot be taken under this name, neither by binding nor by adding or assigning.
  const taken = await bind(ME, "KLD B93", { profile_id: P1 });
  assert.deepEqual([taken.status, taken.body.code, taken.body.account_name], [409, "profile_taken", "KLD B90"]);
  assert.equal((await bind(ME, "KLD B93", { ad_account_id: "9090" })).body.code, "ad_account_taken");
  for (const extra of [{ profile_id: P1 }, { ad_account_id: "9090" }, { profile_id: P1, ad_account_id: "9090" }]) {
    assert.equal((await add(ME, { account_name: "KLD Media", ...extra })).status, "taken");
    assert.equal((await call(ADMIN, "POST", "/api/assignments", { user_email: ME, share: true, rows: [{ account_name: "KLD B93", ...extra }] })).status, 409);
  }
  // Both work side by side, also for one person, and the same full name is still shared.
  assert.equal((await bind(ME, "KLD B93", { profile_id: P2, folder_id: "f", ad_account_id: "9393" })).status, 200);
  assert.deepEqual(await scope(OTHER), [theirs]);
  assert.equal((await scope(ME))[0].ready, true);
  assert.equal((await add(ME, { account_name: "kld  b90" })).shared, true);
  assert.deepEqual((await scope(ME)).map((r) => [r.ad_account_id, r.ready]).sort(), [["act_9090", true], ["act_9393", true]]);
});

test("sharing on assign never writes a row that contradicts the holder", async () => {
  const { env, call, bind, scope } = await setup();
  await call(OTHER, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Acc" }, { account_name: "Second" }] });
  await bind(OTHER, "Acc", { profile_id: P1, folder_id: "f1", multilogin_instance: "A" });
  await bind(OTHER, "Second", { profile_id: P2, folder_id: "f1", multilogin_instance: "A", ad_account_id: "99" });
  await env.DB.prepare("INSERT INTO lead_watch (lead_email, buyer_email, added_by, added_at) VALUES (?, ?, 'x', 'x')").bind(LEAD, ME).run();
  const before = await scope(OTHER);
  for (const row of [{ account_name: "Acc", profile_id: P2 }, { account_name: "Acc", ad_account_id: "99" },
    { account_name: "New", profile_id: P1 }, { account_name: "New", ad_account_id: "act_099" }]) {
    for (const who of [LEAD, ADMIN]) {
      const res = await call(who, "POST", "/api/assignments", { user_email: ME, share: true, rows: [row] });
      assert.deepEqual([res.status, res.body.error], [409, "taken"], JSON.stringify(row));
      if (who === LEAD || row.account_name === "New") assert.equal("now_at" in res.body, false);
    }
  }
  assert.deepEqual([await scope(ME), await scope(OTHER)], [[], before]);
  // Somebody changes an assignment between the read and the write: nothing is written.
  const batch = env.DB.batch.bind(env.DB);
  let armed = true;
  env.DB.batch = async (statements) => {
    if (armed && statements.some((s) => /INSERT INTO account_assignments/.test(s.sql))) {
      armed = false;
      await env.DB.prepare("UPDATE account_assignments SET country = 'PE' WHERE user_email = ? AND account_name = 'Acc'").bind(OTHER).run();
    }
    return batch(statements);
  };
  assert.equal((await call(ADMIN, "POST", "/api/assignments", { user_email: ME, share: true, rows: [{ account_name: "Acc" }] })).status, 503);
  armed = true;
  assert.equal((await call(ME, "POST", "/v1/my-accounts/add", { share: true, rows: [{ account_name: "Acc" }] })).body.results[0].status, "retry");
  assert.deepEqual(await scope(ME), []);
  assert.equal((await call(ME, "POST", "/v1/my-accounts/add", { share: true, rows: [{ account_name: "Acc" }] })).body.results[0].status, "added");
});

test("bad input is refused and an empty value never erases", async () => {
  const { call, bind, scope } = await setup();
  await call(ME, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Mine", country: "BR" }] });
  for (const fields of [null, {}, { country: "" }, { proxy_host: "x" }, { profile_id: "nope" }, { ad_account_id: "abc" },
    { multilogin_instance: "C" }, { folder_id: "a b" }, { country: 5 }])
    assert.equal((await bind(ME, "Mine", fields)).status, 400, JSON.stringify(fields));
  assert.equal((await bind(ME, "Mine", { country: "", page_id: "9" })).status, 200);
  const [row] = await scope(ME);
  assert.deepEqual([row.country, row.page_id], ["BR", "9"]);
});

test("an assignment reference survives other people's accounts but not a change of people", async () => {
  const { env, call, bind, scope } = await setup();
  await call(ME, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Doc1", country: "BR" }] });
  await bind(ME, "Doc1", { profile_id: P1, folder_id: "f1", multilogin_instance: "A", ad_account_id: "101" });
  const [before] = await scope(ME);
  await call(OTHER, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Doc2", country: "CL" }] });
  await bind(OTHER, "Doc2", { profile_id: P2, folder_id: "f1", multilogin_instance: "A", ad_account_id: "102" });
  assert.equal((await scope(ME))[0].assignment_ref, before.assignment_ref);
  await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(ME).run();
  await env.DB.prepare("UPDATE users SET disabled = 0 WHERE email = ?").bind(ME).run();
  const [restored] = await scope(ME);
  assert.notEqual(restored.assignment_ref, before.assignment_ref);
  await env.DB.prepare("UPDATE account_assignments SET removed_at = 'x' WHERE account_name = 'Doc1'").run();
  await env.DB.prepare("UPDATE account_assignments SET removed_at = NULL WHERE account_name = 'Doc1'").run();
  assert.notEqual((await scope(ME))[0].assignment_ref, restored.assignment_ref);
});

test("in Web adding a new name cannot take or break an account somebody else works with", async () => {
  const { env, call, bind, scope } = await setup();
  await call(OTHER, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "KLD_BFL_B98", country: "BR" }] });
  await bind(OTHER, "KLD_BFL_B98", { profile_id: P1, folder_id: "f1", multilogin_instance: "A", ad_account_id: "7" });
  const [ready] = await scope(OTHER);
  assert.equal(ready.ready, true);
  for (const row of [
    { account_name: "Mine1", profile_id: P1.replaceAll("-", "").toUpperCase(), folder_id: "f1" },
    { account_name: "Mine2", ad_account_id: "act_007" },
    { account_name: "FacebookMKTOBFLB98", ad_account_id: "8" },
  ]) {
    const { body } = await call(ME, "POST", "/v1/my-accounts/add", { share: true, rows: [{ country: "BR", ...row }] });
    assert.deepEqual(body.results.map((r) => [r.status, r.by_name]), [["taken", OTHER]], row.account_name);
  }
  assert.deepEqual(await scope(OTHER), [ready]);
  assert.deepEqual(await scope(ME), []);
});

test("a contradicting duplicate that is already stored is refused even when nothing changes", async () => {
  const { env, bind } = await setup();
  for (const [who, name, act] of [[ME, "A1", "1"], [OTHER, "B1", "2"]])
    await env.DB.prepare("INSERT INTO account_assignments (user_email, account_name, profile_id, ad_account_id, folder_id, multilogin_instance, assigned_at) VALUES (?, ?, ?, ?, 'f1', 'A', 'x')")
      .bind(who, name, P1, act).run();
  assert.deepEqual((await bind(ME, "A1", { profile_id: P1 })).body.code, "profile_taken");
});

test("a profile taken between the check and the write is not added twice in Web", async () => {
  const { env, call } = await setup();
  const batch = env.DB.batch.bind(env.DB);
  env.DB.batch = async (statements) => {
    if (!statements.some((s) => /INSERT INTO account_assignments/.test(s.sql))) return batch(statements);
    env.DB.batch = batch;
    await env.DB.prepare("INSERT INTO account_assignments (user_email, account_name, profile_id, assigned_at) VALUES (?, 'Fast', ?, 'x')").bind(OTHER, P1).run();
    return batch(statements);
  };
  const { body } = await call(ME, "POST", "/v1/my-accounts/add", { share: true, rows: [{ account_name: "Slow", profile_id: P1 }, { account_name: "Free" }] });
  assert.deepEqual(body.results.map((r) => r.status), ["retry", "retry"]);
});

test("a team lead works with the people of the My buyers list, as in the application", async () => {
  const { env, call, bind, scope } = await setup();
  await call(OTHER, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Acc" }] });
  await bind(OTHER, "Acc", { profile_id: P1, folder_id: "f1", multilogin_instance: "A", ad_account_id: "7" });
  assert.deepEqual(await scope(LEAD), []);
  await env.DB.prepare("INSERT INTO lead_watch (lead_email, buyer_email, added_by, added_at) VALUES (?, ?, 'x', 'x')").bind(LEAD, OTHER).run();
  const [row] = await scope(LEAD);
  assert.deepEqual([row.account_name, row.user_email, row.ready], ["Acc", OTHER, true]);
  assert.deepEqual(await scope(ME), []);                       // the list is the lead's, nobody else sees more
  const removed = (at) => env.DB.prepare("UPDATE lead_watch SET removed_at = ? WHERE lead_email = ?").bind(at, LEAD).run();
  await removed("x");
  assert.deepEqual(await scope(LEAD), []);
  await removed(null);
  assert.notEqual((await scope(LEAD))[0].assignment_ref, row.assignment_ref);
});

test("ACL-3603: filling an own empty row completes it and never changes a colleague the person cannot see", async () => {
  const { env, call, bind } = await setup();
  const mine = async () => (await call(ME, "GET", "/v1/my-accounts")).body.accounts.find((a) => a.account_name === "Doc1");
  await call(ME, "POST", "/v1/my-accounts/add", { rows: [{ account_name: "Doc1" }, { account_name: "Doc2" }] });
  const fields = { profile_id: P1, folder_id: "f1", multilogin_instance: "B", ad_account_id: "act_101", country: "PE" };
  assert.equal((await bind(ME, "Doc1", { ...fields, page_id: "" })).status, 200);
  const row = await mine();
  assert.deepEqual(Object.fromEntries(Object.keys(fields).map((f) => [f, row[f]])), fields);

  await env.DB.prepare("INSERT INTO account_assignments (user_email, account_name, profile_id, folder_id, multilogin_instance, assigned_by, assigned_at) VALUES (?, 'Doc2', ?, 'f2', 'A', 'x', 'x')")
    .bind(OTHER, P2).run();
  const refused = await bind(ME, "Doc2", { profile_id: randomUUID(), folder_id: "f1", multilogin_instance: "B" });
  assert.deepEqual([refused.status, refused.body.code], [409, "shared"]);
  const theirs = await env.DB.prepare("SELECT profile_id FROM account_assignments WHERE user_email = ? AND account_name = 'Doc2'").bind(OTHER).first();
  assert.equal(theirs.profile_id, P2);
});
