// Общие помощники тестов ACL-3160 (не тест-файл): прогон ACM в D1 без событий.
let runN = 0;
export async function addRun(env, { manager, account, adsets = null, campaign = "CL_x_1", at = "2026-12-02T10:00:00.000+00:00",
  campaignId = "120000000000001", dry = false, outcome = "ok" }) {
  const n = ++runN;
  const job = `job${n}`;
  await env.DB.prepare("INSERT INTO jobs (job_id, manager, dry_run, created_at) VALUES (?, ?, ?, ?)").bind(job, manager, dry ? 1 : 0, at).run();
  await env.DB.prepare("INSERT INTO runs (run_id, job_id, campaign, manager, account, finished_at, outcome, campaign_id, adset_names) "
    + "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")
    .bind(`${job}|${campaign}`, job, campaign, manager, account, at, outcome, campaignId, adsets === null ? null : JSON.stringify(adsets)).run();
}
