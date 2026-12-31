# Периметр безопасности Web-API

Статус: закрыты S-01, S-06, S-08, S-09, S-10 из аудита 2026-12-30.
Код: `app/services/access_guard.py`, `app/web/api.py`, `app/web/identity.py`,
`app/web/routers/auth.py`. Тесты: `tests/test_security_perimeter.py`,
`tests/test_identity_middleware.py`, `tests/test_auth_login.py`,
`tests/test_startup_guards.py`, `tests/test_crypto_webhook.py`.

Документ описывает **инвариант**, а не только реализацию: при изменении
middleware, CORS, деплоя или публичного вебхука эти правила должны остаться
верными.

## 1. Порядок middleware (S-01)

`add_middleware` в Starlette вставляет слой в начало списка, поэтому
**добавленный последним оказывается снаружи**. Фактический порядок
снаружи внутрь:

```
SecurityGuardMiddleware → CORSMiddleware → IdentityMiddleware → MemberMoneyMiddleware → FastAPI
```

* `SecurityGuardMiddleware` проверяет Host, Origin, `Sec-Fetch-Site` и
  local-only границу **до** личности, CORS и обработчика. Поэтому чужой
  Origin/Host получает 403 JSON `{"detail":{"code":...}}`, а не 401/200 и не
  `Access-Control-Allow-Origin`.
* `IdentityMiddleware` находится под CORS: preflight `OPTIONS` (без
  `Authorization`) не должен получать 401 раньше CORS-заголовков.
* Guard не видит `scope["studio_identity"]` (слой личности ещё не отработал).
  Право админа в accounts-режиме дают зависимости движка
  (`engine_access._verified_operator`), а не guard.

### CORS

`CORSMiddleware` больше не использует `*`:

* `allow_origins = allowed_origins()`;
* `allow_origin_regex` — только `http://`/`https://` на `localhost`,
  `127.0.0.1`, `[::1]` с любым портом;
* `allow_credentials=False`, явный список методов, `allow_headers=["*"]`.

`allowed_origins()` перечисляет loopback-варианты (порт 3000 и `WEB_PORT`,
http), не-loopback `WEB_HOST` (если задан), origin из `STUDIO_PUBLIC_URL` и
`VP_ALLOWED_ORIGINS`. Дополнительно `origin_allowed` принимает любой
loopback-origin (dev на другом порту, https на localhost, `[::1]`) и
same-host/port (с учётом порта по умолчанию 80/443). Подделки
`localhost.evil.example` и `127.0.0.1.evil.example` не проходят.

## 2. Контур оператора: решение и отклонение (S-01)

`X-VP-Operator` **по умолчанию не требуется**; контур включается явно:
`VP_OPERATOR_TOKEN_ENFORCE=1` (также `true/yes/on`). При включении он
проверяется только на изменяющих ручках из `_TOKEN_PATHS` и только в
owner-режиме; токен выдаёт `access_guard.get_operator_token()`.

Почему не «требовать всегда»:

1. SPA новой линии (`web/`) заголовок `X-VP-Operator` не отправляет, а ручки
   выдачи токена `/api/auth/operator-token` в API нет — включение по
   умолчанию заперло бы собственный интерфейс и все существующие тесты
   (`/api/kie-create/generate`, `/api/projects/{id}/stop`, action-layer,
   `/api/outsee/generate` и др.).
2. S-01 допускает явное исключение контура оператора. CSRF-граница после
   ремонта — строгий Host/Origin guard + CORS только для loopback +
   local-only в owner-режиме. В accounts-режиме право на движок даёт роль
   (`engine_access`/`studio_identity`), а не токен.

`_TOKEN_PATHS` и `path_needs_operator_token()` сохранены для opt-in-сред.
Маршрут `/api/auth/operator-token` не добавлялся (его отсутствие зафиксировано
`tests/test_front_api_surface.py`).

## 3. Owner-режим: loopback-инвариант (S-08)

