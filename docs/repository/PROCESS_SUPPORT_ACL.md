# ACL canonical support and the product boundary

## ACL-3202 — Repository rename support

The [authenticated upgrade](STANDALONE_PROVIDER_ACL.md) changes only the provider
revision among the baseline inputs. In `delivery.json` only the two revisions and
the export hashes change. `tracker/config.json` stays byte-identical. The sole
workflow edit replaces the official provider checkout ref in
`.github/workflows/delivery-check.yml`.

The upgrade ran on Windows. The official entry point was started unchanged through
a local wrapper that only set UTF-8 and Linux line endings for its processes. The
official validator accepted the result; the hosted `descriptor` check repeats this
on Linux.

Read-only comparison on 26 December with live data: the old and new clients gave
the same linkage result for PRs 2198, 2206, 2529, 2533 and 2538. The new engine read the
complete active and archived state. No tracker state was written.

No product source imports the changed helpers. The delivery workflow, the batch
tool, the PR check and the release manifest use them, so their tests apply. No
application release or service change is included.

## ACL-3519 — Verified partial delivery and lossless rotation

The [authenticated upgrade](STANDALONE_PROVIDER_ACL.md) preserves the 98-file
baseline and changes only the provider revision among its inputs. All 30
separated export hashes match. Only the archive helper changes among the
exported scripts. The descriptor preserves every non-pin value. Tracker config,
the guarded adapter and the separated layout remain byte-identical.
The sole workflow edit replaces the official provider checkout ref in
`.github/workflows/delivery-check.yml`.

A read-only rotation plan on the 24 December snapshot after task registration
reduced the projected active size from 1,048,533 to 755,471 bytes, leaving
293,105 bytes under the existing limit. Both readers reconstructed the full
state, including all 31 unfinished tasks and 10,304 events. The projection
does not measure free space after a live write.

A separate synthetic over-limit case compared the two exported helpers.
3.29.1 refused the write. The new plan archived the delivered sibling and
retained the parent in Review, its batch and a separate active claim. Both
readers restored the original bytes. Missing or pending part receipts, an
unrelated main PR, a receipt for a different carryover and an outstanding
sibling delivery each kept the batch pending.

Against ACL main `a55e986d5cd9bf70a42c502a9eeb9ddd3f635c98`, all 672 examined
product, configuration, dependency, packaging, setup and runtime inputs are
unchanged. Static traversal from the 386 Python files in that set found no
import of the changed helper. Dynamic imports use `threading` and the smoke
check's fixed package and module lists. The Windows PyInstaller entry point,
hidden imports and data list exclude the changed files. The unchanged spec
has SHA-256 `1514eb30bd5396f186dfa1d234220bb8182df8f112d9615585a4e594daa86247`.

The release manifest parser and PR helper are unchanged. The delivery
receipt writer still reaches the archive helper through delivery policy.
Its rotation eligibility changes, while existing delivery obligations and
the wire format remain intact. This evidence requires the ordinary canonical
proof, independent source and combined review, frozen integration and all
applicable checks. No application release or service change is included.

## ACL-3297 — Tracker state capacity

The [provider upgrade](STANDALONE_PROVIDER_ACL.md) from 3.28.3 to 3.29.1
authenticated all 98 original pristine files. Its preview and application
agreed on ten generated changes with no conflicts. The new baseline retains
98 entries and changes only the provider revision in its inputs. All 30
separated helper hashes match the manifest. The descriptor differs only in
the two revision values and key ordering. The existing private-checkout
workflow changes only the provider ref. Native configuration, including
capacities, ownership rules and delivery requirements, remains byte-identical.

An in-memory comparison of the exported archive helpers used 2,400 synthetic
actors, 36 cancelled batches sharing two terminal members with a pending
delivery, another cancelled batch with an approved member, and 420,000 bytes
of live payload. The previous writer refused the 1,099,076-byte input. The
new writer produced 557,893 active bytes, retaining all actors, the pending
delivery and the approved member's batch. Both readers reconstructed the
entire input. Read and write warnings appeared at 838,861 bytes and stayed
silent one byte below. No live state or actor history was edited for this test.

Compared with main `84f811618740a3d60a65c45abea8c1f7206fb66d`, all 658
examined product, configuration, dependency, packaging, setup and runtime
inputs are unchanged. Static import traversal from 370 Python files in that
set found no dependency on the changed helpers. The dynamic imports use
`threading` and the smoke check's fixed dependency and application lists.
The Windows PyInstaller entry point, hidden imports and bundled data exclude
the modified process files. The unchanged spec has SHA-256
`1514eb30bd5396f186dfa1d234220bb8182df8f112d9615585a4e594daa86247`.

