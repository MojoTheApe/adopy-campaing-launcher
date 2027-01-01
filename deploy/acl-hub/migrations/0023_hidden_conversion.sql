-- ACL-3601: the one-time conversion of old "hidden" marks into removals. Additive: new tables only.
-- The single row of hidden_conversion keeps the conversion from running twice; the backup rows are what a rollback reads.
CREATE TABLE hidden_conversion (
  id             INTEGER PRIMARY KEY CHECK (id = 1),
  applied_at     TEXT NOT NULL,
  rolled_back_at TEXT
);

CREATE TABLE hidden_conversion_backup (
  applied_at   TEXT NOT NULL,
  source       TEXT NOT NULL CHECK (source IN ('assignment', 'link', 'mark')),
  user_email   TEXT NOT NULL,
  account_name TEXT NOT NULL COLLATE NOCASE,
  kind         TEXT,
  value        TEXT,
  old_row      TEXT NOT NULL            -- the whole row as it was, JSON
);
