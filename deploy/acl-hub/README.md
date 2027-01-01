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
| `POST /v1/my-accounts/remove {account_names}` (ACL-3601) | юзер, `Bearer <ключ юзера>` | `200 {ok, removed}`: мягкое снятие своих назначений (строка остаётся, журнал `remove`), вместе со странами и ассетами этих аккаунтов; чужие строки не меняются, повтор безопасен; `400`, `401` |
| `POST /api/hidden-conversion {mode}` (ACL-3601) | OWNER_KEY | разовая конверсия старых отметок «hidden» в снятие: `dry_run`, `apply` (один раз), `rollback`; снимает только то, что после отметки не брали в работу снова (не назначали, не добавляли, не ставили в страну); для оставленных отвечает датой отметки, датой и видом позднего использования и причиной («то же время, решить нельзя» отдельно); `rollback` возвращает и их отметки; скрипт с `--names` пишет обе группы в файл вне репозитория и любой его копии; скрипт `scripts/acl_hidden_conversion.py` |
| `GET /v1/my-settings` (`If-None-Match`, ACL-3040) | юзер, `Bearer <ключ юзера>` | `200 {hidden: [{account_name, hidden, updated_at}], links: [{account_name, kind, value, removed_at, updated_at}]}` с `ETag` (возвращённые и снятые тоже), `304`, `401`. ACL-3660: снятие страны старше назначения, вернувшего эту страну, не отдаётся, а сама страна названа в `returned: [{account_name, value}]` (поля нет, если таких нет); два написания KLD — один аккаунт, из них действует последняя запись |
| `POST /v1/my-settings {hidden: [{account_name, hidden}], links: [{account_name, kind, value, removed}]}` (ACL-3040) | юзер, `Bearer <ключ юзера>` | `200 {ok, hidden, links}`; повтор безопасен, время ставит хаб, последняя запись выигрывает; `kind` только `country`/`asset`, `value` до 64 символов, до 2000 строк; чужие поля (в т.ч. `proxy_*`, `tracking_link`) и пустая пачка — `400`; `401` |
| `GET /api/users[?name=]` | админ | `{users: [...]}` с `active_accounts`; `name` (ACL-2919) — точное совпадение без учёта регистра |
| `GET /api/assignments?user_email=` (ACL-2919) | админ; тимлид — для себя и байеров из своего списка (ACL-3242) | `200 {user_email, name, accounts: [...]}`: активные и снятые строки (у снятых `removed_at`), поля те же, что у `/v1/my-accounts`, без proxy_* и tracking_link; `404` — юзера нет, `400` — нет `user_email` |
| `POST /api/assignments` `{user_email, rows:[{account_name, ad_account_id, page_id, page_name, country, multilogin_instance, folder_id, profile_id}]}` | админ; тимлид — для себя и байеров из своего списка (ACL-3242), новых юзеров тимлид не создаёт | `200 {ok, assigned}`, одной транзакцией; аккаунт, активный у другого юзера, не назначается никому, и админу тоже (ACL-3247): `409 {error: "taken", account_name, now_at?, taken: [{account_name, now_at?}]}`, ничего не пишется (ни строки, ни новый юзер; проверка — первой командой того же batch, так что параллельный запрос не проскочит); `now_at` (имя держателя) — только если вызывающий может им управлять; переносить — через `/transfer`; сбой D1 — `503 unavailable` и строка в лог (раньше `400`); повтор снимает `removed_at`; лишние поля (в т.ч. `proxy_*`, `tracking_link`) — `400`; неизвестный юзер создаётся как `buyer` (домен почты должен быть в `ALLOWED_EMAIL_DOMAINS`, иначе `400 domain not allowed`); необязательное `user_name` (ACL-2919) пишется в `users.name` только пока имя пусто, имя из Google не перезаписывается; ответ `{ok, assigned, created}` |
| `POST /api/assignments/remove` `{user_email, account_names}` | админ; тимлид — для себя и байеров из своего списка (ACL-3242) | `200 {ok, removed}`; ставит `removed_at`, строки не удаляются |
| `POST /api/assignments/transfer` `{account_name, from_email, to_email}` (ACL-3247) | админ; тимлид — если и `from`, и `to` в его списке (иначе `403 not_on_your_list`) | `200 {ok, account_name, from_email, to_email}`: одним batch строка копируется к `to` (профиль, act_, страна; `assigned_by` = вызывающий) и мягко снимается у `from` — обе записи только пока аккаунт активен у `from`; иначе `409 {error: "moved", now_at}` и ничего не пишется (`now_at` — имя держателя, если вы можете им управлять, иначе `null`); `404` — `to` нет, `400` — `to` отключён или тело неверно; сбой D1 — `503 unavailable` и строка в лог |
| `POST /api/users/role` `{email, role}` | `OWNER_KEY` или админ (ACL-3242) | `200`, `400`, `404`; роли `admin` / `team_lead` / `buyer`; так задаётся первый админ |
| `GET /api/assignment-log?account_name=&user_email=&lead_email=&limit=` (ACL-3249) | админ (и владелец) — всё; тимлид — строки о себе и об активных байерах своего текущего списка; байер — `403` | `200 {rows: [{id, at, actor_email, action, user_email, account_name, lead_email, extra}]}`, новые сверху, `limit` 1..500 (по умолчанию 100). `action`: `add`, `remove`, `self_add`, `transfer` (`user_email` — кому, `extra.from_email` — от кого), `watch_add`, `watch_remove` (`lead_email` — чей список). Фильтр `user_email` находит и передачи ОТ юзера. Тимлиду: почта людей вне его круга (он сам, его активные байеры, админы, `owner`) — `null`: другая сторона передачи, `actor_email`, чужой тимлид в `lead_email`; видна вся история его текущих байеров, в том числе до их попадания в его список; явный фильтр на чужого — `403 not_on_your_list`; `400` — плохой `limit` или почта; сбой D1 — `503` и строка в лог. Строку журнала пишет тот же batch D1, что и само изменение (условие то же), поэтому упавший batch не оставляет записи, а повтор без изменений — не пишется |
| `GET /v1/my-watch` (`If-None-Match`, ACL-3242) | тимлид, `Bearer <ключ юзера>` | `200 {buyers: [{email, name, disabled}]}` с `ETag` — активный список «Мои байеры», отключённые с `disabled: true`; `304`; `401`; `403` — не тимлид |
| `POST /v1/my-watch {add: [email], remove: [email]}` (ACL-3242) | тимлид, только свой список | `200 {ok, added, removed, errors: [{email, error}]}`; одной пачкой D1, ошибки по строкам (`unknown_user`, `disabled`, `not_a_buyer`, `self`, `bad_email`) не мешают остальным; снятие мягкое (`removed_at`); `400` — пустое тело, чужие поля, не строки, один email в обоих списках, больше 500 строк |
| `GET /v1/company-buyers` (ACL-3242) | тимлид или админ | `200 {buyers: [{email, name}]}` — неотключённые юзеры с ролью `buyer`/`team_lead`, по имени; источник для выбора «Мои байеры» |
| `GET/POST /api/watch?lead_email=` (ACL-3242) | админ | список любого тимлида: `GET` — `{lead_email, buyers}` с `ETag`, `POST` — то же тело и ответ, что у `/v1/my-watch`, `added_by` = админ (или `owner`); `400` — нет `lead_email` или юзер не тимлид, `404` — юзера нет |
| `POST /v1/builds` (ACL-3532, документ одной опубликованной кампании, JSON ≤ 1 000 000 байт UTF-8) | юзер, `Bearer <ключ юзера>` | `200 {ok, stored}`; `stored: false` — этот `build_id` уже есть, запись не меняется. Человек берётся из ключа, из тела — никогда. `400` — не тот документ, либо `{error: "not_clean", field}`: в поле ссылка с путём или путь файла; `401`; `413` — больше предела; `422` `unsupported_schema` или `{error: "unknown_field", field}` — клиент новее хаба (хранит и повторит). Список полей — `src/build_fields.js` |
| `GET /v1/builds?country=&asset=&from=&to=&limit=&cursor=` (ACL-3532) | любой активный юзер, `Bearer <ключ юзера>` | `200 {builds: [{build_id, person, campaign_id, campaign_name, base_name, account_name, ad_account_id, country, asset, app, partial, published_at, schema_version}], next}` — записи всех байеров, новые первыми; `from`/`to` — дни UTC включительно, `limit` до 100 (50), `next` — `cursor` следующей страницы или `null`; кампания, дописанная позже, показана один раз, последней записью; `400`, `401` |
| `GET /v1/builds/<build_id>` (ACL-3532) | любой активный юзер, `Bearer <ключ юзера>` | `200 {person, received_at, build}` — документ целиком (состав: `src/web/build_records.py`); `401`, `404` |
| `GET /v1/builds/saved?account=&act=&ids=` (ACL-3559; до 200 id кампаний) | юзер, `Bearer <ключ юзера>` | `200 {holds, saved}`: назначен ли аккаунт с этим рекламным кабинетом этому юзеру и у каких кампаний уже есть запись ACM; `400`, `401`. Записи `source: "meta"` (`POST /v1/builds`) принимаются только от держателя аккаунта с тем же номером кабинета в назначении (`409 not_your_account`; записи разных кабинетов друг друга не заменяют; `read_at` обрезается до времени приёма, новизна - по `read_at`), принадлежат его байеру и уступают записи ACM; `GET /v1/builds` принимает ещё `campaign_id` и помечает такие строки `source` |
| `GET /v1/build-history?country=&from=&to=` (ACL-3534; `country` можно повторить — имя и код одной страны, до 4; дни UTC включительно, длина периода не ограничена) | любой активный юзер, `Bearer <ключ юзера>` | `200 {me, records: [{person, first_published_at, build}], specs: [{person, account_name, campaign_id, name, published_at, first_published_at, spec, media}], truncated}` — кампании всех байеров за период одним чтением, новые первыми, до 600 и до 8 000 000 знаков каждого вида (`truncated` — старше есть ещё); `first_published_at` — первая публикация кампании, если её потом дозаливали; `specs` — кампании без записи, из `publish.spec`/`publish.stats`; поля — по спискам `src/build_history.js`, ссылки на лендинг нет; `400`, `401`. С `&cursor=` (ACL-3653; в первом запросе пустой) ответ содержит ещё `next`: им читается следующая часть, `null` — история прочитана вся; записи, пришедшие после первой части, в это чтение не входят; без `cursor` ответ прежний |
| `GET /v1/company-teams` (ACL-3556) | любой активный юзер (admin, team_lead, buyer), `Bearer <ключ юзера>` | `200 {teams: [{id, name}], buyers: [{match, name, team_ids}]}` с `Cache-Control: no-store`, всем одинаково: неархивные команды и неотключённые `buyer`/`team_lead`, в том числе без команды (`team_ids: []`); `responsible_admin` командой не считается. Тимлид без своей неархивной команды (ни одной, где он `lead`), у которого в `lead_watch` есть активный `buyer`/`team_lead`, добавляет производную команду `"<имя>'s team"` (ACL-3593): он сам и эти люди; `id` = `lead:` + хэш его email (двоеточие в id явной команды невозможно); без пригодного имени тимлида команды нет; это только фильтр — прав не даёт и ничего не пишет. Email, ролей, аккаунтов и назначений нет; `match` = `sha256("acl-company-teams:" + email)` — по нему сервер приложения находит имя из статистики и в браузер не передаёт; `name` = `null`, если имени нет или в нём адрес; `401`, `503` |
| `GET /v1/company-accounts` (ACL-3633) | любой активный юзер (admin, team_lead, buyer), `Bearer <ключ юзера>` | `200 {accounts: [{account, country, match, name}]}` с `Cache-Control: no-store`, всем одинаково: неснятые назначения неотключённых `buyer`/`team_lead`, по имени аккаунта; `country` — из назначения и активных `user_links` (`kind = country`), по строке на страну, или `""`; страна назначения, которую байер снял в ACM после назначения, не отдаётся (ACL-3651, так же в `/v1/team/overview` и `/v1/team/accounts`); `match` и `name` — как у `/v1/company-teams`. Email, ролей, профилей, папок, прокси, номеров кабинетов и страниц нет; аккаунт с адресом в имени не отдаётся; `401`, `503` |
| `GET /v1/library-access` (ACL-2914) | юзер, `Bearer <ключ юзера>` | `200 {repo, token}` с `Cache-Control: no-store`: токен общей библиотеки (`LIBRARY_TOKEN`) и репозиторий (`LIBRARY_REPO`); `401` — нет/битый/просроченный ключ; `403` — юзер отключён или домен не из `ALLOWED_EMAIL_DOMAINS`; `503 {error: "not configured"}` — секрет или репозиторий не заданы. Токен нигде не хранится и не логируется: только секрет Worker |
| `POST /v1/bi-ftd` `{loaded_at, days: [{day, rows_total, ftd_total, rows: [{alias, adset, cm, ftds}]}], accounts: [{alias, cm, day}], cms: [{code, name}]}` (ACL-3160; `cm`, `accounts`, `cms` необязательны) | задание BI, `Bearer <BI_PUSH_KEY>` | `200 {ok, days, rows, accounts, cms}`; байер аккаунта (`bi_accounts`) меняется только на более поздний день, имя байера (`bi_cm`) — на присланное; пуш пишется одной транзакцией, каждый его день заменяется целиком (пересчёт BI не складывается), дни вне пуша не трогаются; `503` — нет секрета, `401`, `413` (> 512 КБ или > 45 операторов D1: `2 + ⌈строк/20⌉` на день, `⌈аккаунтов/33⌉ + ⌈имён/50⌉`), `400 {error: "bad payload: <причина>"}` (чужие поля, > 40 дней, > 3000 строк, `ftds` вне 1–1000), `503` — сбой записи D1 (повторить). Байер — `CM_ID` из BI и его имя; денег нет |

