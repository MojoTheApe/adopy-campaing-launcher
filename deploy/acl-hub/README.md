# Хаб телеметрии ACL (`acl-hub`)

Принимает пачки событий от машин (тот же контракт, что у старого `deploy/event-log`), складывает их в D1 и сразу строит таблицы `machines`, `jobs`, `runs`. Владелец читает через `/api/*`. Дизайн: `docs/superpowers/specs/2026-11-17-acl-telemetry-hub-design.md`.

## Что нужно

- корпоративный аккаунт Cloudflare и тариф Workers Paid ($5/мес): на бесплатном у Worker 10 мс CPU на запрос, разбор пачки в них не укладывается;
- API-токен этого аккаунта с правами Workers Scripts Edit и D1 Edit — в машинном `.env` владельца как `CLOUDFLARE_API_TOKEN` (не в репо);
- Node 22.5+ (для тестов) и `npx wrangler`.

## Развёртывание

Все команды из папки `deploy/acl-hub`. Сначала `npx wrangler whoami`: должен быть новый аккаунт.

```
npx wrangler d1 create acl_hub                      # напечатает database_id
cp wrangler.toml wrangler.local.toml                # в копии: database_id = <id>; копия в .gitignore
npx wrangler d1 migrations apply acl_hub --remote --config wrangler.local.toml
npx wrangler secret put OWNER_KEY --config wrangler.local.toml   # длинная случайная строка, только у владельца
npx wrangler deploy --config wrangler.local.toml    # напечатает https://acl-hub.<поддомен>.workers.dev
curl -i https://acl-hub.<поддомен>.workers.dev/api/machines     # ожидание 401
```

В машинный `.env` владельца:

```
ACL_HUB_URL=https://acl-hub.<поддомен>.workers.dev
ACL_HUB_OWNER_KEY=<тот же OWNER_KEY>
```

## Проверка и перенос истории

1. Приём: на машине владельца `ACL_EVENT_LOG_URL=<адрес хаба>` и один цикл отправки; затем `GET /api/machines` с `Authorization: Bearer <OWNER_KEY>` показывает машину.
2. Перенос: `python scripts/acl_hub_backfill.py --db <копия event_log.sqlite>`. Повтор безопасен.
3. Сверка: `npx wrangler d1 execute acl_hub --remote --command "SELECT count(*) FROM events"` = число не-heartbeat событий локальной базы; прогоны Йотама за 16.11 — 12 строк (10 `ok`, 1 `failed`, 1 `not_started`).
4. Переключение машин: `DEFAULT_URL` в `src/acl_event_log/shipper.py` = адрес хаба, выпуск. **Только вместе** с `CYCLE_S = 120`: старый Worker на KV такую частоту не выдержит. Старый Worker не удалять 2 недели.
5. Архив владельца: `python scripts/acl_log_pull.py` (при заданных `ACL_HUB_URL`/`ACL_HUB_OWNER_KEY` читает хаб).

## Контракт