Release governance still reaches the delivery policy through the manifest
parser's Tracker PR helper. The new policy and process helper validate
accepted-source maintenance evidence. This upgrade performs no such recovery.
Canonical process proof, independent source and combined review, frozen
integration, applicable CI and actual acceptance remain required. No installer
publication, service deployment or policy activation is included.

## ACL-2758: fast archive writes and authenticated adoption

This separate support task selects stable Tracker3.28.3 at
`0f38be0711f3c614d356b006f5e61790fb26ae66` (release448972235,
published2026-11-17). Its fixed isolated previous-provider upgrade authenticates
the exact official3.28.1 source and all98 old pristine entries before applying
the seven canonical changes without conflicts. The baseline remains98 entries;
only the provider input revision changes. No generated bytes, pins or hashes are
edited by hand. The current selection and rollback are in
[the provider guide](STANDALONE_PROVIDER_ACL.md).

The complete comparison uses actual batch3 main
`21875828c838f47b00ae099c8d565e4af76e443a`. Native config is byte-identical
(SHA256 `987d436b56907be1c4eb263a8e865a4822b9bd4c46491d14fbc750a763387dce`);
every non-pin descriptor value, Master1.8.0 ancestry and separate Master1.11.0
guidance remain unchanged. All separated export hashes match the canonical
manifest. Only the provider ref changes in the existing descriptor workflow;
no other workflow fetches that provider. The source retains execution3/5/5/5,
disabled Stage, instruction2, outer9/inner pause8, all checks/targets/authorization,
the guarded adapter and existing owners/history/delivery requests.

All499 tracked product/configuration/packaging and selected runtime dependency
inputs preserve their actual Git blobs, including normal checkout line-ending
conversion. A conservative static import scan starts from292 product/configuration
and packaging runtime Python roots and reaches294 local modules. Its only
additional helpers are `scripts/_console.py` and `scripts/acl_update_gate.py`;
the explicit runtime manager and smoke entry points are included as roots.
The smoke entry's two dynamic imports iterate its unchanged explicit dependency
and product-module lists. None discovers the changed process writer.
The unchanged PyInstaller Analysis, hidden imports and data list exclude the
changed governance files; specification SHA256 remains
`96602bbf53310656b3a6fcc4d10fa9e68e6b4c7f0ba6e964cf1f1fe78c34a17a`.

The release-manifest parser, portable PR helper and delivery-policy helper are
byte-identical to this base. The parser still indirectly loads archive support
through policy; this does not make all release governance unreachable. The actual
changed canonical archive writer reuses an existing verified archive while the
live envelope fits the unchanged1MiB limit, and checks snapshot authority before
uploading a genuinely needed rotation. Ordinary pending-delivery/receipt writers
can reach this support. Exact current-state fencing, lossless hydration and the
incumbent wire format remain required. Relevant tooling/parser checks, actual
guarded live read/write evidence and normal hosted checks assess that process
behavior; a source comparison does not establish Windows acceptance.

This is author isolation evidence, not independent approval or completion. The
immutable source still requires the supported canonical `process-support` proof,
separate full-outcome review, normal source approval, frozen singleton integration
after batch3 delivery, combined review/checks and actual main acceptance. No ACL
installer publication or cancellation of an existing product request is selected.
The earlier sections remain dated evidence for their own adoptions.

## ACL-2512: partial-batch recovery client support

This separate support task selects published Tracker3.28.1 at
`6e8dce91d1696f8f24e50deaf03dcff04703303c` (stable release440543254,
published2026-11-10). The old official3.27.3 provider authenticates the retained
96-file pristine baseline (SHA256
`44de20357a07d1ef1db0cca00fa6bb0290beb5fbb3dd73b875627dbdabbaa84b`).
The new immutable source owns rendering, three-way merging, all98 new pristine
entries, the baseline writer and complete portable-helper validation. The
additional entries are the short guide's generated selected details and separated
forwarder. ACL's two genuine local conflicts preserve the existing PR template
and render the selected guide from actual unchanged config; the corresponding
details use the same maintained generator. The guarded ACL adapter, exact package
target and all four native check names remain explicit.

