-- ACL-3244: снимки аккаунтов по дням (состояние, расход, лиды, FTD). Их присылает ACL того,
-- кому аккаунт сейчас назначен (POST /v1/my-snapshots, ключ юзера). Одна строка на аккаунт и день,
-- последняя принятая запись выигрывает. Номера 0010/0011 заняты другими задачами (ACL-3163), пропуск намеренный.
-- Без proxy_* и tracking_link: этих данных в хабе быть не должно.
CREATE TABLE account_snapshots (
  account_name TEXT NOT NULL COLLATE NOCASE,  -- как в account_assignments
  day          TEXT NOT NULL,                 -- YYYY-MM-DD, день отчёта на машине
  state        TEXT NOT NULL,                 -- active | issue | dead | new | unknown
  state_reason TEXT,
  spend        REAL,
  leads        INTEGER,
  ftd          INTEGER,
  currency     TEXT,
  user_email   TEXT NOT NULL,                 -- кто записал; наружу не отдаётся
  at           TEXT NOT NULL,                 -- время хаба при приёме
  PRIMARY KEY (account_name, day)
);

-- Чистка старше 120 дней идёт по дню.
CREATE INDEX idx_account_snapshots_day ON account_snapshots (day);
