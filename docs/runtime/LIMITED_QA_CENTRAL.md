# Central Limited_QA PROD configuration

ACL-3318 moves employee setup to the existing authenticated ACL Hub. The selected
Campaign Manager/buyer is the requester, not the operator clicking the button.
Obtain the approved buyer names and PROD requester IDs from the landing team;
never derive or invent these IDs. Related live rollout: ACL-3190 (#2190), MAR-50065.

## Prepare once at the Hub

Use the existing verified Cloudflare account and local wrangler configuration.
After the reviewed Worker is deployed, configure these bindings using the existing
secret-management channel, never source control or a public download:

- `ACM_PROD_TOKEN`: the approved current production integration token.
- `ACM_PROD_REQUESTERS`: JSON `{"version":1,"requesters":[{"name":"<buyer name in ACM statistics>","requester_id":"<approved PROD ID>"}]}`.
- `ACM_PROD_ENABLED`: `true` to activate a complete configuration, `false` to disable.

The token and mapping should be Worker secrets. Set enabled last, only after the
mapping and token are ready. Missing enabled returns 404 for compatibility with
unconfigured installations; a malformed enabled configuration returns 503 without
its contents. Explicit false returns an enabled=false envelope without a token.
The API performs no LP POST and does not validate token acceptance at n8n.

`GET /v1/limited-qa-config` requires an existing, active, allowed-domain Hub user
session. Owner-key/browser-cookie access is not accepted. Every response has
Cache-Control: no-store. No D1 migration is needed.

## Employee installations

Release a package containing ACL-3318 and have employees update and use their
existing Hub sign-in. Account sync on opening/revisiting the dashboard fetches
PROD configuration, including when the accounts response is 304. No employee
needs to copy a token, edit `.env`, or create a requester JSON file.
Before the first submit or retry, a client with a Hub session and no central snapshot
resolves central configuration in a worker thread. Only an explicit authenticated
not-configured 404 permits legacy setup; network failure or a generic missing-route
404 cannot authorize DEV dispatch. Deploy the Worker before updated clients.
Existing managed snapshots remain subject to expiry/revocation checks below.
Legacy installations without a Hub session retain local setup.
Older packages do not acquire this feature merely because the Worker changed.

One `limited_qa_central.json` snapshot in the user's ACL config folder contains
both token and mapping, protected with the existing Windows DPAPI vault and
atomically replaced. The runtime prefers that snapshot to all legacy DEV/PROD
environment variables and local requester files. Each submission pins its token
and requester mapping together. Existing histories and unrelated settings remain.
The exact endpoints, PROD token header and acm-prod: prefix remain fixed in code.

## Refresh, failures and rollback

Every account sync refreshes the snapshot, so central rotation reaches each
installation on its next sync. There is no claim of immediate remote revocation:
Windows clients hold the shared integration token and offline snapshots last up
to 24 hours, bounded also by their Hub session expiry. They cannot be reused by
another session or after changing the Hub origin. Revoking the upstream token is
necessary if a previously issued token must stop working immediately.

A first 404 leaves an unmanaged legacy installation unchanged. After a central
snapshot exists, 401/403/404, invalid data, or non-200 responses disable the
integration without falling back to DEV. A network exception preserves only the
unexpired last complete snapshot. Expired/corrupt snapshots block LP duplication;
refresh sign-in/sync to recover. A local write error blocks use in that process
and is retried at the next sync. No secrets enter local browser API responses.

For a controlled disable, set `ACM_PROD_ENABLED=false` and let installations sync.
Removing bindings or rolling the Worker back is not a switch back to DEV.
Do not delete managed snapshots to fix an authentication error. Keep package
rollback distinct from settings rollback; older packages lack central support.

## Verification and remaining activation inputs

Synthetic client/Worker tests cover identity, disabled users, foreign domains,
rotation, malformed mappings, encryption/redaction, no redirects, failure and
session expiry. Before live activation obtain the real approved buyer mapping
and confirm the token's suitability for the employee installations. The related
rollout task retains the existing token-rotation requirement and a read-only
PROD GET smoke check. Do not replay DEV tasks into PROD or issue an LP POST as a
configuration check. Final one-task live acceptance is a separately intentional
business request.