Compare the full source with admitted main
`9ec59332fc1c410cc59a9bb502c404a2f5696227`. Its ACL-2506 date-fixture test and
system changelog changes are incorporated unchanged from the earlier c0 baseline;
no changed product import, build input or support-test dependency is introduced.
The prior791 tooling and6 manifest results therefore retain their actual scope;
the refreshed source still needs its normal hosted checks. Native config remains
byte-identical (SHA256
`987d436b56907be1c4eb263a8e865a4822b9bd4c46491d14fbc750a763387dce`).
Every non-pin descriptor choice and Master1.8.0 executable ancestry are unchanged.
Master1.11.0 remains the separate adopted author/reviewer guidance. The source
changes no product, runtime/system knowledge, dependencies, scripts, packaging,
update logic or existing publication/complete-delivery workflow. The trusted
provider-check workflow changes only its exact official source pin.

The unchanged product import baseline covers279 product roots and281 reachable
local modules. Its only project helpers outside product/config/runtime roots are
`scripts._console` and `scripts.acl_update_gate`; neither imports Tracker support.
The explicit PyInstaller Analysis, hidden imports and data list exclude the
changed governance files. Packaging specification SHA256 remains
`96602bbf53310656b3a6fcc4d10fa9e68e6b4c7f0ba6e964cf1f1fe78c34a17a`.
The actual release-manifest parser's `linked_numbers` AST and import-time AST of
both the portable PR helper and transitively imported delivery-policy module are
unchanged against main. This preserves parsing without pretending all release
governance is unreachable.

The reachable pending-delivery and native-receipt paths intentionally gain exact
signed partial-recovery validation and verified batch-part receipt handling.
A delivered part remains distinct from its unfinished parent; changed Review
acceptance is bound to the actual signed recovery, source scope and admitted main
revision. Applicable tooling/delivery/parser regressions and normal hosted
Linux/Windows/installer checks therefore remain required. A source comparison
neither verifies Windows behavior nor publishes a package.

This author evidence grants no source approval or process completion. The final
immutable PR still needs the actual canonical `process-support` content proof,
a genuine independent whole-outcome and indirect import/packaging assessment,
normal source approval, frozen singleton admission, combined review and checks.
Only actual admitted main adoption may establish ordinary pinned-client behavior.
The original product batch's owner-approved package and named unfinished
follow-ups retain their real acceptance and native receipts; this support neither
cancels them nor marks their parents complete. No unchanged ACL installer, policy
activation or shared service deployment is selected by this task.

The earlier evidence below remains dated history, not proof of this new source.

## ACL-2079: isolated manual verification support

This separate support update selects published Master1.8.0
`fddcdd0d60db2e14cce0a53e6af23e12356c3bc7` (release420144866) and
Tracker3.10.0 `e71c9829247e60d79031dbb1bb038896fcedf4cc` (release420140493).
Actual upstream main checks and clean immutable no-override Python3.9 pair
39691739580 passed. The canonical skill mirror/catalog is verified at1.0.23.
The earlier ACL-2026 scope, owners, counts and evidence below remain history;
they are not silently reused as approval of this new task.

Compare the complete new source against actual main
`515689dee625bdae3241e2ab4064fd18fa5dac53`. Initial source3b7253f0 against64e73a1e
and refreshed source2c71d1bd againste8bf31f8 each passed all16 required native
checks, including Linux and Windows installer checks. The latter received genuine
independent source approval. After main advanced through PR1083, the original
Coordinator returned only this stale approval through the supported command;
the original Worker reclaimed its same branch and incorporated all30 newly
accepted main paths unchanged. Earlier review/check sets remain history. This
refreshed source cb1860a9 against3bc8d973 passed all16 required native checks and
received a genuine recorded independent review. Before approval, main advanced
through PR1085. The actual Reviewer returned only this task through its owned
lane; the same original Worker reclaimed its branch and incorporated all22 newly
accepted paths unchanged. Independent inspection of all22 deltas found no direct
or indirect support-isolation blocker. Prior checks and reviews retain their
actual scope; this new immutable head needs fresh current proof, independent
review and configured native checks. No foreign ownership or product delivery
request was changed.
The maintained renderer/merger stopped
at two genuine local conflicts. Explicit resolution preserves the descriptor
workflow's master compatibility push, draft validation, permissions, jobs and
concurrency; only its exact Master Action pin changes. VERIFICATION preserves
ACL's local navigation, stronger fast/full policy and absent optional-CI selection;
only its exact standard links change. Both canonical old/new template files differ
solely in that pin. The maintained writer installs the generated plan and exact
canonical new baseline after validation; local exceptions remain local exceptions.
No upstream generator, exported helper or baseline provenance is hand-authored.

