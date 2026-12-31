# Крипто-пополнение через Bitcart — контракт реализации

> **Восстановлен и сверен с рабочим репозиторием 30.12.2026.** Номера миграций в тексте
> (`0025_crypto_invoices`, `0026_credit_scale_x100`) соответствуют фактическим в этом
> репозитории; в исходной ветке 18.11.2026 они назывались `0018/0019`. Исторические
> пометки «курс не меняем» (17.11.2026) сняты решением владельца: 1 $ = 100 кредитов
> (`CREDIT_USD_RATE=0.01`, миграция `0026`). Актуальный статус и результаты проверок —
> `docs/CRYPTO-TOPUP-BITCART.md` §12 и `docs/CRYPTO-TOPUP-AUDIT.md`. Код 30.12.2026 не
> менялся, кроме восстановления документации/тестов/мока и S-06 в `identity.py`
> (владелец — `security-perimeter`).

Рабочая спека для исполнителей. Установка Bitcart — `docs/CRYPTO-TOPUP-BITCART.md`.
Здесь только код студии, который пишем **без сервера**: шлюз подменяется моком в тестах.

## 0. Границы

В этой задаче НЕ делаем:

- **историческая граница 17.11.2026 (снята):** «не меняем шкалу кредитов»; фактически
  решением владельца курс 1 $ = 100 кредитов уже введён — `credit_usd_rate=0.01`,
  `CREDIT_USD_RATE=0.01`, миграция `0026_credit_scale_x100` (в ветке 18.11 — `0019`), всё
  считается через `usd_per_credit()`. Дополнительно шкалу в этой задаче не меняем;
- не делаем выплаты/возвраты (только приём);
- не трогаем BTCPay/Helius-доку (там история);
- не меняем существующие публичные контракты `/api/billing/*`.

**Решение владельца 17.11.2026: тарифов и подписок нет.** Модель — pay-as-you-go:
пополнил баланс на свободную сумму, тратишь на операции. Следствия для этой задачи:

- в панели «Платежи» сетка тарифов (`PLANS`, `PLAN_GROUPS`, `limitRows`) **убирается**:
  остаются баланс, история, кнопка «Пополнить» и модалка;
- на витрине единица называется **«токены»** (решение 17.11.2026; в фактическом UI 30.12.2026 —
  **«кредиты»**, см. §10), внутри остаются кредиты (`credit_ledger`, `credits_micro`,
  `usd_per_credit`) — переименования в коде нет;
- подписки (`POST /api/admin/users/{id}/subscription`), MRR в админке и блок тарифов на
  лендинге — **вне контура оплаты**, выпиливаются отдельной задачей, к крипто-приёму
  отношения не имеют.

Готовность: работает при `CRYPTO_TOPUP_ENABLED=false` (полное отсутствие эффекта), при
включённом флаге без настроек Bitcart отдаёт понятную 503, на SQLite тесты проходят без
Postgres, на Postgres миграция создаёт таблицу и RLS-политику.

## 1. Владение файлами (чужое не править)

| Владелец (30.12.2026) | Файлы |
|---|---|
| backend-агент | `app/settings.py`, `app/models.py`, `migrations/versions/0025_crypto_invoices.py`, `migrations/versions/0026_credit_scale_x100.py`, `app/services/tenant_tables.py`, `app/services/rls_apply.py`, `app/services/credit_ledger.py`, `app/services/bitcart_client.py`, `app/services/crypto_payments.py`, `app/web/routers/crypto_payments.py` |
| security-perimeter | `app/web/identity.py` — публичный префикс вебхука `/api/crypto/webhook/` (S-06, исправлено 30.12.2026); крипто-поток файл не правит |
| frontend-агент | `web/src/components/panels/left-bottom/payments-panel.tsx`, `web/src/components/billing/crypto-topup-modal.tsx`, `web/src/components/billing/crypto-ui.tsx` |
| verifier | `tests/test_crypto_payments.py` (54), `tests/test_crypto_webhook.py` (29), `scripts/mock_bitcart.py` + чтение всего |
| Lead | `app/web/api.py`, `.env.example`, `deploy/studio/env.template`, `docs/*` |

