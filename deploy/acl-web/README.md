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
The Multilogin connection (token, workspace name and id of both slots) is the exception (ACL-3591):
it is read and written in this file only, a personal copy does not count, and a sign-in or
disconnect on the site reaches running processes without a restart.
ACL-3600: when the banner is shown (sign-in expired, expiring within an hour, or refused by Multilogin), any
buyer, team lead or admin can use "Sign in again". For a buyer or team lead the server accepts it only for the
workspace already saved for that connection. A first connection, a workspace switch, a pasted token,
disconnect and repair stay admin-only.
One team set of credentials is the default; per-person separation is the Hub assignments plus the
per-employee folders.

`ACL_HOLD_HOURS=8` (1–72; other values → 8) — how long an account taken with "Open on my PC" stays
with the buyer before it returns to the server by itself. See "Account on the buyer's own PC" below.

## Shared BI mapping (ACL-3371)

The Web installation can use one owner-managed `shared/web_bi_mapping.json`.
Create it outside the checkout, beside the shared `.env`, using an approved roster
that explicitly establishes each Hub email, BI CM_ID and display label. Do not
infer identity by name. A synthetic example of the complete versioned file:

```json
{"schema_version": 1, "revision": "example-1", "mappings": [
  {"email": "buyer@example.com", "cm_id": "101", "name": "Example Buyer"}
]}
```

The owner replaces the entire file atomically when changing mappings and keeps a
verified copy of the previous version for recovery. Email, code and label must be
unique. The application reads the file without writing it; the next feed/report
request sees changes. Fresh users default to their explicit mapped reporting label,
while saved local preferences and workspace files remain intact. The role-scoped
Buyer Feed checks the current explicit Hub team hierarchy before sending selected
codes to BI. A legacy watch-list does not grant Web reporting scope. Missing identities are marked unmapped; malformed central mappings are refused.
The existing `bi_cm_map.json` and `buyer_feed_bi_map.json` remain separate legacy
files used when the central mapping has not been configured. Desktop keeps its local
map. Real credential values and roster data must stay in server configuration.
The existing read-only BI query and per-worker report cache are retained; a shared
all-table read cache is a separate optimization requiring a privacy/scope review.

## Creatives from Google Drive for desktop (ACL-3517)

Install Google Drive for desktop on the server and sign in with an account that has the creative folders. The gateway
must run in the same Windows session, because the Drive letter belongs to that session. In Google Drive on the web,
make one folder in My Drive, for example `ACM creatives`, and put a shortcut into it for each creative folder from
"Shared with me". Then set in the shared `.env` (further folders after `;`):

```
FB_CREATIVES_EXTRA=G:\My Drive\ACM creatives
```

Restart the gateway once. Later folders need only a shortcut. Everybody who can open the site sees every folder that has
a shortcut there, so use an account that holds only creatives, and let nobody else edit the folder with the shortcuts.
A shortcut to a folder inside an already shared folder brings that whole shared folder.
Do not combine it with `creative_drive.json`: while that file is present, the folders on the disk are
not used.

## Optional shared Drive creatives (ACL-3388)

Web mode can use one explicitly configured shared Google Drive folder. The owner
places `creative_drive.json` next to the shared `.env`, outside the application
checkout. The following is an illustrative configuration with synthetic IDs only:

```json
{
  "root_id": "example-folder-id",
  "shared_drive_id": "example-shared-drive-id",
  "credential_file": "drive-service-account.json",
  "allow_upload": false
}
```

The separate credential file is a dedicated owner-managed Google service account
credential located in that same protected directory. Grant this principal access
only to the intended library; no personal browser or Desktop OAuth credential is
used. Use a read-only account while `allow_upload` is false. Actual setup, provider
permissions, and any write-enabled pilot require separate owner authorization.

The Builder lists only files beneath the configured root, ignores shortcuts and
unsafe filenames, refuses incomplete listings, and uses immutable selections rather
than ambiguous names. The existing relative path is displayed. The server verifies
size, checksum and current immutable media version before publishing a cache file
outside the checkout; Drive changes require reselection. Related story/post media
versions are bound together for the existing pair workflow. Duplicate same-folder
names are refused when preparing an automatic pair. Download failures leave no
published partial file. Creative files without a trustworthy version, positive
size or SHA-256 checksum are counted in the catalog response's `unverifiable`
subset of `omitted` and cannot be selected. There is no unverified download fallback.
The cache uses immutable create-only hard links on the server filesystem; existing
damaged entries require operator repair, and no private cache or credential files
travel with a release. The `drive-media-cache` directory should be included in
the owner's storage-capacity and access-control plan.

