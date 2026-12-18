# ACL web mode (ACL-3098)

Campaign Manager on one shared Windows PC, opened by each employee in their own browser at
`https://<public-host>/`. Only placeholders live in this repository: `<public-host>`, `<team>`,
`<aud>`, `<company-domain>`, `<office-ip>`, `<vpn-cidr>`. The real values exist only on the server
and in the Cloudflare dashboard. Installing on the PC and changing Cloudflare are owner steps
(rollout task ACL-3168), never done by an agent.

## How a request flows

```
browser ──https──> Cloudflare Access (email domain + office/VPN IPs, one-time PIN)
        ──tunnel──> cloudflared service on the PC ──> http://127.0.0.1:9400  (ACL web gateway)
gateway: verify Access JWT -> ACL Hub key and role -> employee's own ACL process on 127.0.0.1:9401–9449
```

* **Gateway** `serve_gateway.py` listens on loopback only (`127.0.0.1:9400`). It trusts only the
  signed `Cf-Access-Jwt-Assertion` (or the `CF_Authorization` cookie): RS256 against
  `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`, `iss`, `aud` = `<aud>`, `exp`/`nbf`
  with 60 s leeway, email in `allowed_email_domains`. No JWT: 401. Invalid: 403. Keys unavailable:
  503. `Cf-Access-Authenticated-User-Email` and every inbound `x-acl-*` / `cf-*` header and the
  cookies are dropped before the employee's process.
* **ACL Hub** gets the same JWT on `POST /v1/session {cf_access_jwt}`, verifies it itself and
  returns the employee's key and role. The key is how the employee's process reads *their* ad
  accounts (`/v1/my-accounts`).
* **One process per employee**: `<web-root>\users\<sha256(email)[:16]>\` as its settings folder
  (no email in paths), its own port, its own per-start secret (`x-acl-gateway`). The process
  answers nothing but `/health` without that secret, and only for its own employee.
* **Profile slots**: one machine-wide coordinator in the gateway process on `127.0.0.1:9450`
  (not reachable through the tunnel) decides how many Multilogin profiles run at once, with a fair
  queue across employees. A crashed process loses its slots after 60 s without heartbeat.
  Finished profiles stay warm (memory, no slot) and close after `warm_idle_close_min` (15) idle
  minutes; under memory pressure the coldest warm profile closes first. Review and problem windows
  are never closed for memory and close after `kept_idle_close_min` (60) idle minutes.

## Folders and ports

| What | Default | Notes |
|---|---|---|
| Web install | `C:\ACL-Web\app` | A release build or checkout placed by the owner. Never the repo, a worktree or the owner's ACL install. |
| Web data | `%LOCALAPPDATA%\ACL-Web` | `gateway\` (gateway.json, its own settings), `users\<hash>\` (one per employee), `shared\.env` (team settings). Never `%LOCALAPPDATA%\ACL`; the gateway refuses a web root inside it. |
| Gateway | `127.0.0.1:9400` | The tunnel's only target. |
| Employee processes | `127.0.0.1:9401–9449` | Skips 8765, 9090–9109 (owner's ACL and dashboard), 9222/9333, 9444 and any port already in use. |
| Slot coordinator | `127.0.0.1:9450` | Loopback only, token per gateway start. |

## `gateway.json` (`<web-root>\gateway\gateway.json`)

```json
{
  "public_host": "<public-host>",
  "team_domain": "<team>.cloudflareaccess.com",
  "aud": "<aud>",
  "allowed_email_domains": ["<company-domain>"],
  "hub_url": "",
  "install_dir": "C:\\ACL-Web\\app",
  "max_children": 20,
  "slot_ceiling": "auto",
  "slots_per_holder_max": null,
  "multilogin_concurrency_limit": null,
  "warm_idle_close_min": 15,
  "kept_idle_close_min": 60
}
```

`slot_ceiling: "auto"` is `floor((0.92 × RAM GB − 8 − 0.4 × max_children) / 3.5)`, within 1–32.
`multilogin_concurrency_limit` is the plan limit from Multilogin Billing/Plan (empty: no limit).
`hub_url` empty uses the same Hub as the desktop ACL.

## Team settings (`<web-root>\shared\.env`)

Meta, Keitaro, Multilogin and library settings for the whole team, as one PC install holds them
today. Each employee's process reads its own `users\<hash>\.env` first, then this file; the repo
`.env` is never read in web mode. Without this file the gateway shows "server not configured".
One team set of credentials is the default; per-person separation is the Hub assignments plus the
per-employee folders.

`ACL_HOLD_HOURS=8` (1–72; other values → 8) — how long an account taken with "Open on my PC" stays
with the buyer before it returns to the server by itself. See "Account on the buyer's own PC" below.

## Account on the buyer's own PC (ACL-3173)

"Open on my PC" on an account (Home, the Pre-flight check header, a kept review/problem window)
closes its Multilogin profile on the server and holds it for that buyer: no publish, read, warm-up,
command or start opens it on this machine — the owner's desktop ACL on the same PC included — until
the buyer presses "Return to server" or `ACL_HOLD_HOURS` pass. The buyer opens the same profile in
their own Multilogin (same team account) using the profile and folder IDs shown after the take.
The panel also shows the Multilogin profile name when it was available before closing.

* The take is refused while a run, a read or a queued job uses the profile, while the server queue
  does not answer, and when Multilogin does not confirm the profile stopped. A hold becomes active
  only after the coordinator confirms that it dropped the stopped profile’s warm slots.
* Holds are files in `%USERPROFILE%\.acl-profile-leases\holds\` (same user, same machine as the
  profile leases), with `audit.jsonl` (take, return, expire, every refused server operation).
* Only the buyer who took an account, or a Hub admin, returns it. Admins list and return any hold
  with `GET /api/buyer-holds/all` and `POST /api/buyer-holds/return-any`.
* With several computers (`nodes.json` lists more than one, or this is a node) the take is refused:
  holds across computers are a separate task.

## Cloudflare Access settings (owner)

1. Zero Trust → Networks → Tunnels: create a tunnel, install `cloudflared` as a Windows service with
   the dashboard token. Public hostname `<public-host>` → `http://localhost:9400`.