Админ = владелец (`OWNER_KEY` или cookie) либо юзер с ролью `admin`; юзер без прав получает `403`, без ключа — `401`. Тимлид (`team_lead`, ACL-3242) читает и меняет аккаунты только себя и активных неотключённых байеров из своего списка `lead_watch`; чужая цель — `403 {error: "not_on_your_list"}`, по нему приложение перечитывает список. Одна проверка на всё — `canManage(env, actor, email)` в `src/users.js`. Ключ юзера: `<email>.<exp>.<hmac>`, HMAC-SHA256 секретом `USER_KEY_SECRET`; отключённый юзер не проходит. Токен Google хаб не хранит. Миграции `0008`, `0009`, `0011` (`lead_watch`) и `0013` (`assignment_log`, ACL-3249; номера 0006/0007 и 0012 заняты другими ветками). **Порядок для 0013: сначала `migrations apply`, потом `deploy`** — с новым кодом каждая запись назначений и списков пишет строку журнала в том же batch, и без таблицы `assignment_log` все они отвечают `503` (ничего не пишется). Секрет `USER_KEY_SECRET` ставится `wrangler secret put`; `ALLOWED_EMAIL_DOMAINS`, `GOOGLE_CLIENT_ID`, `CF_ACCESS_TEAM_DOMAIN` (`<team>.cloudflareaccess.com`) и `CF_ACCESS_AUD` (тег AUD приложения Access) — в `wrangler.local.toml`.