The catalog traverses every folder and page under the configured root. Preview
resolution performs two complete fresh catalog checks, even for a cache hit,
while the paired-media resolver additionally revalidates each member and the
selection at completion. Provider latency therefore depends on the number of
folders, listing pages and selected pair members, in addition to media download
time. Synthetic local benchmarks measure catalog processing only. Actual Drive
network latency and storage capacity should be measured in staging before rollout.

The upload backend reserves a new file ID and records an exact operation intent and
resumable session in a private local journal. Retry the identical operation after an
interruption; it verifies the committed location and bytes, never updates an existing
Drive file, and reveals it only after confirmation. Before a new create the server
checks every live name in the exact authorized folder, including files omitted
from the media catalog. Direct edits by independent Drive clients are outside
this server's serialized upload operations. The browser upload UI and user
access workflow belong to ACL-3389. Existing local folder mode remains in place
when the Web Drive configuration is absent, including Desktop.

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

For archive-based Staging, run from the trusted checkout before transferring source:

```sh
python scripts/acl_web_export.py --commit <full-sha> --zip --output <new-web.zip>
```

Extract into a fresh directory including `acl-web-source-proof.json`. Start with Python
`-B` and ensure children inherit `PYTHONDONTWRITEBYTECODE=1`. Home displays the first
12 commit digits and the complete source identifier on hover. Compare it with
`/health` and the trusted SHA. A plain Git archive lacks this proof, even with the
SHA in its name. If Home says **Unverified Web build**, stop and rebuild from the
trusted checkout, checking for changed files or generated caches before restarting.
Web source has no Desktop release comparison.

For a read-only synthetic inspection from a verified export, run there with an isolated Python environment and empty PYTHONPATH
`python -B tests/web_staging_preview.py --expected <trusted-full-sha> --root <new-test-data-folder> --port 19400`.
Open `http://127.0.0.1:19400` on that machine. The harness uses the real gateway and dashboard
with synthetic Access signing, Hub session and saved BI data. It rejects browser writes,
outbound connections and external processes and rehearses synthetic archive restoration.
It verifies the full exported commit and reads Gateway and child versions independently.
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


### JCloudFront landing picker (ACL-3399)

The Web child reads its JCloud transport choice only from the owner-managed
shared environment file. A missing or unreadable shared file fails closed.
When the server-local catalog address and token are absent in that readable file it selects the existing named-user Hub catalog. An explicit
`JCLOUD_WEB_USE_HUB=1` chooses Hub; `JCLOUD_WEB_USE_HUB=0` chooses the
server-local MCP settings. If the flag is absent, server-local settings select
that mode, including when only one is present (an incomplete configuration is
reported). Direct transport requires a dedicated read-only credential and an
approved HTTPS or local-loopback endpoint. No failed transport falls back to
the other. Existing desktop configuration and mode remain unchanged.

The picker checks the verified Web workspace user and a fresh canonical Hub
assignment before search, stock suggestions or changing landing selections.
The existing current-user assignment contract is used until the broader
operational scope arrives. Catalog credentials stay server-side. Configuration
of the live Hub catalog and remote MCP stays with the authorized owner.

### Owner recovery checklist (ACL-3378)

Run from a trusted checkout with two reviewed commits supporting the export preview.
Use a new private directory outside source, Desktop and Web roots, with ample disk space.

    python -B tests/web_export_recovery.py --previous <known-good-full-sha> --candidate <full-sha> --root <new-folder>

This starts four offline processes, including a candidate restart and a return to
the prior export. Each uses fresh fictional data, restores its own archive and checks
that earlier archives and backups remain byte-identical. This does not certify live
schema compatibility. Check Desktop health independently against its installer version
and private configuration fingerprint before and after any approved maintenance.

