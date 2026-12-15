-- ACL-3249: история назначений, передач и списков тимлидов. Номер 0012 занят веткой ACL-3244 (account_snapshots),
-- пропуск намеренный. Строку пишет тот же batch D1, что и само изменение: откат batch — нет и строки журнала.
-- Пишется только то, что действительно изменилось (повторное добавление активной строки — без записи).
CREATE TABLE assignment_log (
  id           INTEGER PRIMARY KEY,
  at           TEXT NOT NULL,                  -- время хаба
  actor_email  TEXT NOT NULL,                  -- кто сделал: email юзера или 'owner'
  action       TEXT NOT NULL CHECK (action IN ('add', 'remove', 'self_add', 'transfer', 'watch_add', 'watch_remove')),
  user_email   TEXT NOT NULL,                  -- чей аккаунт; у transfer — кому передан; у watch_* — байер
  account_name TEXT COLLATE NOCASE,            -- у watch_* пусто
  lead_email   TEXT,                           -- только у watch_*: чей список
  extra        TEXT                            -- JSON; у transfer {"from_email": ...}
);

CREATE INDEX idx_assignment_log_user ON assignment_log (user_email, id);
CREATE INDEX idx_assignment_log_account ON assignment_log (account_name, id);
CREATE INDEX idx_assignment_log_lead ON assignment_log (lead_email, id);
CREATE INDEX idx_assignment_log_from ON assignment_log (json_extract(extra, '$.from_email'), id);