`heartbeat` в `events` не пишется, только обновляет `machines`. Событие с похожим на токен содержимым отклоняется. Исход прогона: `ok` / `failed` / `not_started`; отпечаток сбоя — 12 hex от нормализованного текста ошибки.

## Отчёты таблицей и FTD из BI (ACL-3160)

Дайджест «☀️ Вчера» уходит после 09:20 по Израилю, один раз в день (ключ `digest:<день>`). Это моноширинная таблица `<pre>` шириной до 34 символов: `Менеджер · Камп · OK · Fail · FTD` и строка «Итого». Строка — оператор (кто запускал, `manager` телеметрии); под ним с отступом в 2 пробела — байеры, на чьих аккаунтах он запускал, каждый со своими кампаниями и FTD. Строка оператора — сумма его байеров. Байер аккаунта — `CM_ID` из BI (`bi_accounts`, последний день аккаунта в BI), имя — из `bi_cm`. Аккаунта в BI нет — байер тот, кому аккаунт назначен в ACM (`account_assignments`, последнее действующее назначение, включённый пользователь с именем); если его первое слово совпало ровно с одним байером BI, это одна строка. Строка FTD без `CM_ID` (пусто или `Unknown`) идёт байеру аккаунта, туда же, куда его кампании; известный `CM_ID` строки главнее. Неизвестный код или аккаунт без назначения — «?». Почта в бот не выводится. Сбой чтения назначений: остаются байеры из BI. Если у оператора нет ни одного известного байера, вложенных строк нет. Так же устроены `/today`, `/yesterday`, `/mtd`, `/alltime` и «💰 FTD». Сбой чтения байеров: таблица без вложенных строк, отчёт уходит. Имена короткие: первое слово, а при совпадении — с инициалом. Задания, часы активности, не начатые кампании и кампании с проблемами свёрнуты в «Подробнее» под таблицей. Месячного итога в дайджесте нет: он есть только в команде `/mtd`.