Если правка нужна в чужом файле — не править, написать владельцу/Lead. В исходной ветке
18.11.2026 модалка лежала в `web/src/components/panels/left-bottom/crypto-topup-modal.tsx`,
а `identity.py` был у backend; в рабочем репозитории пути и владельцы другие.

## 2. Настройки (`app/settings.py`, стиль `Field(default, alias="ENV")`)

```
crypto_topup_enabled: bool = False        # CRYPTO_TOPUP_ENABLED
bitcart_url: str = ""                     # BITCART_URL  (https://pay.example.com)
bitcart_store_id: str = ""                # BITCART_STORE_ID
bitcart_token: str = ""                   # BITCART_TOKEN (секрет)
crypto_webhook_secret: str = ""           # CRYPTO_WEBHOOK_SECRET (секрет)
crypto_topup_min_usd: float = 5.0         # CRYPTO_TOPUP_MIN_USD
crypto_topup_max_usd: float = 500.0       # CRYPTO_TOPUP_MAX_USD
crypto_topup_expiration_min: int = 30     # CRYPTO_TOPUP_EXPIRATION_MIN
crypto_topup_max_open: int = 10           # CRYPTO_TOPUP_MAX_OPEN (открытых счетов на арендатора)
crypto_bitcart_timeout_s: float = 15.0    # CRYPTO_BITCART_TIMEOUT_S
studio_public_url: str = ""               # STUDIO_PUBLIC_URL (публичный HTTPS студии)
credit_usd_rate: float = 0.01             # CREDIT_USD_RATE: $1 = 100 кредитов (решение 17.11)
```
Плюс `bitcart_configured()` в сервисе: url+store+tokens непусты (секрет вебхука не входит —
без него работает сверка). `STUDIO_PUBLIC_URL` даёт `studio_public_base` без хвостового `/`;
пусто — `notification_url`/`redirect_url` не передаются, вебхук не дойдёт.

## 3. Модель `CryptoInvoice` (`app/models.py`, рядом с Coupon*)

Стиль как у `CreditEntry`: `Mapped[...]`, `Uuid(as_uuid=False)` для id/tenant, наивный UTC
`datetime` (через `_now()`), JSON — `JSON` тип.

```
__tablename__ = "crypto_invoices"
id: str uuid PK
tenant_id: str uuid index
provider: str(16) default "bitcart"
external_id: str(64) index            # id инвойса Bitcart
amount_usd_micro: int BigInt          # сколько клиент попросил (микродоллары)
credits_micro: int BigInt             # сколько зачислим (микрокредиты, из usd_per_credit)
status: str(16) index default "new"   # new|paid|credited|expired|invalid|partial|refunded|error
invoice_status: str(16) default ""    # сырой статус Bitcart
exception_status: str(16) default ""  # paid_partial|paid_over|failed_confirm|""
asset: str(16) default ""             # что выбрал клиент (usdt/eth/btc...), для истории
network: str(32) default ""           # tron|ethereum|bsc|bitcoin|...
expected_amount: str(64) default ""   # сумма в крипте, как строку (Decimal)
address: str(128) default ""          # адрес получателя этого счёта
payment_url: str default ""           # uri для QR
rate_usd: str(64) default ""          # курс на момент оплаты (справочно)
tx_hashes: JSON default list          # список хешей
methods: JSON default list            # методы для фронта (см. §4)
raw: JSON default dict                # последний ответ Bitcart (без секретов)
created_at, updated_at: datetime
expires_at: datetime | None
settled_at: datetime | None
credited_entry_id: str uuid | None    # проводка, которой начислили
last_error: str(255) default ""
__table_args__ = (
  UniqueConstraint("provider","external_id", name="uq_crypto_invoices_ext"),
  Index("ix_crypto_invoices_tenant_status","tenant_id","status"),
  Index("ix_crypto_invoices_status_updated","status","updated_at"),
)
```

