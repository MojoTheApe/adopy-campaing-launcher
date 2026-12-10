-- ACL-3160: депозиты (FTD) из BI по дням. Приходят пушем POST /v1/bi-ftd (только FTDS > 0, сгруппированные).
-- Каждый пуш заменяет строки своих дней целиком; дни вне пуша не трогаются (история месяца).
CREATE TABLE bi_ftd (
  day TEXT NOT NULL,                          -- YYYY-MM-DD, день BI (Израиль)
  account_alias TEXT NOT NULL COLLATE NOCASE, -- ACCOUNT_ALIAS из BI, напр. FacebookDoc100
  adset_name TEXT NOT NULL COLLATE NOCASE,    -- ADSET_NAME из BI ('Unknown' — без ад-сета)
  ftds INTEGER NOT NULL,
  PRIMARY KEY (day, account_alias, adset_name)
);

-- Загрузка дня в BI: день считается загруженным при rows_total >= BI_MIN_ROWS (src/bi.js).
CREATE TABLE bi_loads (
  day TEXT PRIMARY KEY,
  loaded_at TEXT,            -- max(DATE_INSERTED) из BI, ISO со смещением
  rows_total INTEGER NOT NULL,
  ftd_total INTEGER NOT NULL,
  received_at TEXT NOT NULL
);