FTD привязаны к кампаниям ACM менеджера по паре (аккаунт BI, ад-сет). `Unknown` считается по аккаунту и помечается `2*` со сноской. Спорный аккаунт или спорная пара достаются менеджеру последнего прогона. Менеджер без запусков вчера, но с FTD получает строку с «–». День считается загруженным, когда в `bi_loads` у него не меньше 200 строк BI.
- Вчера загружен: FTD за вчера.
- Вчера не загружен: FTD за последний загруженный день с подписью `FTD — за 8 Dec, последний день в BI`. Когда пуш принесёт вчера (даже после полуночи или после выходных), уходит одно сообщение «💰 FTD · <день>» с таблицей `Менеджер · FTD` (ключи `ftdwait:`/`ftd:<день>`). Хаб ждёт день до 7 дней, каждый день проверяется отдельно; не дождался — одно сообщение «BI не загрузил этот день за 7 дней».
- Сбой чтения BI: таблица без колонки FTD и строка `FTD: unavailable`, дайджест уходит как обычно.

Команды (и меню бота):
- `/today`: таблица без FTD, потому что BI грузит день только на следующий.
- `/yesterday`: как дайджест.
- `/mtd`: с 1-го числа, FTD по последний загруженный день.
- `/alltime` (или `/all_time`): всё, что есть в хабе. FTD считаются с первого дня, который BI прислал в хаб, и отчёт пишет `FTD с <дата> по <дата>`.
- `/operator <имя> [today|yesterday|all|YYYY-MM-DD]`: один оператор по байерам — `Байер · Камп · Акк · FTD` и «Итого», по умолчанию с 1-го числа. Имя ищется по началу, как в `/buyer`. «Камп» — запуски с id кампании Meta, без dry run; «Акк» — разные аккаунты; FTD — по дню депозита с любой кампании оператора, когда бы её ни запустили.

