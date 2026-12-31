-- ACL-3640: shared limits of the JCloudFront service account. Safe to empty at any time. Times are epoch milliseconds.
CREATE TABLE jcloud_limits (
  key        TEXT PRIMARY KEY,           -- 'pause' for the whole Hub, or 'person:<email>'
  used       INTEGER NOT NULL DEFAULT 0, -- upstream calls of this person in the current window
  expires_at INTEGER NOT NULL            -- end of the pause or of the window
);
