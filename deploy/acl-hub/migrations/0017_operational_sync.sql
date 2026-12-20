-- ACL-3373: durable actor-scoped acknowledgements for revision-guarded internal assignment changes.
CREATE TABLE operational_assignment_receipts (
  actor_email TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  body_digest TEXT NOT NULL,
  accepted_at TEXT NOT NULL,
  PRIMARY KEY (actor_email, idempotency_key)
);
