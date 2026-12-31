# Пополнение баланса криптой через Bitcart: установка и внедрение

Статус на **30.12.2026**: документ восстановлен в рабочем репозитории и сверен с его
кодом; **83/83** тестов и E2E на моке Bitcart зелёные (см. §12), **живой Bitcart, сервер
и Postgres/RLS не проверялись**, на сервер ничего не выкладывалось. Реальные требования
для приёмки — §8 и §13; аудит и границы — `docs/CRYPTO-TOPUP-AUDIT.md`.
Решение от 2026-11-17: платёжный шлюз — **Bitcart**
(self-hosted, MIT, не кастодиан). Сравнение вариантов — `docs/CRYPTO-TOPUP-PLAN.md` §13.
Цифры и API сверены с документацией Bitcart и исходниками 17.11.2026; при установке
перепроверить по актуальным докам (ссылки — §11).

---

## 1. Что должно получиться

Клиент в панели студии жмёт «Пополнить» → выбирает сумму в долларах (например $10/$25/$50) и
монету → получает адрес + QR + таймер → платит → мы ловим уведомление от Bitcart, **сами**
перепроверяем счёт у Bitcart, начисляем кредиты через `credit_ledger.topup` и показываем новый
баланс.

Ключевое:

- деньги идут **прямо на наш кошелёк** (Bitcart — watch-only: xpub или адрес, приватные ключи
  ему не нужны);
- комиссия самого Bitcart — 0%, комиссию сети платит плательщик;
- KYC/регистрации у внешнего сервиса нет — шлюз наш;
- юр. ответственность за приём крипты без юрлица никуда не девается, шлюз её не снимает.

Ограничения, которые надо принять заранее:

- **Solana в Bitcart нет** (ни SOL, ни USDT-SPL). Нужна — отдельный рельс (Helius), вне этого плана.
- **TON в Bitcart нет.** Как и Solana, это отдельный рельс (Toncenter/свой кошелёк), в этом
  коде не поддерживается. Из запрошенных сетей Bitcart закрывает BTC, USDT-ERC20 (плагин
  ETH payments) и USDT-TRC20; TON потребует второй интеграции — решение владельца 18.11.2026:
  принимаем три сети, TON — отдельной задачей.
- Для **USDT/ETH/TRX из обменников** нужен платный плагин «ETH payments» (см. §2.6). Без него
  checkout просит у плательщика адрес отправителя — обменник так не умеет.
- Курс (решение владельца, повторено 17.11.2026, **выполнено 18.11.2026**): **1 доллар = 100
  кредитов**, в коде `credit_usd_rate=0.01` (дефолт `app/settings.py`, `.env.example`,
  `deploy/studio/env.template`). Начисление идёт через `usd_per_credit()`; балансы и проводки,
  выданные по старому курсу, пересчитаны миграцией `0026_credit_scale_x100` (в исходной
  ветке 18.11.2026 она называлась `0019`). В рабочем репозитории цепочка:
  `0024 → 0025_crypto_invoices → 0026_credit_scale_x100`.

---

## 2. Этап 0 — сервер и установка Bitcart

### 2.1. Что нужно

| Что | Требование |
|---|---|
| VPS | 2 vCPU / 2–4 ГБ RAM / 20–40 ГБ SSD, Ubuntu 22.04/24.04, статический IP. Документация Bitcart: минимум 1 ГБ RAM / 10 ГБ диска — но 4 ГБ спокойнее, и на студийный сервер это не ставить (там 4 ГБ уже заняты студией, Postgres и ffmpeg) |
| Домен | `pay.<домен>` + DNS A-запись на IP сервера |
| Порты | 80 и 443 снаружи |
| DNS | одна доменная схема: магазин на `/`, админка на `/admin`, API на `/api`; HTTPS-сертификат Bitcart получает сам (nginx-https) |

### 2.2. Установка (по докам `bitcart-docker`)

```bash
sudo su -
apt update && apt -y install git
git clone https://github.com/bitcart/bitcart-docker
cd bitcart-docker
export BITCART_HOST=pay.example.com
export BITCART_CRYPTOS=btc,eth,trx,ltc,bch
./setup.sh
```

Пояснения:

- `BITCART_CRYPTOS` — какие монеты поднять; символы смотреть в списке монет в панели
  (btc, bch, ltc, xmr, eth, trx, bnb, polygon…). Каждая монета — отдельный контейнер-демон.
- BTC/BCH/LTC ходят в сеть Electrum/Fulcrum — **свой узел не нужен** (SPV).
- ETH/TRX/BNB/полигон — демону нужен RPC; по умолчанию Bitcart берёт публичные RPC из своего
  seed-сервера, свой задаётся переменной вида `ETH_SERVER=https://…`.
- Обновления — повторный `./setup.sh` из той же папки (данные в docker-томах).

Проверка: `https://pay.example.com/admin` открывается, сертификат валиден, `docker compose ps`
в каталоге деплоя показывает здоровые контейнеры (точная команда зависит от версии setup-скрипта).

### 2.3. Первый вход

Первый зарегистрированный на инстансе пользователь становится **суперюзером**. Пароль — в
хранилище паролей; на `/admin` лучше повесить ограничение по IP или VPN.

### 2.4. Кошельки

Один кошелёк Bitcart = одна валюта (или один токен).

- **BTC / LTC / BCH**: нужен **xpub** (watch-only). Electrum → Wallet → Information → Master
  public key. Приватный ключ в Bitcart не вводим.
- **ETH / TRX / BNB / полигон**: нужен **адрес** кошелька (MetaMask/Trust/Ledger).
- **USDT**: отдельный кошелёк с валютой сети (eth/trx/bnb) плюс поле **contract** — адрес
  контракта USDT в этой сети. Контракты брать из официального сайта Tether (или из списка
  токенов в панели Bitcart), не из чатов.
- Несколько адресов на один токен не нужны; каждый счёт получает свой адрес сам (для BTC-семейства
  из xpub, для ETH-семейства — из пула/через плагин, см. ниже).