Карточка `/buyer` не меняется. Меню команд хаб ставит сам через `setMyCommands`, один раз на каждый новый список. После отказа Telegram повторяет не чаще раза в час. Хаб без `TG_WEBHOOK_SECRET` (DEV) меню общего бота не трогает.

`POST /api/digest-preview` (владелец: `OWNER_KEY` или cookie) сразу шлёт дайджест за вчера с пометкой `[preview]`. Дневную отметку он не ставит, так что настоящий дайджест в 09:20 всё равно уйдёт.

Пуш: `python scripts/acl_hub_bi_push.py [--dry-run]` на машине с доступом к BI (`BI_MYSQL_*`, `ACL_HUB_URL`, `ACL_HUB_BI_PUSH_KEY` в машинном `.env`) или n8n с теми же тремя SELECT. Имена байеров скрипт берёт только из `bi_stats.load_cm_map()` (локальная карта машины); не прочиталась — пуш уходит без имён, в отчётах такие байеры «?». Расписание: 09:10, затем каждые 30 мин до 21:00. Окно — с 1-го числа вчерашнего месяца (или со вчера − 7, если это раньше) по вчера. Окно уходит несколькими пушами: сначала байеры (аккаунты и имена), потом дни, новые первыми; в одном пуше не больше 45 операторов D1 (на тарифе Workers Free — 50 запросов к D1 на вызов) и 512 КБ, так что пуш проходит на любом тарифе. Отказ хаба скрипт печатает с причиной и номером части; уже принятые части записаны целиком, следующий запуск перешлёт всё окно.

День, который BI убрал целиком (в пуше его больше нет), остаётся в D1 с прежними цифрами: хаб заменяет только присланные дни. Убрать его можно, прислав этот день с `rows: []`.

### DEV (до прода)