| Запрос | Кто | Ответы |
|---|---|---|
| `POST /v1/batch` (gzip ndjson ≤ 1 МБ, `X-ACL-Machine`, `X-ACL-Batch`) | машина, `Bearer <ACL_LIBRARY_TOKEN>` | `200 {accepted, duplicates, rejected}`, `400`, `401`, `413`, `503` |
| `POST /v1/backfill` (gzip ndjson, `X-ACL-Batch`) | владелец, `Bearer <OWNER_KEY>` | как выше |
| `GET /api/events?after=&limit=` | владелец | ndjson, заголовок `X-Next-After` |
| `GET /api/runs?from=&to=&manager=&outcome=&account=` | владелец | `{runs: [...]}` |
| `GET /api/jobs?from=&to=&manager=` | владелец | `{jobs: [...]}` |
| `GET /api/machines` | владелец | `{machines: [...]}` |
| `POST /v1/session` `{google_access_token}` | сотрудник домена из `ALLOWED_EMAIL_DOMAINS` | `200 {key, email, role, expires_at}` (ключ на 30 дней), `400`, `401` (Google не признал токен), `403` (email не подтверждён / чужой домен / чужой OAuth-клиент / юзер отключён), `503` (Google недоступен) |
| `POST /v1/session` `{cf_access_jwt}` (ACL-3098, веб-шлюз) | сотрудник, прошедший Cloudflare Access, домен из `ALLOWED_EMAIL_DOMAINS` | `200 {key, email, role, expires_at}`; хаб сам проверяет JWT: RS256 по JWKS `https://<CF_ACCESS_TEAM_DOMAIN>/cdn-cgi/access/certs`, `iss`, `aud` = `CF_ACCESS_AUD`, `exp`/`nbf` с допуском 60 с; `400` — пустой `cf_access_jwt`, `401` — подпись/`iss`/`aud`/срок не прошли, `403` — чужой домен или юзер отключён, `503` — не заданы `CF_ACCESS_TEAM_DOMAIN`/`CF_ACCESS_AUD`/`USER_KEY_SECRET` или ключи Access недоступны. Заголовкам хаб не верит, JWT не хранит и не логирует |
| `GET /v1/my-accounts` (`If-None-Match`) | юзер, `Bearer <ключ юзера>` | `200 {accounts: [...]}` с `ETag` (активные и снятые, у снятых `removed_at`), `304`, `401` |
| `POST /v1/my-accounts/seed {rows}` (ACL-2901) | юзер, `Bearer <ключ юзера>` | первый вход переносит карту машины: `200 {ok, seeded}` (строки с `assigned_by = 'seed'`); `409`, если у юзера уже есть хоть одна строка назначений (в т.ч. снятая); `400` на чужие поля (proxy_*, tracking_link) и больше 2000 строк |
| `GET /v1/my-settings` (`If-None-Match`, ACL-3040) | юзер, `Bearer <ключ юзера>` | `200 {hidden: [{account_name, hidden, updated_at}], links: [{account_name, kind, value, removed_at, updated_at}]}` с `ETag` (возвращённые и снятые тоже), `304`, `401` |
| `POST /v1/my-settings {hidden: [{account_name, hidden}], links: [{account_name, kind, value, removed}]}` (ACL-3040) | юзер, `Bearer <ключ юзера>` | `200 {ok, hidden, links}`; повтор безопасен, время ставит хаб, последняя запись выигрывает; `kind` только `country`/`asset`, `value` до 64 символов, до 2000 строк; чужие поля (в т.ч. `proxy_*`, `tracking_link`) и пустая пачка — `400`; `401` |
| `GET /api/users[?name=]` | админ | `{users: [...]}` с `active_accounts`; `name` (ACL-2919) — точное совпадение без учёта регистра |
| `GET /api/assignments?user_email=` (ACL-2919) | админ | `200 {user_email, name, accounts: [...]}`: активные и снятые строки (у снятых `removed_at`), поля те же, что у `/v1/my-accounts`, без proxy_* и tracking_link; `404` — юзера нет, `400` — нет `user_email` |
| `POST /api/assignments` `{user_email, rows:[{account_name, ad_account_id, page_id, page_name, country, multilogin_instance, folder_id, profile_id}]}` | админ | `200 {ok, assigned}`, одной транзакцией; повтор снимает `removed_at`; лишние поля (в т.ч. `proxy_*`, `tracking_link`) — `400`; неизвестный юзер создаётся как `buyer` (домен почты должен быть в `ALLOWED_EMAIL_DOMAINS`, иначе `400 domain not allowed`); необязательное `user_name` (ACL-2919) пишется в `users.name` только пока имя пусто, имя из Google не перезаписывается; ответ `{ok, assigned, created}` |
| `POST /api/assignments/remove` `{user_email, account_names}` | админ | `200 {ok, removed}`; ставит `removed_at`, строки не удаляются |
| `POST /api/users/role` `{email, role}` | только `OWNER_KEY` | `200`, `400`, `404`; так задаётся первый админ (`admin` / `buyer`) |
| `GET /v1/library-access` (ACL-2914) | юзер, `Bearer <ключ юзера>` | `200 {repo, token}` с `Cache-Control: no-store`: токен общей библиотеки (`LIBRARY_TOKEN`) и репозиторий (`LIBRARY_REPO`); `401` — нет/битый/просроченный ключ; `403` — юзер отключён или домен не из `ALLOWED_EMAIL_DOMAINS`; `503 {error: "not configured"}` — секрет или репозиторий не заданы. Токен нигде не хранится и не логируется: только секрет Worker |

Админ = владелец (`OWNER_KEY` или cookie) либо юзер с ролью `admin`; юзер без прав получает `403`, без ключа — `401`. Ключ юзера: `<email>.<exp>.<hmac>`, HMAC-SHA256 секретом `USER_KEY_SECRET`; отключённый юзер не проходит. Токен Google хаб не хранит. Миграции `0008` и `0009` (номера 0006/0007 заняты другими ветками). Секрет `USER_KEY_SECRET` ставится `wrangler secret put`; `ALLOWED_EMAIL_DOMAINS`, `GOOGLE_CLIENT_ID`, `CF_ACCESS_TEAM_DOMAIN` (`<team>.cloudflareaccess.com`) и `CF_ACCESS_AUD` (тег AUD приложения Access) — в `wrangler.local.toml`.

`heartbeat` в `events` не пишется, только обновляет `machines`. Событие с похожим на токен содержимым отклоняется. Исход прогона: `ok` / `failed` / `not_started`; отпечаток сбоя — 12 hex от нормализованного текста ошибки.

## Тесты

```
cd deploy/acl-hub && node --test
```