2. Access → Applications → Self-hosted, domain `<public-host>`. Policy: Include "Emails ending in
   `@<company-domain>`", Require "IP ranges `<office-ip>`, `<vpn-cidr>`". Login: One-time PIN.
3. Copy the team domain (`<team>.cloudflareaccess.com`) and the application **AUD tag** into
   `gateway.json`, and into the Hub as `CF_ACCESS_TEAM_DOMAIN` / `CF_ACCESS_AUD`.

## Start after reboot

`packaging\windows\acl_web_task.ps1 install` registers one Task Scheduler task, **ACL Web Gateway**,
"At log on" of the current user, running `<web-install>\.venv\Scripts\pythonw.exe serve_gateway.py`.
`-Mode dryrun` (default) prints the exact task XML; `uninstall` removes it. It does not touch the
owner's ACL shortcut, the Startup folder, `selected_cm.txt` or other tasks. Multilogin launches need
the owner's Windows session logged on and unlocked.

## Checks

* `http://127.0.0.1:9400/health` reports the gateway's own embedded build version or the exact
  verified Git source commit (`source-<full-commit-sha>`). The Web workspace uses the same identity
  rules for its own executing code. Missing or mismatched source proof gives an unknown build.
  Desktop release information is checked separately. Gateway health responses contain no user data.

### Exact source export and local preview

From a trusted local checkout, obtain the complete reviewed source commit SHA from the approved
release/source reference. Run `python scripts/acl_web_export.py --checkout <checkout> --commit <full-sha> --output <new-web-install>`.
The target must not exist. The exporter reads stock Git objects directly (without checkout EOL
conversion), verifies every tracked blob
against Git object IDs, then reconstructs the source tree and commit from the proof. Compare the
returned full commit with the independently trusted reference. An incomplete or modified export
must not be used. This is tracked source identity, not the signed Windows Desktop installer
manifest or a verification of the interpreter and third-party dependencies. Keep the export
immutable, install its independent Python environment in `.venv`, and put writable data elsewhere.
Unknown files or directories, source links and Python bytecode caches invalidate the source proof.
Use Python with bytecode writing disabled for the exported Web code.

For a read-only synthetic inspection from a clean checkout, run
`python -B tests/web_staging_preview.py --root <new-test-data-folder> --port 19400`.
Open `http://127.0.0.1:19400` on that machine. The harness uses the real gateway and dashboard
with synthetic Access signing, Hub session and saved BI data. It rejects browser writes,
outbound connections and external processes and rehearses synthetic archive restoration.
It reports the checked-out staging commit independently of published release names.
This inspection does not exercise a shared URL, persistent multi-user writes or production services.

In isolated staging, retain the previous known-good source export and its matching Python
environment. Verify a data backup before stopping the test gateway and its children. Switch
the disposable task action, working directory and gateway install directory together to the
candidate. Check exact build identity, gateway and child health, and the expected synthetic
data. If recovery is needed, stop the candidate before returning all three paths to the previous
pair; restore only an independently verified, compatible data backup. Never overwrite a live
installation or replace a Desktop configuration as part of this procedure.
* Any other path without an Access JWT → 401.
* The owner's own ACL on 8765 / 9090 is a separate process and is not affected by the gateway.

## Shared on purpose

* `~\.acl-profile-leases` and `~\mlx`: one Multilogin team account and one desktop, so the owner's
  own launches and web users share the same profile locks.
* The machine-wide account-refresh lock in `%ProgramData%`: it serialises Multilogin reads across
  all processes, the owner's included. Scheduled account auto-refresh is off in web processes;
  refresh is on demand.

## Out of scope here

Admin-only routes and web-mode refusals of PC-browser sign-in flows (ACL-3183), multi-node
(ACL-3184), the rollout itself (ACL-3168). Anyone who can read the gateway's process memory on the
PC (an administrator of the Windows user) controls the PC anyway.
