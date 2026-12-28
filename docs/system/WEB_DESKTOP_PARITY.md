# Desktop workflows in Web Staging (ACL-3466)

Use this checklist with the live issue. An allowed HTTP route does not prove that a feature works.
Repeat each applicable check as Buyer, Team Lead and Admin. Test with two concurrent users,
then revoke a synthetic assignment between request and response. Verify that neither profile data
nor cached results cross assignments. Do not use a live ad write to verify these checks.

| Workflow | Implementation and acceptance |
| --- | --- |
| Builder preflight | Live and cached POST require Graph API, dry_run=1 and a named current account. Verify a successful plan, refusal on profile mismatch and zero writes. |
| Instant Forms and Page photos | Check Page ownership through the existing read session. Verify access loss while awaiting a response, also for a file upload. |
| Copy to accounts | Authorize source and every destination. Reject the request on any mismatch. Omit Desktop currency hints without assignment provenance. |
| Account selection and onboarding | Coordinate existing picker, approved inventory and role work in #2432, #2438, #2441 and #2458. Verify new account, duplicate and wrong owner. |
| Home, BI and sync | Reconcile #2430, #2450, #2453 and #2455. Verify country totals, unknown status, role switching and empty scope. |
| Logout and libraries | Reconcile #2431 and #2448. Check a new browser session, shared texts, targets and no client-side credentials. |
| Landing and tracking | Retest JCloudFront, Limited QA and Keitaro after integration, including saved selection across devices. |
| Profile handoff | Verify the take, return and verify buttons of the ordinary account control and managed device transfer (`tests/test_acl3376_feed_handoff.py`). A server reservation alone cannot prove a local launch. |
| Background actions | Verify account refresh, spend, targeting, warm profiles, history and commands against the current grant at execution time (`tests/test_acl3498_web_scope.py`). Rules stay unavailable. |
| Publication | Use offline Graph fixtures for PAUSED and readback. No live writes, activation or RPA creation during this work. |
| Server administration | Keep installation, host paths, connection secrets and provider sign-in under server administration. |

Before Staging deployment record the reviewed SHA, CI, backup and rollback. Verify Gateway and
workspace revisions separately. Record actual browser results with #2379. Keep production untouched.