1. Before copying any data, stop writers under an approved maintenance plan. Inventory
   Web configuration, shared settings, user state, journals, source proof, environment
   and task definitions. Keep Desktop separate. Use an encrypted restricted destination.
   Inspect owner, inheritance and effective permissions with Windows Advanced Security
   and icacls on the destination, descendants **and original partial copy**. Only approved
   recovery operators and required service identities may have access. Block on broad
   grants, unexpected links, unreadable paths or missing inventory. Secure an incomplete
   original in place with the owner, preserve it for investigation and never restore from it.
   Recheck ACLs after copy and restore. Compare private file counts, sizes and SHA-256
   manifests and verify database integrity on a separate restored copy before switching.
2. Capture only status, UTC time, build, latency and failure category. Check Gateway and
   child health, connector availability, Access decision, Hub session, BI freshness,
   slot capacity, profile owner/lease age, pending sync count and last successful sync.
   If stale or inconsistent, pause testing, reconcile ownership and outstanding writes
   before rollback. Never clear locks to force a start. Retain restricted logs and traces
   briefly per policy. Exclude identities, paths, URLs, headers, keys and payloads from reports.
3. Owner compares corporate IdP, MFA and approved network rules with the approved baseline.
   Persist Hub production variables in the canonical private owner deployment configuration
   and secrets in the server secret store. Verify issuer and audience match the correct app
   after deployment. Stop on drift. A dashboard-only edit can disappear on redeployment.
4. ACL-3379 owns live acceptance. From home verify approved VPN public egress with IT and
   Access events. Keep restrictions intact. Use licensed corporate remote support with MFA,
   no public RDP or SSH. Confirm power recovery, sleep policy, supervised reboot, scheduled
   task account, interactive Windows login and Multilogin readiness. Disconnecting and signing
   out differ. Check locked-session behavior under supervision on a physically restricted host.
   Keep screen protection enabled. If interactive work fails, stop and escalate to the owner.

## Single-gateway Team Library pilot (ACL-3448)

Use a dedicated Web root on a local disk with a protected shared directory. All named users of
this gateway share one collection, including Ad titles, targets, text sets and form templates.
Use a different root for each deployment. Do not point multiple gateway hosts at a network share.

After backing up the root, the server operator can put the exact text `local-v1` in
`shared/team-library.enabled` next to the shared environment file. Refresh the library in each
workspace. The service creates `shared/team-library.sqlite3` on first use. A new database starts
empty. No Desktop entries or GitHub credentials are imported. An edit checks the current revision
inside a transaction and retries conflicts through the existing library protocol. Other users
see saved changes on reopening or refreshing the section.

### One library with the Desktop app (ACL-3503)

To use the same library as the Desktop app instead, the server operator:

1. backs up the shared directory;
2. checks that the Hub of this server has the secret `LIBRARY_TOKEN` and the variable `LIBRARY_REPO`. The app already
   gets its key this way. A separate Staging Hub needs its own secret;
3. puts the exact text `github-v1` in `shared/team-library.enabled`. No key goes into a file on the Web server.

Each workspace asks `GET /v1/library-access` with the employee's own Hub key on first use and keeps the answer in memory
only. It asks again when GitHub refuses the key, so a revoked and replaced key needs no restart. After any other change
in the Hub (another `LIBRARY_REPO`, or a new key while the old one still works) restart the gateway: running workspaces
keep the previous repository and key until then. The Hub gives no key to a disabled employee. `ACL_LIBRARY_BRANCH` in
the shared environment file, if set, applies here too.

For a server whose Hub has no key, `ACL_LIBRARY_TOKEN` in the shared environment file still works and wins over the Hub;
`ACL_LIBRARY_REPO` applies only together with it. That file key also lets each workspace send its event log to
`ACL_EVENT_LOG_URL`, or to the production Hub when that is empty. On Staging, set `ACL_EVENT_LOG=0` first.

Every employee then sees all Desktop records, and an edit in Web changes them for Desktop users too, including edits on
a Staging server. Point `LIBRARY_REPO` of the Staging Hub to a separate repository and restart the gateway when a test
must not touch the team's records. If the key is missing or unreadable, or the Hub cannot be reached, the library reports an error and saves
nothing. The marker is read on every request. Records in `team-library.sqlite3` are not copied and stay in place.

Without the marker, Web uses workspace-local editing and reports the disconnected state. Removing
the marker leaves the shared database and workspace caches in place. Back up before switching
modes. Web never asks for a Desktop token. Desktop GitHub library settings are unchanged.
