-- Who completed or changed the working binding (profile, ad account, Page, country) of an active assignment.
-- Written in the same D1 batch as the change itself.
CREATE TABLE assignment_binding_log (
  id           INTEGER PRIMARY KEY,
  at           TEXT NOT NULL,
  actor_email  TEXT NOT NULL,
  user_email   TEXT NOT NULL,
  account_name TEXT NOT NULL COLLATE NOCASE,
  before_json  TEXT NOT NULL,
  after_json   TEXT NOT NULL
);
CREATE INDEX idx_assignment_binding_log_account ON assignment_binding_log (account_name, id);

-- Changes of people and teams only. A Web assignment reference includes this number, so a revoked and restored
-- person never regains an old reference, while another person adding an account does not interrupt running work.
CREATE TABLE access_revision (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL);
INSERT INTO access_revision VALUES (1, 0);
CREATE TRIGGER access_user_update AFTER UPDATE OF email, role, disabled ON users BEGIN UPDATE access_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER access_user_delete AFTER DELETE ON users BEGIN UPDATE access_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER access_team_update AFTER UPDATE OF id, archived_at ON teams BEGIN UPDATE access_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER access_team_delete AFTER DELETE ON teams BEGIN UPDATE access_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER access_member_update AFTER UPDATE ON team_memberships BEGIN UPDATE access_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER access_member_delete AFTER DELETE ON team_memberships BEGIN UPDATE access_revision SET version = version + 1 WHERE id = 1; END;
-- An assignment taken away and given back starts a new reference as well.
CREATE TRIGGER access_assign_restore AFTER UPDATE OF removed_at ON account_assignments
  WHEN OLD.removed_at IS NOT NULL AND NEW.removed_at IS NULL AND OLD.assigned_at IS NEW.assigned_at
  BEGIN UPDATE access_revision SET version = version + 1 WHERE id = 1; END;
-- The same for a buyer taken off a lead's "My buyers" list and put back.
CREATE TRIGGER access_watch_restore AFTER UPDATE OF removed_at ON lead_watch
  WHEN OLD.removed_at IS NOT NULL AND NEW.removed_at IS NULL
  BEGIN UPDATE access_revision SET version = version + 1 WHERE id = 1; END;
