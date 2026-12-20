# Web First acceptance record (ACL-3379)

Use a clean temporary Windows checkout and the pinned test dependencies. Use
a new empty ACL_CONFIG_DIR and clear ACL_LIBRARY_REPO, ACL_LIBRARY_TOKEN and
ACL_LIBRARY_BRANCH. Run offline tests with Chromium installed. Keep user data,
deployment configuration, credentials and provider connections outside the runner.

## Reproduction

```powershell
git log -1 --format="%H %T"
python -V
node -v
npm --prefix deploy/acl-hub test
$tests = Get-ChildItem tests/test_*.py | Where-Object Name -Match '^test_(acl(3183|3199|3339|3369|337[0-7]|338[589]|3391|340[0-3]|3173|3098_gateway)|jcloud_(hub|landing)|packaged_runtime_identity|web_source_identity|profile_process_lease|profile_slots_adaptive_memory|publish_profile_slots|builder_archive_browser|builder_targeting_commit|targeting_registry|acl1771_targeting_resolver|web_acl_update)'
python -B -m pytest -q --disable-warnings -ra --tb=short @($tests.FullName)
```

The Hub feed test uses an in-memory migrated database. Three synthetic admins
each see seven accounts and seven leads. A buyer belongs to two teams. Removing
one membership reduces the first lead's view from seven leads to two. The other
lead and buyer retain five leads each. Admin totals stay unchanged. Disabling
one admin rejects its existing credential while a different admin retains access.

| Isolated coverage | Evidence needed outside the test suite |
| --- | --- |
| Hub hierarchy, BI scope, assignment conflicts, stale revisions and revocation | Owner verifies all three admin identities separately, reconciles inventory and verifies an actual buyer assignment with counts before and after |
| Browser feed, targeting, shared goals, landing selection and synthetic media | Two authorized pilot users verify propagation and isolation, including approved Drive upload and readback |
| Access policy model, profile locks, failure and recovery | Confirm MFA, home access, remote health after reboot and preserved Desktop data |
| Campaign preparation, progress and responsive layout | Select approved account, target, text and creative. Observe Graph API job and read back PAUSED in the dashboard and provider. No activation or RPA creation |
| Profile transfer and blocked operations | Observe host opening and closure, transfer, manual local opening, refusal of concurrent open and publish, verified return. Check optional managed launch separately |
| Source identity and regression | Record exact installed version and tree, Linux Python 3.11/3.13 and Windows Python 3.13 jobs, installation, repair, update and recovery evidence |

Keep all live checks pending until an authorized isolated pilot. Confirm the
provider plan limit and configured slot ceiling before any load measurement.
Record concurrency, memory and CPU on the approved host. Stop on mismatched
identity, missing closure evidence or a data discrepancy. Preserve the previous
installation and follow [staging recovery](STAGING.md). Require independent
review and explicit owner acceptance before widening the pilot.
