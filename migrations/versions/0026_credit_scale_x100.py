"""пересчёт кассы под курс 1 кредит = $0.01 (решение владельца 2026-11-17)

Revision ID: 0026
Revises: 0025
Create Date: 2026-11-18

Курс кредита сменился в сто раз: было `credit_usd_rate=1.0` (1 кредит = $1),
стало `0.01` ($1 = 100 кредитов, `docs/CRYPTO-TOPUP-PLAN.md` §12). Смена курса
без пересчёта данных — это тихая конфискация: у клиента с балансом 100 кредитов
покупательная способность падает в сто раз, потому что те же ролики теперь
стоят 1368 кредитов вместо 13.68.

Поэтому вместе с курсом пересчитываются все хранимые величины в кредитах:

* `credit_accounts.balance_micro` — кэш доступного остатка;
* `credit_entries.delta_micro` — проводки; без них ночная сверка
  `balance = Σ delta − Σ held` перестала бы сходиться;
* `credit_holds.amount_micro` — открытые резервы (их TTL 6 часов, но ждать
  истечения на выкладке — значит оставить окно, в котором инвариант ложен);
* `coupons.amount_micro` и `coupon_redemptions.amount_micro` — номиналы
  купонов и история их применения;
* `crypto_invoices.credits_micro` — уже начисленные счета (открытые всё равно
  пересчитаются при начислении по новому курсу).

**Postgres: RLS выключается на время пересчёта.** Миграция идёт под владельцем
таблиц, а `FORCE ROW LEVEL SECURITY` действует и на владельца: при пустом
`app.tenant_id` политика показывает только системные строки (`tenant_id IS
NULL`), и `UPDATE` затронул бы ноль клиентских записей — молча, без ошибки.
Ровно на этих граблях обожглась 0013 (`_tenant_scoped_unique.py`). Поэтому
ENABLE/FORCE снимаются на время `upgrade` и возвращаются в `finally`.

**Downgrade делет на 100 и потому необратим после новых операций.** Апгрейд
умножает целые точной операцией, а деление после того, как клиент успел
пополнить/списать баланс, даст остаток с точностью до микрокредита. Это
осознанный компромисс: откат ревизии нужен при неудачной выкладке, до первых
операций, и обязан быть выполнимым хотя бы тогда.

Идемпотентно по таблицам: если таблицы или колонки ещё нет (урезанная база,
SQLite с частичной схемой), она пропускается, а не валит выкладку.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Что пересчитывается: таблица → колонка в кредитах.
TARGETS: tuple[tuple[str, str], ...] = (
    ("credit_accounts", "balance_micro"),
    ("credit_entries", "delta_micro"),
    ("credit_holds", "amount_micro"),
    ("coupons", "amount_micro"),
    ("coupon_redemptions", "amount_micro"),
    ("crypto_invoices", "credits_micro"),
)

#: Во сколько раз выросло число кредитов за тот же доллар.
FACTOR = 100


def _existing(bind: sa.engine.Connection, table: str, column: str) -> bool:
    """Есть ли таблица и колонка. Схема может быть неполной: миграция — не повод падать."""
    inspector = sa.inspect(bind)
    if table not in set(inspector.get_table_names()):
        return False
    return column in {item["name"] for item in inspector.get_columns(table)}


def _tables_to_touch(bind: sa.engine.Connection) -> list[str]:
    return [table for table, column in TARGETS if _existing(bind, table, column)]


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables_to_touch(bind)
    if not tables:
        return
    is_postgres = bind.dialect.name == "postgresql"
    if is_postgres:
        # Снять политику, иначе UPDATE клиентских строк не увидит (см. докстроку).
        for table in tables:
            op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    try:
        for table, column in TARGETS:
            if table not in tables:
                continue
            op.execute(f"UPDATE {table} SET {column} = {column} * {FACTOR}")  # noqa: S608
    finally:
        if is_postgres:
            for table in tables:
                op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
                op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    bind = op.get_bind()
    tables = _tables_to_touch(bind)
    if not tables:
        return
    is_postgres = bind.dialect.name == "postgresql"
    if is_postgres:
        for table in tables:
            op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    try:
        for table, column in TARGETS:
            if table not in tables:
                continue
            op.execute(f"UPDATE {table} SET {column} = {column} / {FACTOR}")  # noqa: S608
    finally:
        if is_postgres:
            for table in tables:
                op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
                op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
