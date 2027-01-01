# Web operational scope

The company BI report remains a reporting view. Operational access comes from a named current Hub user, active explicit team membership and an unambiguous active assignment. The Hub user key stays in the verified workspace secret store. Admins may act on active assigned accounts company-wide, leads on their own assigned accounts, the people of their "My buyers" list and current explicit teams they lead, buyers on their own assignments. A team membership without the lead role grants no authority over its other members.

The Web scope read endpoint exposes only current scoped assignment and profile metadata. An incomplete or ambiguous assignment requires review before execution. The existing local workspace map supplies execution metadata only when its Meta identifier and profile/folder/instance binding match the named Hub assignment. A currently scoped user can explicitly project an assignment into the workspace using its current `assignment_ref`; existing conflicting rows need review and local-only settings are preserved. This does not create an assignment in the Hub. The reviewed inventory import remains the route for adding new authoritative inventory. Named-admin/lead transfer and removal check both current scope and transaction revision, record the actual actor and preserve prior rows as history.

The application checks current assignment on direct profile access, draft preview/submission and selected reads and settings. A queued publish has an immutable grant and rechecks it after queue and profile waits, validates the actual resolved provider entry and campaign Meta ID, then checks the current binding again before provider operations and verifies that the campaign remains PAUSED. The Web worker uses the existing Graph API creation path. The Hub access revision invalidates grants on user and membership changes, including a revoke/restore cycle. Physical profile IDs must be nonzero UUIDs with a reviewed folder and supported instance A or B. Protected operations refuse when the Hub is unreachable, the actor has changed roles, or the binding has changed. The Web job status, cancel and request replay require the originating typed grant; historic jobs without it are not returned. A finished draft window is left for human review; the person who started the job can close it. Desktop retains its existing account map, first-sign-in and legacy watch/owner contracts.

## What Web can do (ACL-3498)

Web runs the ordinary Desktop workflow for every role. Permissions are the same; only the visible accounts differ. A Buyer sees their own accounts, a Team Lead also sees the accounts of the people on their "My buyers" list and of the teams they lead, an Admin may work with all active accounts.

Home is laid out as in the Desktop application: the country cards with the person's own accounts, and for a Team Lead the "My buyers" groups under each country. The separate team tree (operational feed) is not shown. Admin screens are a separate later design.

There is no list of forbidden features except this one, in `src/web/web_child.py`: RPA (`/rpa-*`), Rules (`/rules/*`), a direct profile start without an account, the app update and Google sign-in on the server. Machine settings, connection values and the return of any buyer's hold are for Admins.

Every other route checks the exact account against the current Hub scope:

- `require_account` before an action, and `execute` / `run` so that the grant is checked again before the external operation;
- `run_current` for queued work: it takes the person's authority when the work starts, not when the button was pressed;
- `require_visible` for list settings of this workspace (country, note, hide). It also accepts an account that is not finished yet and never opens a profile;
- `require_removable` for removal from the person's own countries and list: also an account outside the scope that stands in their own placements. Only the placements and the hidden mark change then;
- `allowed_labels` / `visible_grants` for lists. Rows outside the scope are not returned.

A new route needs one of these checks and a row in `tests/test_acl3498_web_scope.py`.

Account reads start only on a person's action. A page open never starts a sweep in Web.

### Adding an account

The person adds a name on Home. The Hub adds the account to them; when somebody else already has it, both people have it from then on (see "One account at several people"). ACL then finds the profile in Multilogin and saves it with `POST /v1/my-accounts/binding`. The Hub refuses a profile or an ad account that belongs to a different account. Until the ad account number is known the account is `preparable`: its profile may be opened only to read that number. The Hub stores the result, `assignment_binding_log` keeps who changed what, and the workspace map is updated last.

### One account at several people

The same account may be assigned to several people. Web asks for it with `share: true` in `/v1/my-accounts/add` and `/api/assignments`; Desktop does not, and keeps the "already at" answer, because two computers have no common guard against opening one profile at the same time.

- A new holder gets the profile and the ad account the account already has. When one holder completes a missing value, all holders get it. A different profile or ad account is accepted only from someone who sees all holders (a lead or an admin).
- Rows of several people are one account when their profile and ad account do not contradict and the name or the profile is the same (`sameAccount` in `operational_scope.js`). Contradicting rows are not ready for anybody.
- Whoever sees several rows works with one account: the row of the running work, else a ready row, else their own (`_pick` in `operational_auth.py`).
- One browser profile has one holder at a time. The central lease belongs to the profile, not to the person, so two people take turns under the ordinary profile lock.
- Daily statistics are stored once per account, under the person who reported first.

### Assignment references

`assignment_ref` changes with the assignment itself and with `access_revision`, which counts changes of people and teams. Another person adding an account does not change it, so running work of everyone else continues. A revoke followed by a restore gives a new reference.

The Hub code needs migration `0020_assignment_bindings.sql`. Apply it before deploying the Hub, and deploy the Hub before the Web server.
This order is mandatory: without the migration every scope read fails and all Web users lose every account.
After the migration, check that `SELECT version FROM access_revision` returns one row; only then deploy the Hub code.

The isolated staging backend uses the existing Graph API engine and the reviewed synthetic profile/account binding for campaign creation verification. Current Hub authorization is required at provider operations, including after waits and before retries. Web jobs and scoped reads attach to or start the authorized profile through the guarded profile path rather than the legacy warm registry. The campaign must be created PAUSED, with readback before further creation and final verification. Authorization failure terminates the draft attempt without automatic fallback. Independent staging acceptance must approve the real provider binding and draft-only result before use with the real test account.

## Recent runs

Web shows finished runs only to the user who started them. Each new Web
record binds the redacted result to the original typed grant by digest.
Both the list and restored details compare that digest with fresh Hub
authorization, including any required Builder selection. Changing the
role or assignment hides old results. Legacy records without a binding
remain readable in Desktop only. History grants no permission to act on a job.

## Operational feed analytics

Each feed, group and person summary reports `analytics_coverage` for the selected period. An account counts once in `known_metrics` when it has any analytics, including a measured zero. Coverage is `unavailable` for zero contributors (including empty scopes), `partial` for some contributors and `complete` when every visible account contributes. Partial totals show the contributor count against `accounts`. Coverage describes accounts only. Individual measures or days may still be missing and Spend remains separated by currency.

## Campaign edits

Budget, status, bid and bulk edits work in Web through Preview and Confirm, as on Desktop. **Confirm changes the live account, on Staging too.** Use a synthetic provider for automated checks.

The actor comes from the Hub scope, not from the browser. A changed grant requires a new preview. The process keeps a preview for at most one hour; a restart of the workspace also requires a new one. Budget edits have an additional check of the exact field and amount before every write.

Writes are sequential and the grant is checked before each. If access is lost during a batch, further writes stop and earlier ones remain. Check each saved result in Meta before a retry.