## 4. Миграция `0025_crypto_invoices.py`

В рабочем репозитории фактически две миграции: `0025_crypto_invoices.py` (таблица,
индексы, UNIQUE, RLS) и `0026_credit_scale_x100.py` (пересчёт ×100). Они уже написаны и
входят в цепочку `0024 → 0025 → 0026`; в исходной ветке 18.11.2026 это `0018/0019`.
30.12.2026 миграции не менялись; `0025` проверена тестом
`test_migration_0025_is_idempotent_and_reversible`, вся цепочка `0001…0026` — E2E на чистой
SQLite. Отдельного теста идемпотентности `0026` нет (см. аудит §6).

`0025` использует `op.get_bind()`, `sa.inspect`, create только если таблицы нет; индексы +
unique. После создания на Postgres:
`from app.services.rls_apply import apply_tenant_isolation_sync; apply_tenant_isolation_sync(bind, ["crypto_invoices"])`
— модуль `app/services/rls_apply.py` в рабочем репозитории есть (в ветке 18.11 его не было,
D1); на SQLite функция no-op. `downgrade` — drop table если есть.
`app/services/tenant_tables.py`: `"crypto_invoices"` лежит в `CREDIT_TABLES` (не в
`BASE_TENANT_TABLES`; касса устроена отдельно) — `check_coverage`/`all_isolated()` его видят.

## 5. `credit_ledger.topup()`

Фактическая сигнатура: `topup(session, tenant_id, amount_micro, *, memo="", ref_table="",
ref_ids=None, entry_id="")`. `ref_table`/`ref_ids` пишутся в `CreditEntry` (в проде `ref_ids`
— JSON-список строк id); `entry_id` — id проводки, который вызывающий знает до возврата
(крипто-счёт ссылается на неё в той же транзакции — `credited_entry_id`). По умолчанию —
прежнее поведение; существующие вызовы не трогать.

## 6. `app/services/bitcart_client.py`

Тонкий HTTP-клиент, только async, без ретраев на создание:

```
class BitcartError(Exception): ...            # сеть/таймаут/не-2xx
class BitcartClient:
    def __init__(self, base_url, token, timeout=15.0)
    async def create_invoice(self, payload: dict) -> dict      # POST {base}/api/invoices
    async def get_invoice(self, invoice_id: str) -> dict       # GET  {base}/api/invoices/{id}
```
- `Authorization: <token>` (без `Bearer`).
- `httpx.AsyncClient(timeout=httpx.Timeout(timeout), follow_redirects=False)`.
- base: убрать хвостовые `/`.
- Не логировать токен и тело заголовков. Ошибки — `BitcartError` с короткой причиной
  (код ответа + первые 200 символов тела, без токена).
- `get_invoice` можно один раз повторить при `httpx.TransportError` (только GET).

## 7. `app/services/crypto_payments.py`

```
CREDITS_PER_MICRO = 1_000_000
def credits_micro_for_usd(usd: Decimal) -> int      # int(usd / usd_per_credit() * 1e6), floor
def to_usd_micro(usd: Decimal) -> int               # int(usd*1e6)
def normalize_methods(invoice: dict) -> list[dict]  # терпимый парсер payments[]
async def create_topup(session, tenant_id, amount_usd) -> CryptoInvoice
async def refresh_invoice(session, inv: CryptoInvoice) -> CryptoInvoice
async def apply_settlement(session, inv: CryptoInvoice) -> bool   # CAS + начисление
async def sync_pending(session, limit: int = 25) -> int           # фоновая сверка
```