`STUDIO_SESSION_SECRET` пуст ⇒ owner-режим, проверок личности нет. Его
безопасность держится на том, что сервер слушает только loopback и принимает
запросы только напрямую с этой машины.

* На старте (`_lifespan` в `app/web/api.py`):
  * `WEB_HOST=0.0.0.0`/`::`/`*` без учёток — отказ старта;
  * **любой другой не-loopback `WEB_HOST`** (например `192.168.1.50`) —
    `assert_safe_bind()` → `UnsafeBindError`, отказ старта;
  * исключение — только осознанный `ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH=true`
    (также `1/true/yes/on`): старт разрешён, в лог пишется `SECURITY:`-предупреждение.
* На запросе guard (`SecurityGuardMiddleware._verdict`):
  * без remote-флага: peer не loopback **или** любой forward-заголовок
    (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`, `X-Forwarded-Host`) → 403
    `local_only`;
  * remote-флаг снимает только local-only; Host/Origin проверяются как обычно.

**Риск remote-флага.** `ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH=true` в
owner-режиме снимает стартовый отказ и local-only: вся админка, `/api/fleet/*`,
`/api/db/*`, `/api/admin/*` становятся доступны всем, кто достучался до
порта. Это допустимо только для осознанного временного сценария в доверенной
сети; для удалённой работы нужны accounts-режим (`STUDIO_SESSION_SECRET` ≥ 32
байт, Postgres с RLS) и TLS (`SESSION_COOKIE_SECURE=true`). Флаг не
включать «для удобства».

**Мониторинг инварианта.** На живой установке без remote-флага:

* `netstat -ano | findstr :8765` — только `127.0.0.1:8765`;
* `GET /api/auth/status` — `accounts:false`;
* после рестарта в логе нет `SECURITY:`-предупреждения о не-loopback bind;
* `GET /api/docs` и `/api/openapi.json` из loopback открыты (owner), но с
  чужого Origin/Host — 403.

## 4. Публичный вебхук Bitcart (S-06 и интеграция с прокси)

В accounts-режиме `POST /api/crypto/webhook/<секрет>` публичен в
`IdentityMiddleware` (префикс `/api/crypto/webhook/` в `PUBLIC_PREFIXES`), но
**только этот префикс**: остальные `/api/crypto/*` по-прежнему требуют
личность. Префикс без завершающего слэша публичным не считается.

В owner-режиме вебхук по определению приходит снаружи через обратный прокси
(peer loopback + `X-Forwarded-For`). Поэтому из local-only отказа исключён
**только `POST /api/crypto/webhook/`**. Для него остаются:

1. проверка Host и Origin (чужой Origin/хост → 403 `bad_origin`/`bad_host`);
2. секрет в пути (`hmac.compare_digest` в роутере);
3. повторная сверка статуса счёта с Bitcart перед зачислением.

Чтобы проксированный Host был принят, публичное имя нужно явно разрешить:
`VP_ALLOWED_HOSTS=<домен>` **или** `STUDIO_PUBLIC_URL=https://<домен>`
(из него автоматически берутся разрешённые Host и Origin). Прокси должен
пропускать `/api/crypto/webhook/*` без собственной авторизации и без
буферизации, а также передавать публичный Host. Пример для Caddy:

```
pay.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

Что остаётся закрытым в owner-режиме через тот же прокси: все остальные
`/api/*`, включая `/api/projects`, `/api/admin/*`, `/api/fleet/*`,
`/api/crypto/topup/quote` и GET/иные методы на `/api/crypto/webhook/...` — 403
`local_only`. **UI остаётся локальным**: публичный адрес открывает только
вебхук, а не панель. Если нужен удалённый UI — это accounts-режим + TLS, а не
owner-режим с прокси.

Ограничение: доставку реального IPN от Bitcart через конкретный прокси и DNS
надо проверить на staging/проде; тесты проверяют только, что guard пропускает
`POST` с публичным Host и XFF до проверки секрета (неверный секрет → 404), а
остальной API закрыт.

## 5. Документация API (S-09)

`DOC_PATHS` (`/api/docs`, `/api/openapi.json`, `/api/docs/oauth2-redirect`) — owner-only в
accounts-режиме: участник с валидным токеном получает 404, админ — 200; в
owner-режиме открыты. Исключение `DOC_PATHS` из `path_is_owner_only` удалено.

## 6. Лимит входа (S-10)

`app/web/routers/auth.py`, `POST /api/auth/login`:

* **email**: порог 8 неудач, блокировка 300 с (как раньше; `_FAILURES`);
* **IP клиента**: порог 40 неудач, блокировка 300 с (`_IP_FAILURES`), выше
  порога — 429 с `Retry-After` даже для верного пароля;
* успешный вход снимает счётчик email и обнуляет счётчик IP;
* словари ограничены (`MAX_TRACKED_EMAILS=4096`, `MAX_TRACKED_IPS=2048`) и
  чистятся по TTL (`max(LOCKOUT_SEC, IP_LOCKOUT_SEC) * 2`), при переполнении
  выбрасываются самые старые записи;
* IP берётся из `request.client.host`; `X-Forwarded-For` учитывается только
  если peer — loopback (локальный прокси), берётся **последний** хоп (его
  дописывает прокси, клиентский левый адрес не доверяется). В owner-режиме
  запросы с XFF отсекает guard, кроме вебхука.

Остаточные риски: (а) зная email, чужой перебор всё ещё может заблокировать
его на 5 минут — это цена защиты от распределённого перебора по одному
аккаунту; (б) при прокси без корректного XFF все клиенты делят IP прокси, и
40 неудач способны временно закрыть вход всем — для продакшена нужен прокси,
который перезаписывает/дописывает XFF; (в) счётчики живут в памяти процесса и
сбрасываются рестартом.

## 7. Проверка

Автоматически (temp SQLite, без живого сервера):

```
.venv\Scripts\python.exe -m pytest tests/test_security_perimeter.py tests/test_identity_middleware.py -q
.venv\Scripts\python.exe -m pytest tests/test_auth_login.py tests/test_auth_registration.py -q
.venv\Scripts\python.exe -m pytest tests/test_startup_guards.py tests/test_front_api_surface.py tests/test_crypto_webhook.py -q
```

`test_security_perimeter.py` фиксирует: 403 чужому Origin/Host до handler'а;
прохождение same-origin/loopback; 403 `local_only` для remote peer и XFF;
opt-in токен оператора; публичность только вебхука; проксированный вебхук с
`VP_ALLOWED_HOSTS`/`STUDIO_PUBLIC_URL` → 404 по секрету, остальной API → 403;
отказ старта при конкретном сетевом IP; IP-лимит входа, TTL и пределы
словарей. Реальные команды PowerShell не выполняются: тело `{}` даёт 422
валидацией.

Безопасная проверка на staging-копии (отдельный порт, например 8792; живой
8765 не трогать):

```bash
# чужой Origin — 403 bad_origin (тело неполное, команда не исполнится)
curl -i -X POST http://127.0.0.1:8792/api/fleet/local/powershell \
  -H "Origin: https://evil.example" -H "Content-Type: application/json" -d '{}'
# same-origin — 422 (guard прошёл, до handler'а дошла валидация)
curl -i -X POST http://127.0.0.1:8792/api/fleet/local/powershell \
  -H "Origin: http://127.0.0.1:8792" -H "Content-Type: application/json" -d '{}'
# вебхук через прокси-заголовки при разрешённом Host (owner) — 404 по секрету
curl -i -X POST https://<публичный-домен>/api/crypto/webhook/wrong-secret \
  -H "X-Forwarded-For: 203.0.113.10" -H "Content-Type: application/json" -d '{}'
# остальной API через тот же прокси (owner) — 403 local_only
curl -i https://<публичный-домен>/api/projects -H "X-Forwarded-For: 203.0.113.10"
```

## 8. Не проверено / ограничения

* Живой сервер 8765 не перезапускался и не изменялся; новая логика
  проверялась тестами и staging-копией силами лида.
* Accounts-режим с Postgres/RLS live не поднимался; поведение ролей движка
  проверяется существующими тестами (`test_engine_routers_mount.py` и др.).
* Реальная доставка Bitcart IPN через прокси и TLS не проверялась.
* CORS/Origin проверены на уровне ASGI-запросов, без браузера; реальный
  cross-origin POST из браузера на staging стоит прогнать вручную.
* `X-VP-Operator` по умолчанию выключен — это осознанное решение п. 2;
  если среда может слать токен, включите `VP_OPERATOR_TOKEN_ENFORCE=1` и
  проверьте, что клиент действительно отправляет `X-VP-Operator`.

## 9. Fleet, локальные файлы и SSRF (S-02…S-05, S-07)

**Fleet local API (`app/web/routers/fleet.py`, `app/fleet/bundle.py`).**
`/api/fleet/local/*` и `/api/fleet/register` работают fail-closed по
`FLEET_AGENT_TOKEN`: пустой токен → 503, отсутствие/не Bearer → 401, неверный
→ 403. Сравнение — `hmac.compare_digest`, сам токен не логируется.
`FLEET_ENABLED=false` не отключает local-ручки и ручной `pull-to-main`
(только авто-пул). Владелец задаёт один длинный случайный токен
(`python -c "import secrets; print(secrets.token_urlsafe(48))"`) одинаково на
хабе и станциях, в `env`/секрет-хранилище (не в git); хаб шлёт его как
`Authorization: Bearer <FLEET_AGENT_TOKEN>`. Образцы — `.env.example`,
`deploy/studio/env.template`.

Файловый sandbox local-ручек — `settings.data_dir` (после `resolve()` +
`is_relative_to`), а не каталог репозитория: `..`, абсолютные/UNC/ADS-пути,
двоеточия и симлинки наружу отклоняются; `.env` исключён из текстового
просмотра; upload ограничен 512 МиБ, пишется чанками и удаляет недописанный
файл при ошибке; удаление корня `data/` запрещено. Ручной `pull-to-main`
проверяет бандл до записи (имена/типы/дубли/manifest/лимиты: 2 GiB архив,
20 000 членов, 1 GiB на член, 4 GiB распакованного) и при `ValueError`
отвечает 400; запись идёт только под `data_dir`.

**Локальные медиа (`app/services/local_file_access.py`).** Outsee-скачивание и
KIE-загрузчик принимают только существующие файлы под
`data/generations`, `data/tenants`, `data/videos`, `data/batches` (плюс
проверка арендатора через `file_scope.assert_readable`; чужой/отсутствующий →
404, вне whitelist → 400). `state.db`, `.env`, `data/library` и корень
репозитория недоступны.

**SSRF (`app/services/net_guard.py`, S-02/S-03/S-07).** Пользовательский
http(s)-URL проверяется на публичность: только http/https, без userinfo; IP-
литералы и DNS-ответы (все адреса) не должны быть private/loopback/link-local/
reserved/multicast/unspecified, включая IPv4-mapped/6to4/Teredo/NAT64; имена
`localhost`, `*.local`, `*.internal` и метаданные облаков запрещены. В Outsee
(скачивание и rehost) проверяются и DNS-ответы; в KIE-загрузчике
(`resolve_dns=False`) — IP-литералы и имена, потому что файл по URL скачивает
KIE, а не VIA. Скачивание VIA идёт вручную по редиректам с проверкой каждого
хоста, лимитом размера и таймаутом; `force_rehost` пользовательского URL в
Outsee использует только этот путь. DNS-ошибка = отказ. Остаточный риск:
DNS-rebinding между проверкой и соединением (соединение идёт по имени, а не по
проверенному IP) — для полного закрытия нужен pin проверенного IP на сокете.

Проверка:
`tests/test_local_file_access.py`, `tests/test_net_guard.py`,
`tests/test_outsee_rehost_security.py`, `tests/test_fleet_bundle_security.py`,
`tests/test_fleet_local_security.py`, `tests/test_fleet_router.py`.
