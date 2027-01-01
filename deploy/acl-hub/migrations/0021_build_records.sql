-- ACL-3532: the full composition of every published campaign. One row per publish result, never changed afterwards.
-- `user_email` comes from the person's key. `record` is the whole document; the columns before it serve the list.
CREATE TABLE build_records (
  build_id       TEXT PRIMARY KEY,
  user_email     TEXT NOT NULL COLLATE NOCASE,
  campaign_id    TEXT NOT NULL,
  campaign_name  TEXT NOT NULL,
  base_name      TEXT NOT NULL,
  account_name   TEXT NOT NULL COLLATE NOCASE,
  ad_account_id  TEXT NOT NULL,
  country        TEXT NOT NULL COLLATE NOCASE,
  asset          TEXT NOT NULL COLLATE NOCASE,
  app            TEXT NOT NULL,
  partial        INTEGER NOT NULL CHECK (partial IN (0, 1)),
  published_at   TEXT NOT NULL,
  received_at    TEXT NOT NULL,
  schema_version INTEGER NOT NULL,
  record         TEXT NOT NULL
);
CREATE INDEX idx_build_records_published ON build_records (published_at, build_id);
CREATE INDEX idx_build_records_country_asset ON build_records (country, asset, published_at);
CREATE INDEX idx_build_records_campaign ON build_records (campaign_id, user_email, published_at);
