# Shared operational status and campaign observations (ACL-3372)

The Hub keeps an additive canonical event journal scoped to the current account,
profile, owner and assignment generation. Routine Desktop and daily BI snapshot
producers retain their current contracts. The machine-local campaign inventory,
draft status and queue caches remain projections and continue to coordinate reads
and publishing; the shared operational Feed can read the Hub's current projection.

## Shared state DTO

Named Web integrators read `GET /v1/operational-state`. Each observation contains
`canonical_id`, normalized `profile_id`, `folder_id`, `multilogin_instance`,
`user_email`, `assigned_at`, actor-neutral `binding_ref`, `status`, `observed_at`,
`accepted_at`, `stale`, `version`, `latest_attempt_at`, `latest_attempt`,
`account_status` and `campaigns`. The binding digest is SHA-256 of the JSON
array of those first six identity fields. The current action assignment reference
remains role/actor/revision scoped; it is not the shared state identity.

The shared read uses the current Hub operational scope and checks its inventory
revision before returning data. Missing or ambiguous bindings remain unknown.
Ready, running, verifying, held locally, needs attention and unknown reflect
actual observations or job lifecycle events. A complete observation is considered
fresh for one hour; job activity older than thirty minutes is unknown. The
latest failed/partial attempt may mark a previous verified snapshot stale but
never replaces it. Campaign rows include observed configured/effective status
and source time. A verified Graph PAUSED creation additionally records the
historical desired status; a later provider observation may differ.

## Worker events and audit

Named Web workers write `POST /v1/operational-state/events` using their
originating assignment reference. Hub verifies the current assignment in the
same inventory-revision-fenced transaction. Audit sequence, event identity,
source time and independent job revision make duplicate and reordered events
deterministic. Actual Web workers stamp completion at UTC microsecond precision;
the receipt is derived from that original time and normalized facts, so replay
of a completed snapshot never creates a second observation. Hold evidence is
captured with the original read, rather than probing a new hold during replay.
Older millisecond input is accepted and normalized to the same fixed precision.
Complete reads replace the verified campaign list; partial or
failed reads preserve the last good list. Only verified PAUSED results contribute
an individual campaign observation. No raw provider payload, account tokens,
tracking/proxy details, error strings, campaign names, or captures are stored.
Job or hold metadata comes from the existing queue/hold state, without extra
profile reads. Submission failure cannot undo the local result. Missing central
events stay unknown/stale rather than asserting success.

Named scoped readers can obtain the last 100 audit entries for a current binding
at `GET /v1/operational-state/audit?binding_ref=...`. Audit history is limited to
30 days; the journal retains the latest verified full observation, attempt,
verified campaign entries and highest binding version to preserve last-good
observations after audit pruning. Unassigned/old bindings are never projected to
a new owner or profile generation. Worker events outside a seven-day source-time
window are rejected, including replay after retention.

Migration 0016 is additive and requires the normal owner-authorized deployment.
These source and tests do not deploy it or change production D1. The migration
and role/assignment/retry tests use only isolated FakeD1 instances and synthetic
named-user/provider responses.
