-- ACL-3372: binding-scoped canonical worker observations and redacted audit.
-- Existing BI daily snapshots are a separate projection and are unchanged.
CREATE TABLE operational_state_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  binding_ref TEXT NOT NULL,
  event_id TEXT NOT NULL,
  body_digest TEXT NOT NULL,
  actor_email TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('job', 'observation', 'campaign', 'hold')),
  correlation_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  source_at TEXT NOT NULL,
  accepted_at TEXT NOT NULL,
  payload TEXT NOT NULL,
  UNIQUE (binding_ref, event_id)
);
CREATE INDEX operational_state_binding ON operational_state_events(binding_ref, kind, correlation_id, revision, source_at);
CREATE INDEX operational_state_retention ON operational_state_events(accepted_at);