`create_topup`:
1. Проверить флаг/конфиг → `TopupUnavailable` (`app.services.crypto_payments`), роутер → 503.
2. `Decimal(str(amount_usd))`, квантование до 2 знаков; min/max; иначе `ValueError` → 400.
3. Счёт открытых (`status in ("new","paid","partial")`) < `crypto_topup_max_open`, иначе 429.
4. `INSERT` строки `status="new"`, `amount_usd_micro`, `credits_micro` — ДО внешнего вызова.
5. `payload = {"price": "<usd>", "currency": "USD", "store_id": store, "order_id": str(inv.id),
   "notification_url": f"{public_base}/api/crypto/webhook/{secret}",
   "redirect_url": f"{public_base}/home", "expiration": expiration_min}`.
   `redirect_url` — на `/home`: страницы `/balance` в студии нет (проверено 2026-11-18),
   редирект туда дал бы 404 после оплаты.
   `public_base` — `settings.studio_public_base` (от `STUDIO_PUBLIC_URL`); пусто (или пуст
   `CRYPTO_WEBHOOK_SECRET`) — `notification_url` не передаём, работает только фоновая сверка.
   `redirect_url` передаётся только при непустом `public_base`.
6. Ответ: `external_id`, `expires_at` (из `expiration_seconds`/`time_left` или now+expiration),
   `methods=normalize_methods(...)`, `raw` (scrub `notification_url` — там секрет), commit.
7. Ошибка Bitcart → `status="error"`, `last_error`, commit, пробросить `TopupUnavailable` →
   роутер отдаёт **503** (не 500; в ветке 18.11 в спеке было «502/503», фактически 503).
   Счёт остаётся `error` с `last_error`; новый счёт создаётся новым действием человека.

`normalize_methods`: на каждый элемент `invoice["payments"]` собрать
`{"asset","network","label","amount","address","uri","required_confirmations","sender_address_required"}`:
`asset` = `currency` (usdt/eth/btc/usdt_trx…), `network` из `wallet.network` (eip155:1 → ethereum,
tron:… → tron, bsc → bsc) — если непонятно, оставить сырую строку; `address` = `payment_address`
(fallback `lookup_field`), `uri` = `payment_url`, `label` человеческое: «USDT (TRON)» из
`asset`+`network` (словарь в модуле). Пропускать методы без адреса.

`refresh_invoice`: `get_invoice(external_id)` → обновить `invoice_status`, `exception_status`,
`methods` (если пришли), `expected_amount`, `rate_usd`, `tx_hashes`, `raw`; затем `apply_settlement`.

`apply_settlement` (CAS) — единственное место начисления:
1. `if inv.status in ("credited","refunded","expired","invalid","error") and not
   (inv.status == "expired" and gateway_status == "complete"): return False`.
   Исключение для `expired`: счёт закрыли по времени, а шлюз потом увидел платёж и
   сказал `complete` — деньги реальные, кредиты обязаны начислиться (§11.3, тест
   `test_late_payment_after_expiry_is_credited`).
2. Маппинг:
   - `pending` → `new`; `paid|confirmed|unconfirmed` → `paid`; `complete` → к начислению;
   - `expired` → `expired`; `invalid` → `invalid`; `refunded` → `refunded`;
   - `exception_status=="paid_partial"` и статус не complete → `partial` (без начисления).
3. Только для complete: `UPDATE crypto_invoices SET status='credited', settled_at=:now
   WHERE id=:id AND status IN ('new','paid','partial','expired')` (на PG — `.returning(id)`;
   на SQLite тот же UPDATE + `rowcount`). Если 0 строк — уже начислено/закрыто, выйти.
4. `amount = effective_price` из ответа Bitcart (фактически полученные USD, строка), иначе
   `amount_usd_micro`; пересчитать `credits_micro = credits_micro_for_usd(amount)`; для
   `paid_over` — по факту, memo «переплата».
5. `topup(session, inv.tenant_id, credits_micro, memo=..., ref_table="crypto_invoices",
   ref_ids=[...])`; сохранить `credited_entry_id`; commit ОДНОЙ транзакцией.