```
# в wrangler.local.toml: [env.dev] name = "acl-hub-dev", своя D1 acl_hub_dev
npx wrangler d1 create acl_hub_dev
npx wrangler d1 migrations apply acl_hub_dev --env dev --remote --config wrangler.local.toml
npx wrangler secret put BI_PUSH_KEY --env dev --config wrangler.local.toml      # и OWNER_KEY, TG_BOT_TOKEN, TG_ALLOWED_CHATS = личный чат владельца
npx wrangler deploy --env dev --config wrangler.local.toml
```

Webhook для DEV не ставится: команды и меню остаются на проде. Для проверки команд на DEV нужен отдельный тестовый бот: его токен владелец сам кладёт в `TG_BOT_TOKEN` DEV, и webhook DEV ставится на этого бота. Затем `ACL_HUB_URL=<адрес DEV> python scripts/acl_hub_bi_push.py`, команды в тестовом боте и `POST /api/digest-preview`. Прод — только с OK владельца: `migrations apply` → `secret put BI_PUSH_KEY` → `deploy` → задание пуша.

## Тесты

```
cd deploy/acl-hub && node --test
```

## Поиск лендингов JCloudFront (ACL-3623)

Hub ищет лендинги сам, через API JCloudFront только на чтение. MCP ему не нужен, настройки
`JCLOUD_MCP_*` он не читает. Приложение и сайт обращаются к `POST /v1/jcloud/search`, как раньше.

- `src/jcloud.js`: вход сотрудника, проверка запроса и отбор полей ответа.
- `src/jcloud_api.js`: вход сервиса, чтение API, пределы времени и числа обращений.
- `src/jcloud_search.js`: поиск, группировка, хранение промежуточного результата в D1.
- `src/jcloud_records.js`: разбор записей и отпечаток `page-settings-v1`. Он обязан совпадать с MCP
  байт в байт, поэтому правила Python для чисел, пробелов и адресов повторены намеренно.

Большой поиск не помещается в один запрос: Hub читает часть, сохраняет её и отвечает `pending`, следующий
запрос продолжает. За один запрос новая работа начинается не дольше 6 секунд и не больше 32 обращений,
одновременно не больше 4. Каталог хранится 10 минут, карточка 30 минут, удалённая карточка 10 минут, ошибка 30 секунд
или дольше, если так попросил API.
В D1 лежат только открытые поля карточек, отпечатки и счётчики пределов.

Весь Hub работает под одной учёткой, поэтому пределы общие (таблица `jcloud_limits`):

- после HTTP 429 к API не обращается никто, 30–300 секунд по `Retry-After`; сохранённые ответы отдаются;
- один сотрудник может начать не больше 3000 обращений за 10 минут (`PERSON_CALLS`, `PERSON_MS` в
  `src/jcloud_api.js`). Столько нужно самому большому поиску. Уточните число, когда известна квота API.
  Меньше 1000 не ставьте: карточки хранятся 30 минут, и большой поиск может никогда не закончиться.

Для счётчика `jcloud_limits` хранит email сотрудника. Окно длится 10 минут, после него строку удаляет очистка
по расписанию (раз в 5 минут).

Прочитанное до остановки сохраняется, следующий поиск продолжает с того же места.
Незаконченный каталог старше 30 минут читается заново.

Настройка (выполняет владелец после согласования доступа с JCloudFront):

1. Получите для Hub отдельный доступ только на чтение. Доступ MCP не копируйте.
2. Примените миграции `0022_jcloud_search.sql` и `0024_jcloud_limits.sql` до выкладки кода. Они только
   добавляют таблицы.
3. Задайте секреты через `wrangler secret put ИМЯ --config wrangler.local.toml`: `JCLOUD_API_LOGIN`,
   `JCLOUD_API_PASSWORD` и, если их выдали, `JCLOUD_API_CLIENT_ID`, `JCLOUD_API_CLIENT_SECRET`.
   `JCLOUD_API_ORIGIN` нужен только для стенда, по умолчанию `https://api.jcloudfront.com`.
   Пароль и `JCLOUD_API_CLIENT_SECRET` короче 8 символов не принимаются: их нельзя надёжно искать в ответах.
   Логин короче 8 символов работает, но на утечку в ответах не проверяется.
