-- Exclusive ownership is keyed by physical Multilogin profile, not assignment.
-- Deadline expiry does not delete ownership or establish closure.
CREATE TABLE IF NOT EXISTS profile_ownership (
    profile_id TEXT PRIMARY KEY,
    binding_ref TEXT NOT NULL,
    epoch INTEGER NOT NULL CHECK (epoch > 0),
    revision INTEGER NOT NULL CHECK (revision > 0),
    phase TEXT NOT NULL CHECK (phase IN ('owned', 'closing')),
    owner TEXT NOT NULL,
    target TEXT,
    expires_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS profile_ownership_audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT NOT NULL,
    binding_ref TEXT NOT NULL,
    epoch INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    actor TEXT NOT NULL,
    operation TEXT NOT NULL,
    phase TEXT NOT NULL,
    owner TEXT NOT NULL,
    target TEXT,
    accepted_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS profile_ownership_audit_profile ON profile_ownership_audit(profile_id, seq);