6. Возвращает True/False; при ошибке БД — rollback и raise (кредит не потерян: статус не
   закоммичен → фоновая сверка повторит).

`sync_pending(session, limit)`: выбрать счета по трём причинам (объединить через `OR`):
1. `status in ("new","paid","partial")` и `updated_at < now - 20s` — обычная сверка;
2. `status in ("new","paid","partial")` и `expires_at < now - 6h` — давно истёкший
   открытый счёт надо закрыть, даже если его только что читали. Статус в условии
   обязателен: иначе уже закрытый счёт с протухшим `expires_at` выбирался бы вечно;
3. `status == "expired"` и `expires_at > now - 24h` и `updated_at < now - 2h` —
   поздняя оплата: шлюз мог передумать после дефолта, а IPN у Bitcart без ретраев.
   Окно сутки, перепроверка раз в два часа (тесты
   `test_sync_pending_rechecks_a_recently_expired_invoice`,
   `test_sync_pending_leaves_old_closed_invoices_alone`).
По одной `refresh_invoice` в try/except (ошибка одного не валит пачку), вернуть
число обработанных.

## 8. Роутер `app/web/routers/crypto_payments.py`

```python
router = APIRouter(tags=["crypto"])   # подключается в app/web/api.py (Lead)
```

Порядок в каждой ручке: сначала `_ensure_available()` (503, если `CRYPTO_TOPUP_ENABLED=false`
или `bitcart_configured()` ложно — **до** проверки личности), затем `_require_tenant()`:
- в режиме владельца (`STUDIO_SESSION_SECRET` пуст) → синтетический арендатор
  `00000000-0000-0000-0000-000000000001` (пополнение работает, кассы нет);
- в режиме учётных записей без тенанта (админ/владелец) → 400; участник получает свой tenant;
- чужой счёт → 404. Никаких своих токенов; сессия как у `/billing/balance`.

`POST /billing/topup/crypto` — тело `{"amount_usd": "10.00"}` (строка или число). Ответ 200:
```
{"invoice": {"id","status","amount_usd":"10.00","credits":"1000",
  "expires_at":"…Z","methods":[{"asset","network","label","amount","address","uri",
  "required_confirmations","sender_address_required"}],
  "warning":"Отправляйте только …"}}
```
`methods` пустой до ответа шлюза; `warning` — предупреждение о сети/сумме.
Ошибки: 400 неверная сумма/лимиты, 429 слишком много открытых, 503 не настроено/шлюз
недоступен (`{"detail": "<человеческий текст>"}`).

`GET /billing/topup/crypto/options` — правила для модалки:
`{"min_usd":"5.00","max_usd":"500.00","credits_per_usd":"100","expiration_min":30}`; 503 при
выключенной фиче/неконфиге.

`GET /billing/topup/crypto?limit=10` — история своих счетов (1…50, по убыванию `created_at`):
`{"invoices":[{...как invoice..., "created_at","settled_at","credited_credits":"500"|null,
"asset","network"}]}`. Чужие счета не попадают; `credited_credits` только для `credited`.
Список читает БД и к шлюзу не ходит.

`GET /billing/topup/crypto/{invoice_id}` — свой счёт арендатора (404 чужой/битый id).
Ответ `{"invoice": {...как выше..., "credited_credits": "1000"|null, "settled_at":…,
"stale": false, "updated_at":…}}`. Обновляет у Bitcart, только если счёт открыт и запись
старше 30 с (`_REFRESH_AFTER`); ошибка Bitcart не валит ответ — `stale: true`, последнее
известное.

`POST /crypto/webhook/{secret}` — БЕЗ авторизации (S-06, см. ниже):
- `secret` сравнить с `settings.crypto_webhook_secret` через `hmac.compare_digest`;
  не задан/не совпал → 404 (не 401: не подтверждаем существование).
