"""Одинаковые id в `media_calls` и `llm_calls` не должны путать списание.

До типизированных ссылок (`{"table", "id"}`) id 1 из LLM-вызова мог
«найтись» в media_calls (или наоборот), и в списание попадала чужая строка.
Проверяем: новый формат ищет факт только в указанной таблице, старые голые id
с подсказкой `ref_table` — тоже, а без подсказки остаётся прежнее поведение
(сумма по обеим таблицам) ради обратной совместимости.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import CreditEntry, LlmCall, MediaCall
from app.services import cost_recount as cr
from app.services import credit_ledger as cl
from app.services.create_billing import charge_hold_by_fact
from app.services.credits import price_micro
from app.services.step_billing import _Mark, _spent, _spent_since


def _tenant() -> str:
    return str(uuid.uuid4())


async def _colliding_rows() -> str:
    """По строке в каждой таблице с одним и тем же id=1 и разной ценой."""
    tenant = _tenant()
    async with session_scope() as s:
        s.add(
            MediaCall(
                id=1,
                tenant_id=tenant,
                project_id=3,
                provider="kie",
                kind="image",
                model="flux",
                units=1.0,
                cost_usd=0.10,
                result="ok",
            )
        )
        s.add(
            LlmCall(
                id=1,
                tenant_id=tenant,
                project_id=4,
                node_key="logic",
                logical_call_id="l1",
                model="llm-x",
                total_tokens=100,
                cost_usd=0.002,
                result="ok",
            )
        )
        await s.commit()
    return tenant


@pytest.mark.asyncio
async def test_facts_for_rows_typed_refs_do_not_cross_tables() -> None:
    await _colliding_rows()
    media = cr.media_ref(1)
    llm = cr.llm_ref(1)

    async with session_scope() as s:
        only_media = await cr.facts_for_rows(s, [media])
        only_llm = await cr.facts_for_rows(s, [llm])
        both = await cr.facts_for_rows(s, [media, llm])
        # Старый формат с точной подсказкой тоже не путает таблицы.
        bare_media = await cr.facts_for_rows(s, [1], ref_table="media_calls")
        bare_llm = await cr.facts_for_rows(s, [1], ref_table="llm_calls")
        # Без подсказки — прежнее поведение: оба факта с этим id.
        bare_legacy = await cr.facts_for_rows(s, [1])
        missing = await cr.facts_for_rows(s, [cr.media_ref(999), cr.llm_ref(999)])

    assert only_media.calls == 1 and only_media.cost_usd == pytest.approx(0.10)
    assert only_media.ref_ids == [{"table": "media_calls", "id": 1}]
    assert only_llm.calls == 1 and only_llm.cost_usd == pytest.approx(0.002)
    assert only_llm.ref_ids == [{"table": "llm_calls", "id": 1}]
    assert both.calls == 2 and both.cost_usd == pytest.approx(0.102)
    assert bare_media.calls == 1 and bare_media.cost_usd == pytest.approx(0.10)
    assert bare_llm.calls == 1 and bare_llm.cost_usd == pytest.approx(0.002)
    assert bare_legacy.calls == 2 and bare_legacy.cost_usd == pytest.approx(0.102)
    assert missing.calls == 0 and missing.cost_usd == 0.0


@pytest.mark.asyncio
async def test_spent_since_typed_refs_and_backward_compat() -> None:
    tenant = await _colliding_rows()
    async with session_scope() as s:
        mark = _Mark(llm_id=0, media_id=0, at=datetime(2020, 1, 1))
        typed_total, typed_refs = await _spent_since(s, 3, mark, typed=True)
        bare_total, bare_refs = await _spent_since(s, 3, mark)

    # Проект 3 — только media_calls id=1; LLM-строка с тем же id живёт в проекте 4.
    assert typed_total == pytest.approx(0.10)
    assert typed_refs == [{"table": "media_calls", "id": 1}]
    assert bare_total == pytest.approx(0.10)
    assert bare_refs == [1]


@pytest.mark.asyncio
async def test_spent_capture_builds_typed_refs_and_charge_keeps_them() -> None:
    tenant = await _colliding_rows()
    async with session_scope() as s:
        await cl.topup(s, tenant, 10_000_000_000, memo="тест")
        hold = await cl.open_hold(
            s, tenant, project_id=3, step_code="kie_image", amount_micro=price_micro(0.5)
        )
        hold_id = hold.id

    # Сборщики шага отдали и медиа-id, и LLM-id — оба с номером 1.
    total, refs = await _spent(3, _Mark(0, 0, datetime(2020, 1, 1)), [1], [1])
    assert total == pytest.approx(0.102)
    assert refs == [
        {"table": "media_calls", "id": 1},
        {"table": "llm_calls", "id": 1},
    ]

    async with session_scope() as s:
        charge = await charge_hold_by_fact(
            s, hold_id, refs, est_usd=0.5, memo="шаг", ref_table="llm_calls+media_calls"
        )
    assert charge.calls == 2
    assert charge.charged_usd == pytest.approx(0.102)

    async with session_scope() as s:
        entries = (
            (await s.execute(select(CreditEntry).where(CreditEntry.hold_id == hold_id)))
            .scalars()
            .all()
        )
    settles = [e for e in entries if e.kind == "settle"]
    assert len(settles) == 1
    assert settles[0].ref_ids == refs
    assert int(settles[0].delta_micro) == -price_micro(0.102)
    # Атрибуция шага/проекта сохраняется в проводке.
    assert settles[0].project_id == 3
    assert settles[0].step_code == "kie_image"
