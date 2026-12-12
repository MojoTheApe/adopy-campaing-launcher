-- ACL-3242: личный список байеров тимлида («Мои байеры»). Один байер может быть в списках нескольких тимлидов.
-- Снятие мягкое, как у назначений: строка остаётся, removed_at ставится; повторное добавление снимает removed_at.
-- Роль team_lead живёт в users.role (там нет CHECK), меняется через POST /api/users/role.
CREATE TABLE lead_watch (
  lead_email  TEXT NOT NULL,
  buyer_email TEXT NOT NULL,
  added_by    TEXT NOT NULL,              -- тимлид, email админа или 'owner'
  added_at    TEXT NOT NULL,              -- время хаба
  removed_at  TEXT,
  PRIMARY KEY (lead_email, buyer_email)
);