Tracker config is byte-identical. The descriptor changes only standard revision,
standard version and Tracker revision. Preserve the guarded operator wrapper,
active adoption record, execution3/5/5/5, disabled Stage with permanent stage,
all targets/checks/authorization, aliases/offset, optional-policy absence and
incumbent claims, frozen batches, original scopes and delivery requests. No state
migration, takeover, native retry-policy activation or new controller is selected.
ACL-2069/PR1070 retains its original developer, source and separate acceptance.

Product, configuration, packaging, dependencies, runtime/update scripts and all
existing product verification/publication workflows remain unchanged. The
manifest parser and its linked_numbers helper stay unchanged. Actual reachable
release-governance policy gains canonical handling for the new process receipt;
it therefore needs the affected delivery/guard regressions and required native CI,
not a claim that all release tooling is unreachable. The new logic and all helper
bytes come from the independently reviewed published pair. Existing product
requests remain pending until their real configured delivery succeeds.

Canonical process_support1 and instruction schema1 remain unchanged. This support
upgrade uses normal source approval and a genuine frozen integration batch with
independent whole-scope product-isolation review; it grants no direct-main route
and requests no product publication. The shared reader was actually installed at
`e71c9829247e60d79031dbb1bb038896fcedf4cc` on2026-10-22 at06:36UTC through the
maintained installer, with backup, all10 fresh healthy project snapshots and
authentication/service controls verified. New isolated receipt writers remain
inactive until actual reviewed adoption on main. ACL-2071's original task, main proof,
reviewers, acceptance and successful official Windows run39684127119 remain
separate evidence. Only after actual reader deployment and reviewed adoption may
the supported supplemental command record its independently assessed process
outcome. A pending old receipt remains in history; no source merge alone is Done.

Worker-V7Q2R8 is the actual new task implementer in its dedicated worktree.
Current source checks, exact scope/proof, independent review and actual main
readback will be recorded in ACL-2079; this author report does not supply approval.

## Earlier ACL-2026 evidence

This document records the boundary for [ACL-2026](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1026),
including its latest owner amendment. It is author evidence for independent review,
not a local completion algorithm or an approval. The canonical mechanism is
[PROCESS_SUPPORT.md](PROCESS_SUPPORT.md); actual commands, immutable proof and
whole-scope review remain authoritative.

## Accepted scope and provenance

Select published Master1.7.2 `4f148cbbbc2c9c65a7fdebba9b37551f91566e04`
and Tracker3.9.2 `3d32586d72e4621f70d56d35f1e199a19fa13b00`.
The cumulative task adopts common activity/history, process/product separation,
Pause support and shared lifecycle/correction guidance. The owner explicitly
selected one combined update on the original Issue/PR. The genuine source Reviewer
returned the current source before its original Worker reclaimed the same branch.
Previous ca9a650 and 8ce4862 scopes, checks and handoffs remain historical; none
approves this changed cumulative source or proves live Pause activation.

Compare against actual ACL main `259ae7f1283a0a0acab40354b6b97d55162c91b5`.
Keep every non-pin descriptor field, Tracker config and separated layout unchanged,
including the descriptor's historical explanatory exception. Preserve execution3,
5/5/5 capacity, process1, no Stage with permanent stage retained, package target,
all checks, absent optional policies, 71 aliases, +1000 IDs and existing receipts.
Updated support explanations belong in repository prose. The maintained upgrade
retains the genuine upstream pristine baseline and authenticated helper closure.

## Product and frozen bundle inputs

The current-main comparison covers 307 unchanged product/build input blobs across `src`, `config`,
`knowledge_base`, `assets`, `packaging/windows`, runtime/development requirements,
`.env.example`, `serve.py`, the runtime/smoke/update-gate helpers, release manifest,
publication/continuation/CI-reuse scripts, and release/complete-delivery workflows.
The current main includes unrelated product changes (configuration unification,
goals/profile search and RPA guards/tests); this candidate includes them unchanged.
Recheck the final immutable diff rather than inferring isolation from those paths.
Existing Git attributes check out four PowerShell inputs as CRLF; their normalized
Git blobs are identical to main. No new line-ending rule is introduced.