- Тело `{"id": str, "status": str}` (`await request.json()`; битое/не объект → 400);
  тело без `id` → 200 `{"ok": true}` без эффекта.
- Телу НЕ доверять: найти счёт по `external_id` под `allow_all_tenants(session)` (системный
  проход; не `set_config(...)` напрямую), затем `refresh_invoice` (авторитетный источник) →
  `apply_settlement`. Неизвестный id → 200 без эффекта.
- Всегда 200 `{"ok": true}` кроме 404 по секрету/битого JSON; ошибка Bitcart и прочие
  исключения логируются, ответ 200 (Bitcart не ретраит, 500 шумит и мешает дебагу); после
  ошибки сессия сбрасывается.
- Не логировать секрет пути и тело целиком. Путь вебхука виден в access-логе прокси — логи
  не публиковать.

`app/web/identity.py` (владелец — `security-perimeter`): `PUBLIC_PREFIXES` содержит
`"/api/crypto/webhook/"` рядом с `"/api/voices/"`; `path_requires_identity` и
`path_is_owner_only` пускают его без токена. В `PUBLIC_PATHS` не добавлять (путь
параметризован). `/api/crypto/webhook` без слэша, остальные `/api/crypto/*` и
`/api/billing/*` защищены. До 30.12.2026 префикса не было — вебхук получал 401 (S-06);
исправлено и проверено 83/83, крипто-поток `identity.py` не редактировал. Участнику (`member`)
ручки `/api/billing/topup/crypto*` разрешены префиксом `/api/billing/`.

**Прокси и owner-режим (интеграция `security-perimeter`, 30.12.2026):** в owner-режиме
`SecurityGuardMiddleware` выпускает снаружи через обратный прокси только
`POST /api/crypto/webhook/`; публичный Host должен быть разрешён
`VP_ALLOWED_HOSTS=<домен>` или `STUDIO_PUBLIC_URL=https://<домен>` (Host/Origin
проверяются, затем секрет, затем перезапрос счёта). Остальные `/api/*` через тот же прокси —
403 `local_only`, UI остаётся локальным; для удалённого UI — accounts-режим + TLS. Caddy
проксирует `/api/*`, не буферизовать; детали — `docs/SECURITY-PERIMETER.md` §4.

## 9. Фоновая сверка

Уже подключено в `app/web/api.py` (`_start_crypto_sync` в lifespan, рядом с observer): если
`settings.crypto_topup_enabled` — задача `asyncio.create_task(crypto_sync_loop(),
name="crypto-topup-sync")`; цикл `while True`: `sleep(60)`, `async with session_scope() as s:
await sync_pending(s)`, всё в try/except (`logger.exception`, не падать), отмену по
`CancelledError` пробрасывать. Задача гасится на остановке (список задач в lifespan).
Внутри `sync_pending` перед каждым счётом заново поднимается `allow_all_tenants(session)`,
ошибка одного счёта — rollback/`expunge_all` и идём дальше; id счетов берутся строками до
отката (иначе `MissingGreenlet`).

## 10. Фронт

Фактические файлы 30.12.2026: `web/src/components/panels/left-bottom/payments-panel.tsx`,
`web/src/components/billing/crypto-topup-modal.tsx` (модалка), `crypto-ui.tsx` (общие
детали). `qrcode.react@4.2.0` уже в `web/package.json` (добавлен 18.11.2026).

`payments-panel.tsx`:
- кнопка **«Пополнить криптой»** в блоке баланса показывается **всегда**, в том числе в
  режиме владельца (`ownerMode`): бэкенд поддерживает пополнение владельца через синтетического
  арендатора, POST не возвращает 400. Под кнопкой подсказка «BTC, USDT (TRON / Ethereum)».
  Это отличается от исходного контракта 18.11 («у владельца кнопки нет») — поведение
  изменилось вместе с owner-режимом бэкенда;
