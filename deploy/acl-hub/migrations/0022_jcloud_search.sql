-- ACL-3623: resumable JCloudFront landing search. Rebuildable cache of public card fields and fingerprints:
-- no raw content, attributes or credentials. Safe to empty at any time. Times are epoch milliseconds.
CREATE TABLE jcloud_catalogs (
  scope        TEXT PRIMARY KEY,   -- SHA-256 of the upstream filters
  snapshot_id  TEXT NOT NULL,
  as_of        TEXT,
  total        INTEGER,            -- NULL until the first upstream page is read
  pages        INTEGER,
  domain_id    INTEGER,
  complete     INTEGER NOT NULL DEFAULT 0 CHECK (complete IN (0, 1)),
  error_code   TEXT,
  error_retry  INTEGER,
  expires_at   INTEGER NOT NULL,
  lease_owner  TEXT,
  lease_until  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE jcloud_catalog_pages (
  snapshot_id  TEXT NOT NULL,
  page         INTEGER NOT NULL,
  rows         TEXT NOT NULL,      -- JSON [[id, card or null], ...]
  PRIMARY KEY (snapshot_id, page)
) WITHOUT ROWID;
CREATE TABLE jcloud_cards (
  landing_id    INTEGER PRIMARY KEY,
  landing       TEXT,              -- NULL: the card is unavailable
  configuration TEXT,              -- NULL: the card cannot be classified
  error_retry   INTEGER,           -- set when the read failed
  expires_at    INTEGER NOT NULL
);
CREATE INDEX idx_jcloud_cards_expires ON jcloud_cards (expires_at);
