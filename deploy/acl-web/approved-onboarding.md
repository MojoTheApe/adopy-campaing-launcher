# ACL-3432 · Approved account onboarding

The Web Accounts panel searches an operator-approved Hub inventory. Desktop keeps
its own Accounts view. No profile launch or ad operation is part of this flow.
An absent grant does not imply the profile exists. Ask a lead or administrator
to review ownership, country, the canonical ad account and provider binding.

## Isolated pilot configuration

This feature is disabled without an explicit environment and Hub pin. Use a
separate test Hub and database. Set WEB_ONBOARDING_HUB on the Web server
(shared environment) to the same explicit origin as ACL_HUB_URL and HUB_URL
on the Worker. Set WEB_ONBOARDING_ENV on both to the same environment identifier.
Keep the approved inventory in a protected Worker binding WEB_APPROVED_INVENTORY
as a JSON string. Do not put provider credentials in the inventory.

Example with deliberately expired synthetic data (timestamps in milliseconds):

```json
{"environment":"isolated-test","hub":"https://hub.example.test","verified_ms":1,
 "rows":[{"user_email":"buyer@example.test","account_name":"Synthetic968",
 "country":"CL","ad_account_id":"96801","multilogin_instance":"B",
 "folder_id":"folder","profile_id":"<approved canonical profile UUID>",
 "workspace":"synthetic"}]}
```

The trusted inventory publisher must independently verify the exact provider
profile, folder, instance, workspace, ad ID and intended recipient before issuing
a fresh snapshot. Use the configured server workspace identifier. The Hub
requires a snapshot less than one hour old. Refresh only after revalidation.
This change does not implement an inventory publisher or import a spreadsheet.
Removing a grant prevents further onboarding after the new configuration takes
effect. It does not revoke an existing assignment.

Buyers can connect only their own approved rows. In Accounts an admin or
lead may select an in-scope buyer under Assign to. Search alone is read-only.
Confirmation writes the assignment to the recipient, never the manager's map. Search without selecting a workspace, review the name, recipient and country, then confirm. The
Web server checks provider connectivity and workspace before submitting. The
Hub authorizes from its inventory, roster and current revision. A retry needs
the same actor and approval. Assignment, receipt and audit commit together.
The Hub rereads current scope and the server verifies the projection before
returning success. On an uncertain response, refresh Home and check the existing
assignment. Resolve conflicts through review, never by implicit transfer.

## Synthetic checks

Run the Hub Node suite, tests/test_web_onboarding.py, the existing ACL-3369
and ACL-3183 suites and tests/web_onboarding_browser.py using an isolated
browser cache. The browser test routes all requests to synthetic fixtures.
Do not use real user grants for these checks.

## Admin resolution of approved names

In an isolated pilot a trusted registry can supply a row with
`resolve` set to `multilogin`. Use the exact account key without its display suffix.
Omit `profile_id`, `folder_id`, `workspace`, `workspace_id` and `multilogin_instance`.
The approved buyer, country, canonical ad account, Hub, environment and freshness
rules still apply.
The registry must verify the ad account independently. A profile name does not
prove ownership of a Meta account.

ACM searches all connected workspaces using the same search function as Desktop.
The acting admin needs a unique exact result across those workspaces. A failed
lookup in either connected slot blocks confirmation. ACM checks the workspace
identity against the connection metadata, then binds the detected instance and
workspace ID to the preview. No Multilogin credentials are sent to Hub.

For the isolated pilot provision a dedicated random WEB_ONBOARDING_PROOF_KEY
of at least 32 bytes in the Web server and its paired Worker only. Generate
a different value for each environment, store it as a secret and rotate both
ends together. Do not reuse provider credentials, user keys or Access settings.
Leave the feature unconfigured when the server cannot be trusted to attest
the provider response. Never put the proof key in the registry or browser.

An admin selects a buyer and searches the approved key or number. Hub checks
the roster and a fresh grant before returning an exact lookup challenge to
the backend. ACM searches connected slots in read-only mode and validates
the folder. Hub checks a short-lived HMAC over the exact challenge, action,
reference, profile and folder. Confirmation repeats the lookup. The browser
sees only a preview and an opaque reference. Remove dynamic rows to disable
new resolutions. Existing assignments remain subject to normal Hub controls.

## Adding from the shared Builder picker (ACL-3458)

For isolated Staging with WEB_BUILDER_ALL_ACCOUNTS enabled on both sides,
set WEB_BUILDER_ONBOARDING=1 on the paired test Worker to authorize all
signed-in Builder roles to initiate registration of fresh dynamic grants.
Review the inventory before enabling this switch. Each dynamic row identifies
the approved owner, country, account key and Meta ID. The actor cannot choose
a different owner. The personal Accounts flow and static grants keep their
original checks. Remove the switch to disable this action.

In the chosen country enter a number or exact account key and press
**+ Add account**. Existing matches use the standard picker. For a new match,
check the owner and country before **Confirm and use**. A missing or expired
grant requires operator verification. The provider supplies profile metadata
only. If local selection fails after Hub registration, refresh and select the
existing account. Do not create a second assignment.

## First use from a verified Desktop export (ACL-3491)

Open **+ Account** in the Builder header or **+ Account in Builder** from
Accounts or the empty report. Choose the country, then an assigned account,
or enter a number, key or exact display name and choose **+ Add account**.
Review the account, Meta ID ending, country and owner before confirming.
A country with no statistics appears in Builder after a successful selection.

For a first assignment the trusted operator may approve a dynamic row with
`ad_account_source` set to `desktop_map` and omit `ad_account_id`. Keep
`resolve` set to `multilogin` with the exact account key, country and
approved user_email. Only the shared Builder may resolve these rows.
The existing explicit-ID grants still work.

The paired Hub needs a separate protected `WEB_DESKTOP_INVENTORY` JSON
binding with the same `hub` and `environment` as the operator inventory
and a `plan` in the existing [reconciliation format](../acl-hub/inventory-reconciliation.md).
Supply the complete independently verified export with its original
`source_at` and `plan_id`. No import or prior assignment is required.
Both snapshots must be less than one hour old. A unique operational
desktop_map row must have a confirmed binding, matching owner, key and
country, a valid Meta ID, canonical profile UUID, folder_id and
multilogin_instance. The signed provider lookup must independently match
the profile, folder and instance at preview and confirmation. The operator
must verify the account-to-Meta-ID mapping before making the export available.
Browser input, Ads Manager links and local Web projections cannot supply it.

If evidence is missing or stale, ask an administrator to renew the approved
grant and the verified export. This flow does not read employee files, launch
profiles, publish exports or change Hub configuration. The separate local
administrator preflight for explicit-ID grants cannot validate this variant.