`packaging/windows/build.ps1` runs the existing clean-input guard, creates build
metadata, then invokes PyInstaller with `acl_windows.spec`. The spec's `Analysis`
starts at `packaging/windows/launcher.py`; its data inputs are explicit product
configuration, knowledge, web assets/templates, generated build/update metadata
and Playwright. Hidden imports cover the reviewed product/runtime modules plus
`scripts.acl_runtime_manager` and `scripts.acl_smoke`. Governance documents,
delivery descriptor, Tracker config and `.workflow/tools` are not bundled as data.
No packaging, dependency, launcher or imported product input changes here.

The current-main import scan starts from 233 product Python roots and reaches
234 local modules; its only extra project helper is `scripts/_console.py`. The
new `config.config_unify` module imports product configuration and standard-library
modules, with no Tracker/governance dependency. The scan also checks indirect paths. `src.web.acl_update` imports
`scripts.acl_update_gate`, which imports `scripts._console` and product configuration;
none imports the changed shared governance helpers. The runtime manager likewise
uses product configuration and `_console`. Smoke imports its explicit dependency
and product-module lists; its dynamic imports do not discover arbitrary process
helpers. Launcher diagnostics/setup/updater modules retain their existing imports.

This is not a claim of identical newly built installer bytes: generated build
metadata contains source/version/time. Required native checks may still build and
test an installer; those checks do not publish a product or establish product
delivery. No Windows acceptance is claimed from this source comparison. Product
changes or explicit publication still need their real checks and configured delivery.

## Release manifest's shared parser

`scripts/acl_release_manifest.py:tracker_issues` imports
`scripts/tracker_pr_check.py`, which forwards to the exact portable PR helper.
The consumed `linked_numbers` function is unchanged from the actual main pin
through Tracker3.9.2. Its globals are ordinary parsing dependencies; it never
references `delivery_policy` or calls completion/projection functions. Legacy
aliases and the +1000 identity mapping remain unchanged.

The portable PR helper has SHA-256
`3760865632e2e0cb8e80255320e14a6aeacf5a4010c3e8e676148b522db48a0d`.
Its canonical engine source is unchanged; the existing separated-layout transform
only adjusts the CLI default config path. Module-import statements and other
non-definition top-level AST in the transitively imported `delivery_policy` are
unchanged. Loading the parser does not execute new completion behavior. Five
offline cases of the actual candidate manifest parser retain valid IDs/aliases
and reject missing,
duplicate or capture linkage. No API, publication or product operation is invoked.

## Reachable release governance

Do not describe all release tooling as independent of shared policy.
The existing complete-delivery workflow invokes `tracker_delivery_receipt`;
its resolver/recorder reaches `require_completion_scope`, then
`completion_assessment` and `summary`. Those policy functions gain handling for
authenticated process-support receipts.
The latest shared policy additionally validates pause state and blocks conflicting
admission; the portable receipt resolver/recorder now decodes/encodes the outer8
state envelope. Retry/direct helpers retain the same pause-aware guard closure.
These are reachable release-governance changes, outside the frozen product and
manifest-parser path. They are exact canonical support, with applicable bridge
regressions and native checks; they must not be described as unchanged tooling.

Ordinary product receipts retain their existing admission, target, request,
scope, checks and actual verification path. Existing requests are neither
cancelled nor satisfied by this update. Inspect the canonical policy diff and
supported proof plus the applicable regressions; do not claim that the functions
are unreachable, or that directory names alone establish product isolation.

## Verification and completion boundary

Run the read-only native `process-support 1027` against the final immutable source.
Its content proof is separate from a genuine independent Reviewer's assessment
of the complete amended task and product isolation. Scope/head/base changes need
fresh relevant evidence. Ordinary source approval, frozen batch, combined review,
all applicable checks and actual admitted main integration remain required.

Select process delivery only through that supported evidence, without creating
a consumer product-release request. The earlier automatically rejected Windows
publication is not resumed. Unknown/mixed content cannot receive process-only
completion; explicit product publication and unfinished product/business outcomes
keep their real acceptance. This task changes no campaign behavior, employee data,
live advertising or optional state policy and performs no migration.

## Live Pause is a separate boundary

The new pin and exact 14-helper closure supply actual `pause stop/resume` commands.
They are usable only after compatible reader/every-writer readiness, recovery and
genuinely idle owned `pause activate` preview/apply/resume are verified. Existing
foreign owners/intake and unknown writers are preserved rather than cleared to
create idleness. Source, actual process completion and live outer8 activation are
separate facts; the current source establishes no live activation. The previous
To Do-moving stop procedure remains explicit pre-activation behavior. See
[the recorded readiness boundary](EARLY_ADOPTION.md#pause-readiness-and-live-boundary).
