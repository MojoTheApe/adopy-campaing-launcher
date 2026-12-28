-- ACL-3368: administrative reconciliation receipts. Assignments stay authoritative.
CREATE TABLE inventory_imports (
  plan_id TEXT PRIMARY KEY,
  actor_email TEXT NOT NULL,
  input_digest TEXT NOT NULL,
  source_at TEXT NOT NULL,
  applied_at TEXT NOT NULL,
  result TEXT NOT NULL
);

-- The revision binds preview and apply to one committed inventory snapshot.
CREATE TABLE inventory_revision (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL);
INSERT INTO inventory_revision VALUES (1, 0);

CREATE TRIGGER inventory_assign_insert AFTER INSERT ON account_assignments BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_assign_update AFTER UPDATE ON account_assignments BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_assign_delete AFTER DELETE ON account_assignments BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_user_insert AFTER INSERT ON users BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_user_update AFTER UPDATE ON users BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_user_delete AFTER DELETE ON users BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_team_insert AFTER INSERT ON teams BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_team_update AFTER UPDATE ON teams BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_team_delete AFTER DELETE ON teams BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_member_insert AFTER INSERT ON team_memberships BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_member_update AFTER UPDATE ON team_memberships BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
CREATE TRIGGER inventory_member_delete AFTER DELETE ON team_memberships BEGIN UPDATE inventory_revision SET version = version + 1 WHERE id = 1; END;
