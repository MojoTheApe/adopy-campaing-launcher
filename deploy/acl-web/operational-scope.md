# Web operational scope

The company BI report remains a reporting view. Operational access comes from a named current Hub user, active explicit team membership and an unambiguous active assignment. The Hub user key stays in the verified workspace secret store. Admins may act on active assigned accounts company-wide, leads on their own assigned accounts and current explicit teams they lead, buyers on their own assignments. A team membership without the lead role grants no authority over its other members.

The Web scope read endpoint exposes only current scoped assignment and profile metadata. An incomplete or ambiguous assignment requires review before execution. The existing local workspace map supplies execution metadata only when its Meta identifier and profile/folder/instance binding match the named Hub assignment. A currently scoped user can explicitly project an assignment into the workspace using its current `assignment_ref`; existing conflicting rows need review and local-only settings are preserved. This does not create an assignment in the Hub. The reviewed inventory import remains the route for adding new authoritative inventory. Named-admin/lead transfer and removal check both current scope and transaction revision, record the actual actor and preserve prior rows as history.

The application checks current assignment on direct profile access, draft preview/submission and selected reads and settings. A queued publish has an immutable grant and rechecks it after queue and profile waits, validates the actual resolved provider entry and campaign Meta ID, then checks the current binding again before provider operations and verifies that the campaign remains PAUSED. The Web worker uses the existing Graph API creation path. The Hub generation invalidates grants conservatively on inventory or membership changes, including a revoke/restore cycle. Physical profile IDs must be nonzero UUIDs with a reviewed folder and supported instance A or B. Protected operations refuse when the Hub is unreachable, the actor has changed roles, or the binding has changed. The Web job status, cancel and request replay require the originating typed grant; historic jobs without it are not returned. Retained-profile close remains unavailable in the pilot, and the finished draft window is left for human review. Desktop retains its existing account map, first-sign-in and legacy watch/owner contracts.

The isolated Web pilot includes scoped picker, builder preview, draft job execution with synthetic provider behavior, direct assigned profile opening with synthetic provider behavior, and scoped account, Pages and Pixels reads. Preparation checks authorization but lets the actual guarded queue open the profile. A current scoped picker and local projection guard omit revoked operational metadata; Web dashboard HTML fallback cannot serve a saved older scope. Local draft documents are projected to currently authorized forms while older unscoped data is preserved on disk. Legacy Web actions that still rely on global/local scope or unbound persisted queue entries are refused explicitly, including legacy assignment/watch operations, shared refresh/rule queue, unreviewed profile search and recording/codegen/website lab/teach functions, existing campaign mutations, limited QA and unbound Page form/photo actions. Direct legacy API-only planning and publication endpoints remain unavailable in this Web pilot. The scoped builder and background job are the supported creation entry points. The current named operational scope and assignment endpoints are available independently of those legacy interfaces. The existing JCloud picker retains its current self-account admission; saved account domain and landing selection also require the current operational binding. No production provider access, deployment, real roster or live campaign change is part of the synthetic verification. Existing per-user legacy pending Add proposals are retained locally in Web mode and are not silently sent as new assignments.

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

## ACL-3485 Staging budget pilot

Both Gateway and dashboard must run the reviewed change. The gateway opts in
only for test-acm.mediaboard.cloud on port 29500 with the local HTTPS Hub on
29560. A different configuration leaves the Web routes closed. Confirm both
build identities before testing. No browser setting enables the pilot.

In Home, use the budget pencil on a campaign or ad set that owns the budget.
For Bulk edit, select campaigns with their own budgets in one account. Review
shows daily and lifetime amounts separately. All rows must be eligible and
change. Cancel sends no writes. Confirm can change actual spend limits even
on Staging. Only use a synthetic provider for automated acceptance.

The server obtains the actor from the named Hub scope. Buyer ownership must
match. Team leads and admins are limited to their current operational scope.
A changed grant requires a new preview. The process retains the binding for
at most one hour and the ordinary preview expiry still applies. Reopening
after a child restart requires a new preview. No shared history endpoint is
enabled. Inspect existing outcomes before retrying an interrupted operation.

Graph changes are sequential. If authority is lost during a batch, further
writes are blocked. Earlier writes can remain. Check each saved result in
Meta before any retry. Neither the editor nor a software rollback reverses
previous writes. The pilot cannot set delivery status, bids or targeting.