- **Минимум для реальной приёмки:** BTC (xpub), USDT TRON (TRC-20), USDT Ethereum (ERC-20);
  ETH — по желанию. Без платного плагина ETH payments (см. §2.6) USDT/ETH/TRX из обменников
  не пройдут: checkout запросит у плательщика адрес отправителя.

### 2.5. Магазин (store) и его настройки

Создать store, привязать кошельки. Затем — настройки checkout (в коде это
`StoreCheckoutSettings`, значения по умолчанию в скобках):

| Настройка | Ставим | Зачем |
|---|---|---|
| `allow_anonymous_invoice_creation` (`true`) | **`false`** | иначе кто угодно создаёт счета на нашем инстансе |
| `email_required` (`true`) | `false` | нам не нужны письма покупателей |
| `expiration` (`15` мин) | `30` мин | время на оплату; таймер показываем в модалке |
| `transaction_speed` (`0`) | `1`–`2` | сколько подтверждений ждать до статуса `complete` (максимум 10; для TRON «твёрдый» блок — 19, см. риски) |
| `underpaid_percentage` (`0`) | `0`–`2` | допуск недоплаты; для крипты с комиссией сети 1–2% разумно |
| `ask_address` (`false`) | `false` | при плагине ETH-payments должен быть выключен |
| `confirmation_timeout` (`1440` мин) | оставить | через сутки «оплачен, но не подтверждён» закрывается |

Дальше:

- взять **store_id** (из URL страницы магазина или ответа API);
- создать **API-токен** (в админке, раздел настроек сервера/токенов; точный путь — по UI, swagger
  на `https://pay.<домен>/api`). Права — только на инвойсы и чтение магазинов, `full_control`
  не давать. Токен идёт в заголовке `Authorization: Bearer <token>`; сырой токен API
  отклоняет с `403 Anonymous invoice creation is disabled`.

### 2.6. Плагин ETH payments (для USDT/ETH/TRX)

Зачем: без плагина ETH-подобные счета требуют от плательщика ввести **свой** адрес
(`sender_address_required`), и оплата из обменника (Binance/Bybit и т.п.) не проходит. Плагин
убирает этот запрос, принимает оплату с любых бирж и сводит токены на основной кошелёк.

Как: Plugins → Purchase → выбрать месяц/год → получить лицензию на e-mail → ввести ключ →
Install → Reload plugins. Внутри настроек:

- **fee-wallet** — отдельный кошелёк с небольшим количеством нативной монеты сети (газ для
  перевода токенов). Его приватный ключ живёт на сервере — держать там минимум средств;
- основной кошелёк остаётся watch-only.

Стоимость (по докам): подписка (месяц/год) **плюс** процент с оборота ETH-платежей свыше
$2000/мес; точные цифры видны в панели при покупке — вписать сюда после покупки.

### 2.7. Проверка до включения реального приёма

Этот пункт относится к этапу 0 (инфраструктура Bitcart); в коде студии 30.12.2026 он не
выполнялся — живой шлюз не проверялся.

1. В админке создать счёт на $1, оплатить USDT-TRC20 со своего кошелька.
2. Убедиться, что статусы идут `pending → paid → confirmed → complete`.
3. Подставить в счёт `notification_url` на временный приёмник (webhook.site) и убедиться, что
   приходит POST с телом `{"id": "<invoice_id>", "status": "<status>"}`.
4. Тестовые сети: `BTC_NETWORK=testnet` (по аналогии для других монет) — прогнать полный цикл
   хотя бы на BTC testnet до продакшена.
5. Проверить, что внешний `https://<домен студии>/api/crypto/webhook/<секрет>` доступен
   Bitcart снаружи и прокси пропускает путь без авторизации (см. §13).

---

## 3. Этап 1 — настройки и модель в студии

Файлы и правки:

Все перечисленные файлы уже есть в рабочем репозитории (30.12.2026); ниже — что именно
в них лежит и что проверено.

