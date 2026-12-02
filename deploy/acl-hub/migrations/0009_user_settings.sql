-- ACL-3040: настройки юзера, которые должны ехать за ним на любую машину.
-- Только ручное: скрытия самой синхронизации выводятся из account_assignments и сюда не пишутся.
-- Строки не удаляются: возврат аккаунта и снятие страны переводят строку, иначе вторая машина о них не узнает.
-- Без proxy_* и tracking_link: этих данных в хабе быть не должно. Номер 0007 занят другой веткой.
CREATE TABLE user_hidden (
  user_email   TEXT NOT NULL,
  account_name TEXT NOT NULL COLLATE NOCASE,
  hidden       INTEGER NOT NULL,          -- 1 скрыт, 0 возвращён
  updated_at   TEXT NOT NULL,             -- время хаба, не машины
  PRIMARY KEY (user_email, account_name)
);

CREATE TABLE user_links (
  user_email   TEXT NOT NULL,
  account_name TEXT NOT NULL COLLATE NOCASE,
  kind         TEXT NOT NULL,             -- country | asset
  value        TEXT NOT NULL COLLATE NOCASE,
  updated_at   TEXT NOT NULL,
  removed_at   TEXT,
  PRIMARY KEY (user_email, account_name, kind, value)
);
