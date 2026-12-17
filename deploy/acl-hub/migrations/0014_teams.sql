-- ACL-3367: explicit teams are separate from account roles and legacy watch lists.
-- Conversion of watch relationships requires a reviewed mapping, so this migration
-- leaves existing identities, assignments and watch relationships in place.
CREATE TABLE teams (
  id          TEXT NOT NULL PRIMARY KEY CHECK (id <> '' AND id = trim(id)),
  name        TEXT NOT NULL CHECK (trim(name) <> ''),
  created_at  TEXT NOT NULL,
  archived_at TEXT
);

CREATE TABLE team_memberships (
  team_id      TEXT NOT NULL REFERENCES teams (id),
  user_email   TEXT NOT NULL REFERENCES users (email),
  team_role    TEXT NOT NULL CHECK (team_role IN ('lead', 'member')),
  added_at     TEXT NOT NULL,
  removed_at   TEXT,
  PRIMARY KEY (team_id, user_email)
);

CREATE INDEX idx_team_memberships_user ON team_memberships (user_email, removed_at);