1. **`app/settings.py`** — поля (стиль как у остальных, alias'ы в ENV):
   `crypto_topup_enabled` (`CRYPTO_TOPUP_ENABLED`, false по умолчанию),
   `bitcart_url` (`BITCART_URL`), `bitcart_store_id` (`BITCART_STORE_ID`),
   `bitcart_token` (`BITCART_TOKEN`), `crypto_webhook_secret` (`CRYPTO_WEBHOOK_SECRET`),
   `crypto_topup_min_usd` (`CRYPTO_TOPUP_MIN_USD`, 5),
   `crypto_topup_max_usd` (`CRYPTO_TOPUP_MAX_USD`, 500; `0` — без верхней границы),
   `crypto_topup_expiration_min` (`CRYPTO_TOPUP_EXPIRATION_MIN`, 30),
   `crypto_topup_max_open` (`CRYPTO_TOPUP_MAX_OPEN`, 10),
   `crypto_bitcart_timeout_s` (`CRYPTO_BITCART_TIMEOUT_S`, 15),
   `studio_public_url` (`STUDIO_PUBLIC_URL`); `credit_usd_rate` (`CREDIT_USD_RATE`, 0.01).
2. **`.env.example` и `deploy/studio/env.template`** — крипто-блок с комментариями и
   заглушками, без секретов; добавлен 30.12.2026 (до этого его не было).
3. **`app/models.py`** — модель `CryptoInvoice`:
   - `id` (uuid str), `tenant_id`, `provider` (`bitcart`), `external_id` (id инвойса Bitcart;
     NULL-able, т.к. строка заводится до ответа шлюза),
   - `asset`, `network`, `amount_usd_micro`, `credits_micro`, `expected_amount` (Decimal
     строкой), `rate_usd`, `address`, `payment_url`, `methods` (JSON),
   - `status` (наш: `new|paid|credited|expired|invalid|partial|refunded|error`),
     `invoice_status` (сырой из Bitcart), `exception_status` (`paid_partial/paid_over/...`),
   - `tx_hashes` (JSON), `raw` (JSON, без секретов), `credited_entry_id`, `last_error`,
     `created_at/updated_at/expires_at/settled_at`,
   - индексы: UNIQUE(`provider`,`external_id`), (`tenant_id`,`status`), (`status`,`updated_at`).
4. **`app/services/tenant_tables.py`** — `"crypto_invoices"` в `CREDIT_TABLES` (касса);
   `check_coverage`/`all_isolated()` обязаны её видеть (тест
   `test_crypto_invoices_are_in_the_isolation_lists`).
5. **Миграции** — `0025_crypto_invoices.py` (таблица, индексы, UNIQUE, RLS через
   `apply_tenant_isolation_sync` из `app/services/rls_apply.py`) и
   `0026_credit_scale_x100.py` (пересчёт ×100). В рабочем репозитории цепочка
   `0024 → 0025 → 0026`; в исходной ветке 18.11.2026 это были `0018/0019` — см.
   `docs/CRYPTO-TOPUP-AUDIT.md` §2. Миграции 30.12.2026 не менялись.
6. **`app/services/credit_ledger.py`** — `topup()` принимает keyword-аргументы
   `ref_table`, `ref_ids`, `entry_id`: проводка ссылается на инвойс, `credited_entry_id`
   сохраняется; существующие вызовы и инвариант `Σ delta − Σ held` не меняются.
7. Тесты изоляции/`check_coverage` зелёные; E2E на чистой SQLite прошёл всю цепочку
   `0001…0026`.

---

## 4. Этап 2 — сервис и эндпоинты

### 4.1. `app/services/crypto_payments.py`

- **`create_topup(session, tenant_id, amount_usd)`**
  1. Проверки: включено и `bitcart_configured()` (URL + store + token; иначе
     `TopupUnavailable` → 503), сумма парсится и квантуется до центов, min ≤ сумма ≤ max
     (иначе `ValueError` → 400), число открытых счетов арендатора (`new|paid|partial`) меньше
     `CRYPTO_TOPUP_MAX_OPEN` (иначе `TopupLimitReached` → 429).
  2. `INSERT crypto_invoices(status='new')` — сначала наша строка, потом внешний вызов (при
     ошибке Bitcart строка остаётся `error` с `last_error`, деньги не теряются).
  3. `POST {BITCART_URL}/api/invoices`, `Authorization: Bearer <token>`, тело:
     `{"price": amount_usd, "currency": "USD", "store_id": "...", "order_id": "<crypto_invoice.id>",
       "notification_url": f"{PUBLIC_BASE}/api/crypto/webhook/{secret}",
       "redirect_url": f"{PUBLIC_BASE}/home", "expiration": 30}`.
     Если `STUDIO_PUBLIC_URL` пуст, `notification_url`/`redirect_url` не передаются — работает
     только фоновая сверка. `redirect_url` — именно `/home`: страницы `/balance` в студии нет.
  4. Сохранить `external_id`, `expires_at`, `methods=normalize_methods(payments[])`, `raw`
     (scrub `notification_url`), `rate_usd`, `tx_hashes`.
- **`refresh_invoice(session, inv)`** — `GET /api/invoices/{external_id}`, обновить
  `invoice_status/exception_status/expected_amount/rate_usd/tx_hashes/methods/raw`, затем
  `apply_settlement`.
- **`apply_settlement(session, inv)`** — единственное место начисления:
  - `complete` → начислить и закрыть (`credited`);
  - `paid`, `confirmed` (Raw API: `unconfirmed` и т.п.) → промежуточные, ждём;
  - `expired`, `invalid` → закрыть без начисления; `refunded` → закрыть, ручной разбор;
  - `exception_status = paid_partial` → `status='partial'`, **не начислять**, показать клиенту
    «пришло меньше», в админку — ручной разбор/доплата;
  - `paid_over` → начислить по фактической сумме (`effective_price`), разница — в memo.
  - Идемпотентность: условный `UPDATE crypto_invoices SET status='credited', settled_at=...`
    `WHERE id=:id AND status IN ('new','paid','partial','expired')`; начисление делает только
    тот, кто получил строку; `topup(..., ref_table='crypto_invoices', ref_ids=[inv.id],
    entry_id=...)` и `status='credited'` — в одной транзакции.
  - Исключение для поздней оплаты: `expired` → `complete` у шлюза всё равно начисляется
    (`CREDITABLE_STATUSES` включает `expired`); счёт, закрытый по времени, не теряет деньги.
- **`sync_pending(session, limit=25)`** и **`crypto_sync_loop(interval_s=60)`** — обязательный
  второй путь: IPN у Bitcart **не имеет подписи и не ретраится**, потерянное уведомление иначе
  = не начисленные кредиты. Сверка раз в 60 с берёт: открытые счета старше 20 с; открытые с
  `expires_at` старше 6 ч (закрыть); `expired` в пределах 24 ч после истечения — раз в 2 ч
  (поздняя оплата). `allow_all_tenants(session)` поднимает системный проход; ошибка одного
  счёта не валит пачку. Цикл стартует в lifespan при `CRYPTO_TOPUP_ENABLED=true`.

### 4.2. `app/web/routers/crypto_payments.py`

Роутер подключён в `app/web/api.py` с префиксом `/api`; фоновая задача —
`_start_crypto_sync()` в lifespan. Актуальные ручки:

- `POST /api/billing/topup/crypto` — создать счёт; тело `{"amount_usd": "10.00"}` (строка или
  число). Сначала `_ensure_available()` (503, если фича выключена или не настроена — до
  проверки личности), затем `_require_tenant()`:
  - в режиме владельца (`STUDIO_SESSION_SECRET` пуст) возвращается синтетический арендатор
    `00000000-0000-0000-0000-000000000001` — пополнение работает;
  - в режиме учётных записей без тенанта (админ/владелец) — 400; участник берёт свой tenant.
  Ответ: `{"invoice": {"id","status","amount_usd","credits","expires_at","methods","warning"}}`.
  `methods` — `[{asset, network, label, amount, address, uri, required_confirmations,
  sender_address_required}]`; QR рисуется на фронте из `uri`/адреса.
  `asset` берётся из `symbol` ответа Bitcart (`USDT`), а не из `currency` (`trx`/`bnb`),
  иначе модалка показывала нативную монету; `sender_address_required` читается из
  `wallet.sender_address_required`. **TRON-токену URI не отдаётся:** демон Bitcart для
  TRC-20 всегда возвращает `tron:<адрес>` без контракта и суммы — такой QR перевёл бы
  TRX, поэтому для `asset != trx` поле `uri` пустое, а модалка показывает адрес, сумму
  и отдельное предупреждение «выбери USDT (TRC-20), а не TRX». BSC-токен сохраняет
  EIP-681 (`ethereum:<USDT>@56/transfer?...`).
  Ошибки: 400 (сумма/лимиты), 429 (слишком много открытых), 503 (выключено/не настроено/шлюз
  недоступен).
- `GET /api/billing/topup/crypto/options` — курс и правила для модалки:
  `{min_usd,max_usd,credits_per_usd,expiration_min}`; 503 при выключенной фиче/неконфиге.
  Курс приходит с сервера (`usd_per_credit`), в JS не дублируется.
- `GET /api/billing/topup/crypto?limit=10` — история своих счетов (до 50): `{"invoices":[...]}`;
  элемент — как `invoice` плюс `created_at`, `settled_at`, `credited_credits` (`null` для
  не-`credited`), `asset`, `network`. Чужие счета не попадают.
- `GET /api/billing/topup/crypto/{invoice_id}` — свой счёт (чужой/битый id → 404). Если счёт
  открыт и запись старше 30 с (`_REFRESH_AFTER`), обновляет у Bitcart; ошибка шлюза не валит
  ответ — `stale: true` и последнее известное. Ответ: `{"invoice": {... + "credited_credits",
  "settled_at", "stale", "updated_at"}}`.
- `POST /api/crypto/webhook/{secret}` — вебхук Bitcart **без токена**: публичный префикс
  `/api/crypto/webhook/` добавлен в `PUBLIC_PREFIXES` (`app/web/identity.py`, S-06; не путать с
  `/api/crypto/webhook` без слэша — он защищён). Тело `{"id": "...", "status": "..."}`:
  - неверный/пустой секрет → 404 (существование ручки не подтверждается);
  - битый JSON/не объект → 400; тело без `id` → 200 `{"ok": true}` без эффекта;
  - секрет сверяется через `hmac.compare_digest`; статус из тела **не используется**:
    счёт ищется по `external_id` под `allow_all_tenants(session)`, затем `refresh_invoice` →
    `apply_settlement`; неизвестный id → 200 без эффекта;
  - ошибка Bitcart/обработки логируется, ответ всё равно 200 `{"ok": true}` (IPN не ретраится,
    500 только шумит); секрет пути и тело целиком не логируются.
  - Ограничение: сам путь `/api/crypto/webhook/*` в access-логе прокси содержит секрет — логи
    не публиковать (см. §10).

> Историческая деталь: до 30.12.2026 `identity.py` требовал токен на вебхук (дефект S-06) —
> 9 вебхук-тестов падали 401. Исправление сделал `security-perimeter`; крипто-поток
> `identity.py` не правил. См. `docs/CRYPTO-TOPUP-AUDIT.md` §3.

### 4.3. Что не делаем

- не доверяем сумме из запроса на создание — сумма живёт в нашем инвойсе;
- не начисляем на `paid` (только `complete` после подтверждений);
- не заводим второй леджер;
- не выдаём бесконечный лимит на инвойсы (спам = засорение адресов и ресурсов).

---

## 5. Этап 3 — фронт

Компоненты уже в рабочем репозитории: кнопка — в
`web/src/components/panels/left-bottom/payments-panel.tsx` («Пополнить криптой», показывается
и в режиме владельца — бэкенд это поддерживает), модалка —
`web/src/components/billing/crypto-topup-modal.tsx`, общие детали — `crypto-ui.tsx`.
`qrcode.react@4.2.0` уже в `web/package.json`.

Что делает модалка:

1. `GET /api/billing/topup/crypto/options` → курс, min/max, срок; сумма: быстрые варианты и
   своя, сразу показывается «получишь N кредитов» (курс с сервера, не из JS);
2. выбор метода из `methods` (фактически BTC / USDT-TRON / USDT-Ethereum — что вернул шлюз);
3. адрес, QR из `uri`/адреса, точная сумма в крипте, таймер до `expires_at`, предупреждение
   «отправляйте только…»;
4. поллинг `GET /api/billing/topup/crypto/{id}` каждые 4 с; при `credited` — «Зачислено,
   N кредитов» и обновление баланса; при `stale` — предупреждение, что данные могли устареть;
5. `partial` / `expired` / `invalid` / `error` / `refunded` — понятный текст и действия;
6. «Прошлые пополнения» из `GET /api/billing/topup/crypto`: статусы, сумма, дата, «показать
   ещё»; клик открывает счёт; истёкшие и недоплаченные не исчезают.

**Статус 30.12.2026:** UI-файлы на месте, но `npm run typecheck`/`npm run build` в этой
работе не запускались; перед выкладкой их нужно прогнать и собрать `web/out`. Сборка
`next build`/`bump_studio_version.py` — на этапе выкладки, с разрешения владельца сервера.

---

## 6. Этап 4 — тесты

В рабочем репозитории — два файла: `tests/test_crypto_payments.py` (**54 теста**) и
`tests/test_crypto_webhook.py` (**29 тестов**); вместе **83 passed** (30.12.2026: 120.27 с,
повторный прогон после правок — 124.82 с, оба exit 0). Bitcart подменяется моком
(`monkeypatch`/`httpx.MockTransport`), сеть не нужна; `test_crypto_webhook.py` поднимает
настоящий `create_app()` и `IdentityMiddleware`.

Покрыто:

- создание: тело запроса к Bitcart правильное (price/currency/store_id/order_id/notification_url);
- min/max, выключенный тумблер, чужой тенант (404);
- маппинг статусов: pending/paid/confirmed/complete/expired/invalid/refunded;
- **двойной вебхук** → одно начисление (CAS);
- **подмена тела**: пришло `complete`, а у Bitcart `pending` → отказ и алерт;
- недоплата (`paid_partial`) → не начислено, статус partial;
- переплата → начислено по факту;
- вебхук с неверным секретом → 404; битый JSON → 400; публичный путь вебхука (S-06);
- поздняя оплата `expired → credited`; фоновая сверка не трогает старое закрытое;
- история/options/режим владельца; миграция `0025` идемпотентна и обратима;
- новая таблица в списке изоляции (`check_coverage`/`all_isolated`);
- инвариант леджера `Σ delta − Σ held` после серии начислений.

**Чего в тестах нет:** отдельного теста миграции ×100 (`0026`) и теста RLS на живом
Postgres (`tests/test_rls_postgres.py` — только при поднятом `vp-pg`, по умолчанию skip);
`npm run typecheck`/`npm run build` в этой работе не запускались.

Прогон 30.12.2026:

```powershell
# 83 passed, 117 warnings in 120.27s
.\.venv\Scripts\python.exe -m pytest tests\test_crypto_payments.py tests\test_crypto_webhook.py -q

# E2E на моке: временная SQLite/порты 8791+8898; $5 → 500 кредитов, одна проводка,
# история, дубли/чужой секрет. Живой сервер :8765 и mock :8899 не трогаются.
.\.venv\Scripts\python.exe scripts\e2e_crypto_mock.py `
  --run-dir "C:\Users\Love Space\Documents\deepseek-harness\default-workspace\via-analysis\_crypto-e2e\run2" `
  --studio-port 8791 --mock-port 8898
```

Плюс живой прогон на testnet реального Bitcart: инвойс → оплата → `complete` → кредиты на
балансе (не выполнялся; см. §13).

---

## 7. Этап 5 — эксплуатация

- **Бэкапы**: docker-тома Bitcart (встроенный backup в админке) + наша БД; xpub/адреса — в
  хранилище секретов.
- **Мониторинг**: healthcheck Bitcart; алерты «0 вебхуков за сутки», «счёт висит > 30 мин»,
  «ошибки API Bitcart», «расхождение леджера». Сверка — `sync_pending`/`crypto_sync_loop`
  раз в 60 с; счёт, по которому не дошёл IPN, добирается ею (до 24 ч для поздней оплаты).
- **Безопасность**: HTTPS; `/admin` — по IP/VPN; токен только на инвойсы; вебхук — секретный
  путь (публичный префикс `/api/crypto/webhook/`); **access-лог прокси пишет секрет пути
  целиком** — логи не публиковать, при утечке сменить `CRYPTO_WEBHOOK_SECRET`; в логи студии
  не писать адреса плательщиков (решение владельца — аудит vs приватность).
- **Выводы**: свип на холодный кошелёк раз в N дней; на fee-wallet (плагин) — минимум газа;
  USDT-контракты в белом списке.
- **Ручной разбор**: недоплата/переплата/`refunded` — сначала страница в админке студии, до неё —
  SQL по `crypto_invoices`.

---

## 8. Что нужно от владельца для реальной приёмки

Код и мок готовы; ниже — то, без чего реальные деньги не принимаются. Проверено на моке:
формат счёта/методов, начисление, CAS, история, публичный вебхук, секреты; **не проверено**:
живой Bitcart, кошельки, сеть, Postgres/RLS, accounts-режим на сервере.

1. **Инфраструктура Bitcart:** HTTPS-инстанс (отдельный домен `pay.<домен>`, DNS A-запись,
   2–4 ГБ VPS — не на студийном сервере), доступ к `/admin` по IP/VPN, тестовый прогон на
   testnet.
2. **Магазин и API:** `BITCART_URL=https://…`, непустой `BITCART_STORE_ID`, `BITCART_TOKEN`
   с минимальными правами (инвойсы + чтение магазина); `allow_anonymous_invoice_creation=false`;
   `email_required=false`, срок 30 мин, `transaction_speed=1–2`, `ask_address=false`.
3. **Кошельки и сети:** BTC — xpub (watch-only); USDT TRON — адрес/контракт USDT-TRC20;
   USDT Ethereum — адрес/контракт USDT-ERC20; ETH — по желанию; куда свипать. **Плагин ETH
   payments (платный)** — обязателен для оплат USDT/ETH/TRX из обменников; его fee-wallet
   хранит ключ на сервере (минимум газа). TON/Solana Bitcart не принимает.
4. **Публичный HTTPS студии:** `STUDIO_PUBLIC_URL=https://<домен студии>` (не localhost),
   прокси пропускает `POST /api/crypto/webhook/<секрет>` без токена; Bitcart имеет сетевой
   доступ к этому URL. Без публичного HTTPS вебхук не дойдёт — останется только сверка.
   **В owner-режиме** (как локальный E2E) `SecurityGuardMiddleware` выпускает через прокси
   только `POST /api/crypto/webhook/`; чтобы публичный Host был принят, нужно
   `VP_ALLOWED_HOSTS=<домен>` **или** `STUDIO_PUBLIC_URL=https://<домен>` (из него берутся
   разрешённые Host/Origin). Остальной `/api/*` через тот же прокси — 403 `local_only`, UI
   остаётся локальным; детали и пример Caddy — `docs/SECURITY-PERIMETER.md` §4. В
   accounts-режиме вебхук публичен по префиксу, остальные `/api/crypto/*` требуют личность.
5. **Секрет вебхука:** `CRYPTO_WEBHOOK_SECRET` — длинная случайная строка; не в git и не в
   публичных логах (секрет в пути виден в access-логах прокси).
6. **Режим работы:** владелец (`STUDIO_SESSION_SECRET` пуст, SQLite допустима, синтетический
   арендатор) или учётные записи (`STUDIO_SESSION_SECRET` ≥32 байт, Postgres/RLS,
   `seed_admin`, участники и их кассы; админ не тарифицируется и пополнение ему недоступно).
7. **Лимиты/операции:** min/max (по умолчанию $5–$500, `0` — без верхнего предела), срок
   счёта 30 мин, `max_open=10`; политика недоплаты (сейчас `partial` без автоначисления),
   переплаты (по факту), возвратов (вручную из кошелька) и вывода средств.
8. **Курс:** 1 доллар = 100 кредитов ($10 = 1000) уже действует: `CREDIT_USD_RATE=0.01`,
   миграция `0026_credit_scale_x100` в цепочке. Менять курс — только вместе с миграцией шкалы;
   `docs/CRYPTO-TOPUP-PLAN.md` §12 — история решения.
9. **Выкладка и первый платёж:** `alembic upgrade head`, сборка фронта, перезапуск студии
   (с разрешения владельца сервера), первый реальный $5 под наблюдением с проверкой
   `credited`, 500 кредитов, одной проводки и истории; мониторинг/бэкапы/логи без публикации
   секретов.

---

## 9. Оценка и порядок работ

| Этап | Что | Оценка |
|---|---|---|
| 0 | Сервер, Bitcart, кошельки, магазин, плагин, проверка $1 | 2–4 часа (+DNS/сертификат) |
| 1 | Модель, миграция, RLS, настройки, `topup(ref_*)` | 0,5–1 день |
| 2 | Сервис, эндпоинты, фоновая сверка, вебхук | 1,5–2 дня |
| 3 | Модалка пополнения на фронте | 0,5–1 день |
| 4 | Тесты + прогон на testnet | 1 день |
| 5 | Мониторинг, бэкапы, приёмка | 0,5 дня |

Итого ~4–6 рабочих дней (оценка 18.11.2026). Порядок безопасный: этапы 1–2 пишутся и
тестируются **без** живого Bitcart (моки), этап 0 можно вести параллельно.

**Факт 30.12.2026:** этапы 1–4 в рабочем репозитории выполнены (код, тесты 83/83, E2E на
моке); этап 0 (реальный Bitcart/кошельки), этап 5 (мониторинг/бэкапы/приёмка) и выкладка —
впереди. Ветка `feature/crypto-topup` из истории 18.11.2026 в этом репозитории отсутствует
(репозиторий без `.git`); изменения уже лежат в рабочем дереве.

---

## 10. Риски и грабли (по исходникам Bitcart)

| Риск | Деталь | Мера |
|---|---|---|
| Вебхук без подписи | `IPNSender` шлёт POST `{"id","status"}` без HMAC; ретраев нет | секретный путь + перезапрос инвойса у Bitcart + фоновая сверка |
| Потерянное уведомление | ошибка доставки только логируется | обязательный `sync_pending`/`crypto_sync_loop` + мониторинг «0 вебхуков» |
| Вебхук закрыт токеном (S-06) | `IdentityMiddleware` требовал токен на публичный путь → 401 и потерянные IPN | публичный префикс `/api/crypto/webhook/` в `PUBLIC_PREFIXES`; проверено 83/83 (исправление `security-perimeter` 30.12.2026) |
| Мок — не сеть | `scripts/mock_bitcart.py` подтверждает только на GET и игнорирует auth/store/кошельки | живой Bitcart и testnet — отдельная приёмка; мок не доказывает совместимость |
| Postgres/RLS | тесты шли на SQLite; RLS-политик там нет | `tests/test_rls_postgres.py` на живом Postgres обязателен до сервера; отдельного теста `0026` нет |
| Accounts-режим | E2E — только режим владельца; у админа кассы нет | для сервера: `STUDIO_SESSION_SECRET`, Postgres, `seed_admin`, кассы участников |
| Анонимные инвойсы | `allow_anonymous_invoice_creation` по умолчанию `true` | выключить в магазине |
| Двойное начисление | вебхук может прийти дважды | CAS по статусу + UNIQUE(`provider`,`external_id`) |
| Плагин привязан к машине | переезд сервера = переактивация (несколько часов) | не планировать переезд в день релиза |
| fee-wallet с ключом на сервере | компрометация сервера = деньги на нём | минимум газа, отдельный кошелёк, не основной |
| Подтверждения TRON | `transaction_speed` ≤ 10, «твёрдый» блок — 19 | суммы мелкие: 1–2 подтверждения, крупные — ручная проверка |
| Аптайм нашего домена | без него вебхуки не доходят | фоновая сверка закрывает разрыв |
| Секрет в URL вебхука | access-лог веб-сервера пишет путь целиком, вместе с секретом | логи не публиковать и не отдавать в чаты поддержки; при утечке — сменить `CRYPTO_WEBHOOK_SECRET` (старые счета досверит фоновая сверка) |
| Solana | в Bitcart нет | отдельный рельс при необходимости (Helius), не в этом плане |

---

## 11. Источники (сверено 17.11.2026; при установке перепроверить по актуальным докам)

- Установка: <https://raw.githubusercontent.com/bitcart/bitcart-docker/master/README.md>,
  <https://docs.bitcart.ai/deployment/docker>
- Требования-железо: <https://docs.bitcart.ai/deployment/hardware>
- Монеты: <https://bitcart.ai/coins>
- Кошельки/магазин/счёт: <https://docs.bitcart.ai/your-first-invoice>
- Интеграция (Merchants API, `notification_url`): <https://docs.bitcart.ai/integrations/custom-integration>
- Плагин ETH payments (и его цена/условия): <https://docs.bitcart.ai/guides/eth-payments-plugin>
- Публичные ноды/RPC по умолчанию: <https://docs.bitcart.ai/guides/default-nodes-your-own-node>
- Статусы и confirmations: <https://docs.bitcart.ai/guides/transaction-speed>
- Код: `api/services/ipn_sender.py`, `api/invoices.py`, `api/schemas/stores.py`,
  `api/schemas/invoices.py`, `api/services/crud/invoices.py` (github.com/bitcart/bitcart)

---

## 12. Что уже написано и проверено (30.12.2026)

Приём платежей готов в рабочем репозитории и проверен без живого Bitcart (шлюз подменён
моком):

- `app/services/bitcart_client.py` — HTTP-клиент: создать счёт, прочитать счёт, таймаут,
  токен в `Authorization` без `Bearer`, без ретраев на создание.
- `app/services/crypto_payments.py` — создание счёта, разбор способов оплаты, сверка статуса,
  начисление через леджер ровно один раз, фоновая сверка `sync_pending` и цикл
  `crypto_sync_loop`; режим владельца (синтетический арендатор).
- `app/web/routers/crypto_payments.py` — `POST /api/billing/topup/crypto`,
  `GET /api/billing/topup/crypto/options`, `GET /api/billing/topup/crypto` (история),
  `GET /api/billing/topup/crypto/{id}`, `POST /api/crypto/webhook/{secret}`.
- `app/models.py` — `CryptoInvoice`; `migrations/versions/0025_crypto_invoices.py` — таблица,
  индексы и RLS; `0026_credit_scale_x100.py` — курс ×100; `app/services/tenant_tables.py` —
  таблица в `CREDIT_TABLES`; `app/services/rls_apply.py` — есть.
- `app/services/credit_ledger.py` — `topup(..., ref_table, ref_ids, entry_id)`: в истории
  баланса видно, из какого счёта пришли кредиты.
- `app/web/identity.py` и `app/web/api.py` — вебхук публичный по префиксу
  `/api/crypto/webhook/` (S-06, исправлено `security-perimeter` 30.12.2026), роутер подключён,
  фоновая сверка поднимается в lifespan при включённом флаге.
- Фронт: кнопка «Пополнить криптой» в
  `web/src/components/panels/left-bottom/payments-panel.tsx` и модалка
  `web/src/components/billing/crypto-topup-modal.tsx` (`crypto-ui.tsx`): сумма с курсом до
  оплаты → способ → адрес/QR (`qrcode.react@4.2.0`) /таймер → статус; история прошлых
  пополнений; поллинг раз в 4 с.
- `.env.example` и `deploy/studio/env.template`: крипто-блок (`CRYPTO_TOPUP_ENABLED`,
  `STUDIO_PUBLIC_URL`, `BITCART_URL`, `BITCART_STORE_ID`, `BITCART_TOKEN`,
  `CRYPTO_WEBHOOK_SECRET`, `CRYPTO_TOPUP_MIN_USD`, `CRYPTO_TOPUP_MAX_USD`,
  `CRYPTO_TOPUP_EXPIRATION_MIN`, `CRYPTO_TOPUP_MAX_OPEN`, `CRYPTO_BITCART_TIMEOUT_S`,
  `CREDIT_USD_RATE`) с пояснениями и без секретов. В живом `.env` крипто-переменные уже
  настроены на мок (`BITCART_URL=http://127.0.0.1:8899`, режим владельца); не менялись.
- `scripts/mock_bitcart.py` — мок шлюза (порт 8899, `MOCK_AUTO_CONFIRM_SECONDS`, вебхук с
  безопасным логом); `scripts/e2e_crypto_mock.py` — E2E на временной БД.

Проверено 30.12.2026:

- `tests/test_crypto_payments.py` + `tests/test_crypto_webhook.py`: **83 passed**
  (54 + 29), 117 warnings, 120.27 с; повторный прогон после всех правок — **83 passed**,
  124.82 с (exit 0); предупреждения — deprecation pytest-asyncio и `datetime.utcnow()` в
  `app/models.py`.
- E2E на моке (два прогона на временной SQLite, без живого `.env`/`data/`):
  - `run1` (30.12.2026, temp mock 8899): $5 → 500 кредитов за 31.31 с, `credited`, одна
    проводка и один счёт, баланс `500_000_000`, история, автовебхук 200 + два ручных дубля
    200/200, чужой секрет 404;
  - `run2` (30.12.2026, temp mock **8898**, temp студия 8791): $5 → 500 кредитов за **30.74 с**
    (16 поллов), счёт `4442982e-92ad-45ad-a6b5-f78ba6ecf543`, `credited`, ровно одна
    `topup`-проводка (`entry_delta=500_000_000`), баланс `500_000_000`, `tx_hash`,
    история `count=1`/`credited_credits="500"`, автовебхук 200, дубли 200/200, чужой секрет
    404, состояние после дублей не изменилось, `secret_leaks=[]`.
  Секреты не утекли в `result.json`/логи; доказательства — `_crypto-e2e\run1` и `_crypto-e2e\run2`
  (см. `docs/CRYPTO-TOPUP-AUDIT.md` §1.1). Живые порт 8765/mock 8899 и `data/state.db` не
  затрагивались.
- Миграции на чистой временной SQLite: `0001…0026` без ошибок (в `studio.log` обоих
  прогонов видны `Running upgrade 0024 -> 0025` и `0025 -> 0026`).

**История 18.11.2026 (ветка `feature/crypto-topup`).** Тогда: 71/71 проверок сквозного
прогона на настоящем `create_app()` и фейковом Bitcart, 12 проверок миграции
(upgrade → повтор → downgrade → upgrade). Найдены и исправлены: `redirect_url` вёл на
несуществующую `/balance`; оплата после истечения счёта не начислялась; сверка вечно
дёргала закрытые счета с протухшим `expires_at`. Также в ветке: `rls_apply.py`,
`credit_usd_rate=0.01`, `0019_credit_scale_x100`, `options`/история, модалка с курсом и
прошлыми пополнениями (`D1–D7` в `docs/CRYPTO-TOPUP-AUDIT.md` §2). В рабочем репозитории
эти миграции — `0025/0026`; код 30.12.2026 сверен с документами заново, отдельный тест
`0026` отсутствует (см. аудит).

Почему включать не страшно:

- флаг `CRYPTO_TOPUP_ENABLED=false` по умолчанию: ручки отвечают 503, фоновая задача не
  стартует, кнопка показывает отказ;
- кредиты начисляются одной транзакцией с проводкой и условным `UPDATE`, поэтому двойной
  вебхук или одновременная сверка не начислят дважды;
- телу вебхука не верим: статус всегда перезапрашивается у Bitcart (у IPN нет подписи);
- если уведомление не дошло, сверка раз в минуту добирает оплату;
- секрет вебхука и токен Bitcart не попадают в ответы, логи и сохранённый ответ шлюза
  (кроме access-лога прокси: секрет в пути — логи не публиковать).

Не сделано намеренно/не проверено: выплаты и возвраты (возврат — вручную из кошелька,
студия фиксирует статус), смена глобального курса, живой Bitcart/кошелёк, Postgres/RLS,
accounts-режим на сервере, сборка фронта, выкладка на сервер.

---

## 13. Включение на сервере (чек-лист)

Порядок — только с разрешения владельца сервера; в этой работе живой сервер не
перезапускался, живая БД и `.env` не менялись. Перед выкладкой — §7–§8.

0. **Проверки до сервера:** `.venv\Scripts\python.exe -m pytest
   tests/test_crypto_payments.py tests/test_crypto_webhook.py -q` → 84/84; E2E на моке
   (`scripts/e2e_crypto_mock.py`, см. §6); на живом Postgres — `tests/test_rls_postgres.py`;
   `ruff`/`mypy` по крипто-файлам.
1. **Миграции:** `alembic upgrade head`. В цепочке `0024 → 0025_crypto_invoices` (таблица,
   индексы, RLS) `→ 0026_credit_scale_x100` (пересчёт балансов/проводок/холдов/купонов и
   закрытых счетов под курс 1 кредит = $0.01). Без `0026` при `CREDIT_USD_RATE=0.01` клиенты
   с прежним балансом потеряют 99% покупательной способности; откат `0026` после новых
   операций неточен.
2. **Bitcart:** поднять по §2; в магазине выключить анонимные счета, срок 30 минут,
   `transaction_speed` 1–2 (для TRON «твёрдый» блок 19 — больше не даст), `ask_address=false`;
   кошельки BTC + USDT-TRC20 + USDT-ERC20; плагин ETH payments для оплат из обменников.
   TON/Solana Bitcart не поддерживает. Проверить IPN на временный приёмник и testnet.
3. **Env студии:** `CRYPTO_TOPUP_ENABLED=true`, `BITCART_URL=https://…`,
   `BITCART_STORE_ID`, `BITCART_TOKEN`, `CRYPTO_WEBHOOK_SECRET`,
   `STUDIO_PUBLIC_URL=https://<домен студии>`, `CREDIT_USD_RATE=0.01`, лимиты/срок.
   Секрет: `python -c "import secrets; print(secrets.token_urlsafe(32))"` (на Linux —
   `python3`). Секреты — только в `env`/`.env`, не в git.
4. **Публичный вебхук:** `https://<домен>/api/crypto/webhook/<секрет>` должен доходить до
   приложения без токена; Caddy уже проксирует `/api/*`, при своём прокси — пропустить
   `/api/crypto/webhook/`, не буферизовать и не закрывать авторизацией; проверить снаружи
   (Bitcart ходит снаружи, localhost не подходит). Access-логи с секретом не публиковать.
   **Owner-режим через прокси:** разрешить публичный Host через
   `VP_ALLOWED_HOSTS=<домен>` или `STUDIO_PUBLIC_URL`; guard пропускает только
   `POST /api/crypto/webhook/`, остальной API за прокси — 403 `local_only`; для публичного
   UI нужен accounts-режим + TLS (`docs/SECURITY-PERIMETER.md` §4). Порядок проверки:
   Host/Origin → секрет пути → перезапрос счёта у Bitcart.
5. **Режим:** владелец — `STUDIO_SESSION_SECRET` пуст, SQLite допустима (как E2E); учётные
   записи — `STUDIO_SESSION_SECRET` ≥32 байт, Postgres/RLS, `python -m app.seed_admin`,
   участники с кассами. Админ не тарифицируется, POST пополнения для него → 400.
6. **Фронт:** в `web/` `npm ci` (нужен `qrcode.react`), `npm run typecheck`, `npm run build`;
   перед выкладкой — `python scripts/bump_studio_version.py`; перезапуск студии. Без сборки
   в интерфейсе останется старый `web/out` без модалки/QR.
7. **Смоук:** «Пополнить криптой» → $5 → адрес → оплата. Статус должен смениться на
   «Зачислено» в течение минуты (вебхук сразу, сверка — до 60 секунд).
8. **Сверить цифры:** при курсе 1 $ = 100 кредитов за $5 придёт 500 (модалка показывает
   «получишь 500 кредитов» до оплаты — курс из `/api/billing/topup/crypto/options`); в БД
   ровно одна проводка `topup` с `ref_table="crypto_invoices"` и один счёт; баланс +500; в
   истории — счёт.
9. **Пустой `CRYPTO_WEBHOOK_SECRET`** не ошибка: вебхук отвечает 404, работает только
   сверка (медленнее). Пустой `STUDIO_PUBLIC_URL` — тоже только сверка (вебхук и redirect
   не передаются).
10. **Возврат клиента:** после оплаты Bitcart вернёт на `/home` (страницы `/balance` в
    студии нет — исправлено 18.11.2026).
11. **Поздняя оплата:** если платёж подтвердился позже срока счёта, кредиты всё равно
    начислятся: `expired → credited`, сверка перепроверяет недавно истёкшие счета в течение
    24 ч (раз в 2 ч).
12. **Наблюдение после включения:** `crypto: счёт … открыт` / `оплачен` в логе;
    `/api/health` зелёный; сверка раз в минуту без ошибок; алерты «0 вебхуков», «счёт висит»,
    «ошибки API», «расхождение леджера». Откат — выключить `CRYPTO_TOPUP_ENABLED` (ручки 503,
    сверка не стартует, история видна); откат миграций — только до первых операций.
