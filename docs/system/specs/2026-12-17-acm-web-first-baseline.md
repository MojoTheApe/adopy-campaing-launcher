# ACM Web First architecture

This decision record defines the ACM Web First target and the checks needed before changing how teams use ACM. It is part of [ACL-3366](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2366).

## Decisions

1. ACM Web becomes the primary interface after a phased pilot demonstrates feature parity and safe recovery. Desktop ACM and its data remain available during the transition. Retirement requires a separate decision.
2. Hub is the authority for operational identities, roles, teams, assignments and shared revisions. Reconcile existing account and profile mappings before use. Migrate additively, preserve history and review ambiguous rows before assigning them.
3. Company BI provides spend, leads and FTD reporting to authorized employees. BI visibility grants no permission to operate an account. The operational Feed groups records by team, lead and buyer according to the actor's scope. Callers retain their own identity throughout.
4. The server verifies role and account scope when a request arrives and again before queued work acts. Administrators manage the authorized inventory, team leads manage their own and their active team's accounts, and buyers manage their own active assignments. Mutations require a current grant. Unavailable authority or conflicting updates block the action.
5. Begin with scoped conditional polling and monotonic revisions. Support reconnect, a fresh scoped snapshot when the revision window is unavailable, and conflict checks for concurrent writes. Evaluate push for authorized invalidation after measuring the polling baseline. Distinguish confirmed state from stale or unavailable data.
6. One execution context may own a profile at a time. A user may take ownership only after the prior context confirms closure. Returning the profile requires confirmed closure by the user and a fresh grant for the next owner. Expiry alone cannot establish closure. Preserve a manual recovery path and keep advertising automation draft-only.
7. Campaign creation in all ACM product entry points uses Graph API only, with PAUSED campaign status and independent verified readback. The 2026-12-19 owner decision supersedes RPA campaign creation; preserve its source for potential authorized account management. Retain unresolved outcomes for reconciliation and never switch a failed Graph attempt to RPA.

## Verification and rollback

Use synthetic identities, accounts and profiles in isolated environments. Verify the role matrix and revocation between request and execution, account reconciliation and rerun safety, revision conflicts and reconnect, and profile exclusivity through interrupted handoff. Check that Desktop functions and existing data survive the transition.

For each rollout decision, record the exact tested build, the independent review and the applicable acceptance evidence. Retain the previous known-good version and a verified, compatible recovery path. Exercise rollback with synthetic data before any approved live change.

## Tracker milestones

| Handoff item | ACL Tracker | Scope |
| --- | --- | --- |
| WB-01 | [ACL-3366](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2366) | Architecture and migration baseline |
| WB-02 | [ACL-3367](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2367) | Authoritative Hub teams and membership |
| WB-03 | [ACL-3368](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2368) | Account inventory and guarded migration |
| WB-04 | [ACL-3369](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2369) | Operational scope enforcement |
| WB-05 | [ACL-3370](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2370) | Hierarchical Account Feed |
| WB-06 | [ACL-3371](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2371) | Web onboarding and BI mapping |
| WB-07 | [ACL-3372](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2372) | Shared operational status and snapshots |
| WB-08 | [ACL-3373](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2373) | Revisioned sync and conflict protection |
| WB-09 | [ACL-3374](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2374) | Push invalidation |
| WB-10 | [ACL-3375](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2375) | Exclusive profile ownership |
| WB-11 | [ACL-3376](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2376) | Profile handoff in the Feed |
| WB-12 | [ACL-3377](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2377) | Managed local profile agent |
| WB-13 | [ACL-3378](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2378) | Release identity and recovery readiness |
| WB-14 | [ACL-3379](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2379) | Cross-role and Desktop compatibility QA |
| WB-15 | [ACL-3380](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2380) | Phased cutover and rollback |
