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
  team_role    TEXT NOT NULL CHECK (team_role IN ('lead', 'member', 'responsible_admin')),
  added_at     TEXT NOT NULL,
  removed_at   TEXT,
  PRIMARY KEY (team_id, user_email)
);

CREATE INDEX idx_team_memberships_user ON team_memberships (user_email, removed_at);

CREATE TABLE team_audit (
  id          INTEGER PRIMARY KEY,
  at          TEXT NOT NULL,
  actor_email TEXT NOT NULL,
  action      TEXT NOT NULL CHECK (action IN (
    'team_create', 'team_rename', 'member_set', 'member_remove', 'member_revoke', 'role_change'
  )),
  team_id     TEXT,
  user_email  TEXT,
  old_value   TEXT,
  new_value   TEXT
);

-- Revalidate activation within the write transaction.
CREATE TRIGGER team_membership_insert_role BEFORE INSERT ON team_memberships
WHEN NEW.removed_at IS NULL AND NEW.team_role IN ('lead', 'member', 'responsible_admin')
  AND EXISTS (SELECT 1 FROM teams WHERE id = NEW.team_id)
  AND EXISTS (SELECT 1 FROM users WHERE email = NEW.user_email)
  AND NOT EXISTS (
  SELECT 1 FROM teams t, users u WHERE t.id = NEW.team_id AND t.archived_at IS NULL
    AND u.email = NEW.user_email AND u.disabled = 0 AND (
      (NEW.team_role = 'lead' AND u.role = 'team_lead')
      OR (NEW.team_role = 'member' AND u.role IN ('buyer', 'team_lead'))
      OR (NEW.team_role = 'responsible_admin' AND u.role = 'admin')
    )
)
BEGIN
  SELECT RAISE(ABORT, 'invalid active team membership');
END;

CREATE TRIGGER team_membership_update_role BEFORE UPDATE OF team_role, removed_at ON team_memberships
WHEN NEW.removed_at IS NULL AND NEW.team_role IN ('lead', 'member', 'responsible_admin')
  AND EXISTS (SELECT 1 FROM teams WHERE id = NEW.team_id)
  AND EXISTS (SELECT 1 FROM users WHERE email = NEW.user_email)
  AND NOT EXISTS (
  SELECT 1 FROM teams t, users u WHERE t.id = NEW.team_id AND t.archived_at IS NULL
    AND u.email = NEW.user_email AND u.disabled = 0 AND (
      (NEW.team_role = 'lead' AND u.role = 'team_lead')
      OR (NEW.team_role = 'member' AND u.role IN ('buyer', 'team_lead'))
      OR (NEW.team_role = 'responsible_admin' AND u.role = 'admin')
    )
)
BEGIN
  SELECT RAISE(ABORT, 'invalid active team membership');
END;

-- A revoked membership needs explicit review before a restored user can use it.
-- The system-derived event records each effective revocation. An authenticated
-- role change records its initiating actor separately in the same batch.
CREATE TRIGGER team_membership_revoke_user AFTER UPDATE OF role, disabled ON users
WHEN OLD.role IS NOT NEW.role OR OLD.disabled IS NOT NEW.disabled
BEGIN
  INSERT INTO team_audit (at, actor_email, action, team_id, user_email, old_value, new_value)
  SELECT strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'system', 'member_revoke',
    team_id, user_email, team_role, NULL
  FROM team_memberships WHERE user_email = NEW.email AND removed_at IS NULL AND (
    NEW.disabled <> 0 OR NOT (
      (team_role = 'lead' AND NEW.role = 'team_lead')
      OR (team_role = 'member' AND NEW.role IN ('buyer', 'team_lead'))
      OR (team_role = 'responsible_admin' AND NEW.role = 'admin')
    )
  );
  UPDATE team_memberships SET removed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
  WHERE user_email = NEW.email AND removed_at IS NULL AND (
    NEW.disabled <> 0 OR NOT (
      (team_role = 'lead' AND NEW.role = 'team_lead')
      OR (team_role = 'member' AND NEW.role IN ('buyer', 'team_lead'))
      OR (team_role = 'responsible_admin' AND NEW.role = 'admin')
    )
  );
END;

CREATE TRIGGER team_membership_revoke_team AFTER UPDATE OF archived_at ON teams
WHEN OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL
BEGIN
  INSERT INTO team_audit (at, actor_email, action, team_id, user_email, old_value, new_value)
  SELECT NEW.archived_at, 'system', 'member_revoke', team_id, user_email, team_role, NULL
  FROM team_memberships WHERE team_id = NEW.id AND removed_at IS NULL;
  UPDATE team_memberships SET removed_at = NEW.archived_at
  WHERE team_id = NEW.id AND removed_at IS NULL;
END;