- модалка открывается по кнопке; при 503 показывает текст `detail`;
- сетка тарифов и переименование в «токены» из решения 17.11.2026 в текущем UI **не**
  отражены: в панели осталась секция «Тариф» (оценка), единица в крипто-модалке —
  **«кредиты»**; это вне контракта крипто-приёма.

`CryptoTopupModal`:
- при открытии читает `GET /api/billing/topup/crypto/options` (курс, min/max, срок) и
  `GET /api/billing/topup/crypto` (история, страница 6, «Показать ещё»);
- сумма: быстрые варианты и своя; до оплаты показывает «получишь N кредитов» по курсу с
  сервера (`credits_per_usd`), не считает курс в JS;
- `POST /api/billing/topup/crypto` → методы радиокнопками (`label` + сумма в монете);
  выбранный → адрес, QR из `uri` (fallback — адрес), «Отправляйте только …» (`warning`),
  таймер до `expires_at`;
- поллинг `GET /api/billing/topup/crypto/{id}` каждые 4 с; `credited` → «Зачислено, N
  кредитов» + обновление баланса/панели через `onCredited`; `partial` → «Пришла только часть
  суммы… напиши в поддержку», `expired|invalid|error` → текст и «Начать заново»,
  `refunded` → «Средства вернули, кредиты не начислены»; `stale` — предупреждение;
  `settled_at`/`updated_at` показываются в деталях;
- история: карточки со статусом, суммой, датой, «Зачислено, N кредитов» для `credited`;
  клик открывает счёт; пустая история не рисуется;
- `credits`/`amount_usd` — строки, не парсить во float для арифметики; иконки/классы —
  существующие `PanelShell/Section/Btn/Chips/card/ACCENT`, QR — SVG.

**Статус 30.12.2026:** файлы на месте; `npm run typecheck`/`npm run build` не запускались
(сборка в этой задаче запрещена). Перед выкладкой обязательны `npm ci`/`npm run typecheck`/
`npm run build` и `python scripts/bump_studio_version.py`.

## 11. Тесты (verifier)

`tests/test_crypto_payments.py` (**54** теста) и `tests/test_crypto_webhook.py` (**29**) — на
моках Bitcart (`monkeypatch` на `BitcartClient` / `httpx.MockTransport`), SQLite, без сети;
`test_crypto_webhook.py` поднимает настоящий `create_app()`/`IdentityMiddleware`.
**30.12.2026: 83 passed, 117 warnings** — 120.27 с и повторный прогон 124.82 с (exit 0);
`scripts/e2e_crypto_mock.py` — отдельный сквозной прогон на временной БД (см.
`docs/CRYPTO-TOPUP-AUDIT.md` §1.1). Обязательные кейсы:

1. флаг выключен → 503; включён без конфига → 503; конфиг есть → 200 и тело запроса к Bitcart
   (price/currency/store_id/order_id/notification_url/expiration).
2. сумма ниже min/выше max/мусор → 400; открытых больше лимита → 429.
3. маппинг статусов: pending→new, paid→paid, complete→credited + проводка в леджере на
   `credits_micro` (курс 1.0 и курс 0.01 через monkeypatch `credit_usd_rate`);
4. двойной вебхук / двойной complete → РОВНО одна проводка (CAS);
5. подмена тела: вебхук `complete`, а `get_invoice` отдаёт `pending` → начисления нет;
6. `paid_partial` → `partial`, начисления нет; `paid_over` → начислено по `effective_price`;
7. `expired`/`invalid`/`refunded` → закрыто без начисления; при этом `expired` →
   `complete` (поздняя оплата) обязан начислить, а старый закрытый счёт сверка не трогает;
8. чужой арендатор GET → 404; вебхук с неверным секретом → 404; битый JSON → 400;
9. `sync_pending` подхватывает `paid`→`complete` без вебхука, перепроверяет недавно
   истёкшие и не падает на ошибке Bitcart;