4. Включите поиск: `JCLOUD_API_ENABLED=1`. Без него или без доступа ответ `503 unconfigured`.
5. Нужен платный тариф Workers: на бесплатном 10 мс CPU на запрос, а разбор даже нескольких страниц
   каталога, по замеру в Node, занимает больше.
6. Для перевода ACM Web укажите `JCLOUD_WEB_USE_HUB=1` в общем .env веб-шлюза и перезапустите процессы
   сотрудников. Настольная установка с локальным MCP переходит на Hub при `JCLOUD_LOCAL_MCP=0`.
   После перехода возврата к MCP при ошибке Hub нет.
7. Откат: выключите `JCLOUD_API_ENABLED` или верните прежнюю версию Worker. Таблицы можно оставить.

Ответы: 401 нет входа в Hub, 503 нет настройки, 504 не хватило времени, 502 внутренняя ошибка. При 502
в журнале строка `jcloud: <операция> failed (<причина>)`; `missing migration` значит, что миграции не применены. Ошибки
JCloudFront приходят как `ok: false` с кодом и паузой `retry_after_seconds`; `paused: true` — это настоящая пауза
(HTTP 429 или лимит сотрудника), и окно поиска показывает оставшиеся секунды.

`test/jcloud-mcp-reference.json` содержит вымышленные записи и ответы исходного кода MCP на них.

## Explicit team hierarchy (ACL-3367)

Migration 0014 adds teams, team memberships and an audit history. Team IDs are
stable identifiers supplied in an explicit plan. Names are display labels. An
employee can have several memberships, including different roles in different
teams. A membership can have the role `lead` (a current Hub team lead) or
`member` (an active buyer or team lead). Global administrators have equal
authorization without a team membership. An optional `responsible_admin`
association supplies admin-only presentation grouping. It changes no global
administrator permissions. Disabled users, removed memberships and archived
teams retain their records and cannot grant operational scope.

The new routes accept a verified active user key and return non-cacheable data.

| Route | Access and result |
| --- | --- |
| `GET /v1/teams` | Admin sees all teams, members, `responsible_admins` and the user roster, including inactive and unassigned users. Team leads see active members of teams they lead and their own eligible memberships elsewhere. Buyers see only their own eligible memberships. Non-admin responses contain no responsibility records. |
| `POST /api/teams/memberships` | Admin submits `{id, name, dry_run, assign:[{email,team_role}], remove:[email]}`. The required `dry_run` flag returns proposed changes without writes. It is advisory, and apply expresses reviewed desired state against current authorization. Apply creates or renames the given team and upserts/removes only the specified memberships atomically. Repeating an identical apply changes zero records. Removal is soft. Each request covers one team and at most 40 membership changes. |
| `GET /api/teams/migration-preview` | Admin reviews preserved legacy watch relationships as represented, unmapped, inactive or removed. No associations are inferred and no rows are changed. |

The existing authorized role endpoint records changed roles in the same atomic
batch as its update, distinguishing the service-owner action from an authenticated
administrator. Current global roles are checked when an explicit membership is read
or activated. A disabling or incompatible global role change soft-revokes the
affected explicit memberships and records a system-derived revocation in the same
database transaction. Re-enabling the user or restoring their role requires an
explicit membership regrant. Team and member mutations record only the rows that
actually changed. The authenticated initiating actor of a role change is recorded
separately from its automatic membership revocations.

For a backfill, inspect the legacy preview, prepare explicit IDs, names and
membership plans, verify each dry-run and apply only the approved scope. Repeat the
preview to identify remaining unmapped relationships. A buyer appearing on several
watch lists does not imply a unique team. Existing `lead_watch`, its audit history,
role names, sessions and desktop account-management API behavior remain intact
through this additive migration. The new hierarchy is the source for Web First
membership consumers. Remaining operational API authorization work and the
revision/conflict presentation for reviewed plans are tracked separately.

In isolated acceptance, back up the synthetic database, apply the new migration to a
copy, exercise both legacy and new routes, and verify the migration preserves
existing records and repeated plans produce no duplicates. Code rollback can retain the additive tables because
older workers do not use them. Do not delete the new tables or audit history if they
contain newly recorded memberships. Reconcile their state before a later
activation. Live rollout and verification of administrator identities require
owner acceptance under the existing deployment procedure.
