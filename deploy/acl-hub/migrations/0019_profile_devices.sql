-- A distinct operator-enrolled credential per employee workstation. No raw secrets.
CREATE TABLE IF NOT EXISTS profile_devices (
  device TEXT PRIMARY KEY,
  employee TEXT NOT NULL UNIQUE,
  token_sha TEXT NOT NULL UNIQUE,
  revoked INTEGER NOT NULL DEFAULT 0,
  last_seen INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS profile_commands (
  profile_id TEXT PRIMARY KEY,
  device TEXT NOT NULL,
  token_sha TEXT NOT NULL,
  epoch INTEGER NOT NULL,
  binding_ref TEXT NOT NULL,
  command_id TEXT NOT NULL UNIQUE,
  deadline INTEGER NOT NULL,
  state TEXT NOT NULL,
  receipt TEXT,
  report_until INTEGER
);
CREATE INDEX IF NOT EXISTS profile_commands_device ON profile_commands(device, state);