10. инвариант леджера: после N начислений `balance = Σ delta − Σ held`
    (`app/services/credit_ledger.reconcile`), и `ref_table/ref_ids` проставлены;
11. `check_coverage`/`all_isolated()` содержит `crypto_invoices` (тест изоляции не падает).
12. `GET /options` (курс/лимиты/срок), история своих счетов, owner-режим (синтетический
    арендатор), 400 админу без кассы в accounts-режиме; публичный `/api/crypto/webhook/` без
    токена и защищённые соседние пути (S-06).
13. Миграция `0025` идемпотентна и обратима (`test_migration_0025_is_idempotent_and_reversible`);
    отдельного теста миграции `0026` в этом репозитории нет — не считать его существующим.

## 12. Гейты (обязательно, до отчёта)

Python (единственное окружение — `.venv` этого репозитория; 30.12.2026 это Windows):
```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_crypto_payments.py tests\test_crypto_webhook.py -q  # 83 passed
.\.venv\Scripts\python.exe scripts\e2e_crypto_mock.py --run-dir <temp-каталог> --studio-port 8791 --mock-port 8898
.\.venv\Scripts\ruff.exe check app/services/bitcart_client.py app/services/crypto_payments.py app/web/routers/crypto_payments.py
.\.venv\Scripts\mypy.exe app/services/bitcart_client.py app/services/crypto_payments.py app/web/routers/crypto_payments.py --ignore-missing-imports
```
На Linux — `.venv/bin/python` и пути через `/`. Историческая команда из ветки 18.11.2026
(`C:\Users\Admin\Desktop\video-pipeline\.venv\Scripts\python.exe`, `tests/test_crypto_*.py`
+ `test_credit_ledger`/`test_billing_api`/`test_tenant_isolation`) в этом репозитории
заменена: крипто-тестов два файла (`test_crypto_payments.py`, `test_crypto_webhook.py`),
`tests/test_credit_scale_migration.py` в текущем дереве **нет**, `tests/test_tenant_isolation.py`
есть; изоляция `crypto_invoices` дополнительно проверяется тестом внутри
`test_crypto_payments.py`, RLS — `tests/test_rls_postgres.py` на живом Postgres. Полный
набор `test_credit_ledger`/`test_billing_api`/`test_tenant_isolation` в этой работе не
запускался (прогон 30.12.2026 — только 83 крипто-теста + E2E).
Фронт: `cd web && npm run typecheck` (сборку `next build`/выкладку делает Lead; в этой работе
не запускались).

## 13. Требования «как на сервере»

- Никаких блокирующих вызовов в async (httpx async, без `requests`, без `time.sleep`).
- Все внешние вызовы с таймаутом; в БД — короткие транзакции, внешний HTTP не держит транзакцию
  открытой дольше необходимого.
- Секреты не попадают в логи/ответы/`raw`; `raw` чистить от `notification_url` (в нём секрет!).
- Наивный UTC в моделях (как весь репозиторий), ISO-время в ответах с `Z`.
- Миграция идемпотентна (повторный прогон не падает), downgrade безопасен.
- Никаких зависимостей от request-context в вебхуке и фоновой задаче (арендатор и admin-GUC
  ставятся явно).
- При недоступном Bitcart клиент видит понятный текст, а не 500; уже оплаченное не теряется.
- Публичный вебхук через прокси: только `POST /api/crypto/webhook/`; в owner-режиме Host
  разрешается `VP_ALLOWED_HOSTS`/`STUDIO_PUBLIC_URL`, остальной API — 403 `local_only`;
  секрет в пути не попадает в публикуемые логи; порядок — Host/Origin → секрет → Bitcart.
- **30.12.2026 не проверялось:** живой Bitcart/сеть/кошелёк, Postgres/RLS, accounts на
  сервере, реальный Caddy снаружи, сборка фронта, перезапуск/смоук живого сервера.
