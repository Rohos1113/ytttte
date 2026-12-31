"""Леджер-first история денег: `GET /api/billing/ledger`.

Проверяем контракт, на который уже перешёл UI (`web/src/lib/ledger.ts`):
проводки — единственный источник правды, поэтому «Списания» считаются по
леджеру, а не по оценке журналов вызовов. Здесь же — атрибуция проекта/шага
у settle/release и владельческий режим (история системного счёта не пустая).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.models import CreditAccount, CreditEntry, CreditHold, Project
from app.settings import settings
from app.web.api import create_app
from app.web.deps import get_session
from tests import accounts_harness as ah


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    ah.configure(monkeypatch)
    engine, factory = await ah.make_engine(tmp_path / "ledger_api.db")
    ah.bind_identity_session(monkeypatch, factory)

    async def _gen():
        async with factory() as s:
            yield s

    app = create_app()
    app.dependency_overrides[get_session] = _gen

    member = await ah.make_account(factory, email="member@studio.local")
    admin = await ah.make_admin(factory)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield {"client": c, "member": member, "admin": admin, "factory": factory}
    await engine.dispose()


def _now() -> datetime:
    return datetime(2026, 12, 30, 10, 0, 0)


def _eid(n: int) -> str:
    """UUID-форма id проводки: модель хранит `Uuid`, короткие метки не годятся."""
    return f"00000000-0000-0000-0000-{n:012d}"


_E = {f"e{i}": _eid(i) for i in range(1, 8)}
_E["msk-early"] = _eid(101)
_E["msk-day"] = _eid(102)
_E["msk-late"] = _eid(103)


async def _seed_member(factory, tenant: str) -> None:
    async with factory() as s:
        s.add(Project(id=7, tenant_id=tenant, slug="cat", title="Ролик про кота", topic="кот"))
        s.add(Project(id=8, tenant_id=tenant, slug="dog", title="Ролик про пса", topic="пёс"))
        hold_id = str(uuid.uuid4())
        hold = CreditHold(
            id=hold_id,
            tenant_id=tenant,
            project_id=7,
            step_code="n_img_pr",
            amount_micro=300_000_000,
            state="released",
            expires_at=_now() + timedelta(hours=1),
            created_at=_now() + timedelta(minutes=1),
        )
        s.add(hold)
        rows = [
            # (id, минута, delta, kind, project, step, ref_table, ref_ids, memo)
            ("e1", 0, 1_000_000_000, "topup", None, "", "crypto_invoices", [], "пополнение"),
            ("e2", 5, 0, "release", 7, "n_img_pr", "", [], "шаг упал"),
            (
                "e3",
                10,
                -120_000_000,
                "settle",
                7,
                "n_img_pr",
                "media_calls",
                [{"table": "media_calls", "id": 1}],
                "шаг n_img_pr",
            ),
            ("e4", 15, 0, "promo", 7, "n_img_pr", "", [], "промо"),
            ("e5", 20, 50_000_000, "refund", 7, "n_img_pr", "", [], "возврат"),
            ("e6", 25, -20_000_000, "adjust", 7, "", "", [], "корректировка"),
            ("e7", 30, 100_000_000, "topup", 8, "", "crypto_invoices", [], "второе пополнение"),
        ]
        for eid, minute, delta, kind, pid, step, ref_table, ref_ids, memo in rows:
            s.add(
                CreditEntry(
                    id=_E[eid],
                    tenant_id=tenant,
                    hold_id=hold_id if eid == "e2" else None,
                    delta_micro=delta,
                    kind=kind,
                    ref_table=ref_table,
                    ref_ids=ref_ids,
                    project_id=pid,
                    step_code=step,
                    memo=memo,
                    created_at=_now() + timedelta(minutes=minute),
                )
            )
        account = await s.get(CreditAccount, tenant)
        if account is None:
            s.add(CreditAccount(tenant_id=tenant, balance_micro=1_010_000_000))
        else:
            account.balance_micro = 1_010_000_000
        await s.commit()


async def test_ledger_member_history_contract_filters_and_summary(env) -> None:
    member = env["member"]
    factory = env["factory"]
    await _seed_member(factory, member.user_id)

    res = await env["client"].get("/api/billing/ledger", headers=member.auth)
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["enabled"] is True
    assert body["unlimited"] is False
    assert body["total"] == 7
    assert body["limit"] == 50 and body["offset"] == 0
    assert [e["id"] for e in body["entries"]] == [_E[k] for k in ("e7", "e6", "e5", "e4", "e3", "e2", "e1")]

    # «Списания» — нетто по settle/refund/adjust: 120 − 50 + 20 = 90 кр.
    summary = body["summary"]
    assert summary["spent_micro"] == 90_000_000
    assert summary["spent_credits"] == "90.00"
    assert summary["topup_micro"] == 1_100_000_000
    assert summary["topup_credits"] == "1100.00"
    assert summary["promo_micro"] == 0
    assert summary["released_micro"] == 300_000_000
    assert summary["released_credits"] == "300.00"
    assert summary["balance_micro"] == 1_010_000_000
    assert summary["held_micro"] == 0

    # Атрибуция и подписи: проект/шаг/источник видны у проводки.
    settle = next(e for e in body["entries"] if e["id"] == _E["e3"])
    assert settle["kind"] == "settle"
    assert settle["delta_micro"] == -120_000_000
    assert settle["delta_credits"] == "120.00"  # без знака
    assert settle["project_id"] == 7
    assert settle["project_title"] == "Ролик про кота"
    assert settle["step_code"] == "n_img_pr"
    assert settle["ref_table"] == "media_calls"
    assert settle["ref_ids"] == [{"table": "media_calls", "id": 1}]
    assert settle["status"] == "charged"
    assert settle["memo"] == "шаг n_img_pr"
    assert settle["balance_after_micro"] == 880_000_000
    assert settle["created_at"] == "2026-12-30T10:10:00"

    release = next(e for e in body["entries"] if e["id"] == _E["e2"])
    assert release["kind"] == "release" and release["delta_micro"] == 0
    assert release["status"] == "released"
    assert release["project_id"] == 7 and release["step_code"] == "n_img_pr"
    assert release["balance_after_micro"] == 1_000_000_000

    # Фильтр по CSV видов и проект: total/summary считаются по всем подходящим,
    # а не по странице.
    res = await env["client"].get(
        "/api/billing/ledger", params={"kind": "settle,refund,adjust"}, headers=member.auth
    )
    body = res.json()
    assert [e["id"] for e in body["entries"]] == [_E[k] for k in ("e6", "e5", "e3")]
    assert body["total"] == 3
    assert body["summary"]["spent_micro"] == 90_000_000
    assert body["summary"]["topup_micro"] == 0
    assert body["summary"]["released_micro"] == 0

    res = await env["client"].get(
        "/api/billing/ledger", params={"project_id": 7}, headers=member.auth
    )
    body = res.json()
    assert body["total"] == 5
    assert _E["e7"] not in [e["id"] for e in body["entries"]]
    assert body["summary"]["topup_micro"] == 0
    assert body["summary"]["spent_micro"] == 90_000_000
    # Остаток после — по всем проводкам арендатора, а не по фильтру:
    # у e6 (10:25) он 910 кр, хотя более позднее пополнение e7 в фильтр не входит.
    assert body["entries"][0]["id"] == _E["e6"]
    assert body["entries"][0]["balance_after_micro"] == 910_000_000

    # Пагинация: limit/offset режут только страницу.
    res = await env["client"].get(
        "/api/billing/ledger", params={"limit": 2, "offset": 1}, headers=member.auth
    )
    body = res.json()
    assert body["limit"] == 2 and body["offset"] == 1
    assert [e["id"] for e in body["entries"]] == [_E[k] for k in ("e6", "e5")]
    assert body["total"] == 7
    assert body["entries"][0]["balance_after_micro"] == 910_000_000
    assert body["entries"][1]["balance_after_micro"] == 930_000_000

    # limit зажимается в 1..200, offset — не меньше нуля.
    body = (
        await env["client"].get(
            "/api/billing/ledger", params={"limit": 1000, "offset": -5}, headers=member.auth
        )
    ).json()
    assert body["limit"] == 200 and body["offset"] == 0


async def test_ledger_kind_all_is_no_filter_and_bad_input_is_400(env) -> None:
    member = env["member"]
    await _seed_member(env["factory"], member.user_id)
    client = env["client"]

    assert (await client.get("/api/billing/ledger", params={"kind": "all"}, headers=member.auth)).json()["total"] == 7
    assert (await client.get("/api/billing/ledger", params={"kind": ""}, headers=member.auth)).json()["total"] == 7

    bad_kind = await client.get(
        "/api/billing/ledger", params={"kind": "settle,weird"}, headers=member.auth
    )
    assert bad_kind.status_code == 400, bad_kind.text

    bad_date = await client.get(
        "/api/billing/ledger", params={"from": "30.12.2026"}, headers=member.auth
    )
    assert bad_date.status_code == 400

    bad_order = await client.get(
        "/api/billing/ledger", params={"from": "2026-12-31", "to": "2026-12-30"}, headers=member.auth
    )
    assert bad_order.status_code == 400


async def test_ledger_period_moscow_days_and_iso(env) -> None:
    member = env["member"]
    factory = env["factory"]
    tenant = member.user_id
    base = datetime(2026, 12, 30, 10, 0, 0)
    async with factory() as s:
        # 21:30 UTC 29-го — это 00:30 МСК 30-го: обязано попасть в день 30-го.
        # 21:30 UTC 30-го — это 00:30 МСК 31-го: не попадает.
        for eid, at in [
            ("msk-early", datetime(2026, 12, 29, 21, 30, 0)),
            ("msk-day", base),
            ("msk-late", datetime(2026, 12, 30, 21, 30, 0)),
        ]:
            s.add(
                CreditEntry(
                    id=_E[eid], tenant_id=tenant, delta_micro=0, kind="topup", memo="x", created_at=at
                )
            )
        account = await s.get(CreditAccount, tenant)
        if account is None:
            s.add(CreditAccount(tenant_id=tenant, balance_micro=0))
        else:
            account.balance_micro = 0
        await s.commit()

    client = env["client"]
    body = (
        await client.get(
            "/api/billing/ledger", params={"from": "2026-12-30", "to": "2026-12-30"}, headers=member.auth
        )
    ).json()
    assert [e["id"] for e in body["entries"]] == [_E["msk-day"], _E["msk-early"]], body
    assert body["total"] == 2

    # ISO naive — UTC; to включительно.
    body = (
        await client.get(
            "/api/billing/ledger",
            params={"from": "2026-12-30T09:00:00", "to": "2026-12-30T10:00:00"},
            headers=member.auth,
        )
    ).json()
    assert [e["id"] for e in body["entries"]] == [_E["msk-day"]]
    assert body["total"] == 1


async def test_ledger_owner_mode_shows_synthetic_tenant(monkeypatch, tmp_path) -> None:
    """Владелец — не пустая история: его пополнения лежат на системном счёте."""
    from app.services import credit_ledger as cl
    from app.web.routers.crypto_payments import _OWNER_TENANT

    monkeypatch.setattr(settings, "allow_unisolated_tenants", True)
    monkeypatch.setattr(settings, "studio_session_secret", "")
    monkeypatch.setattr(settings, "studio_brand", "")
    monkeypatch.setattr(settings, "tenant_start_credits", 0.0)

    engine, factory = await ah.make_engine(tmp_path / "ledger_owner.db")

    async def _gen():
        async with factory() as s:
            yield s

    app = create_app()
    app.dependency_overrides[get_session] = _gen

    project_id = 11
    async with factory() as s:
        s.add(Project(id=project_id, tenant_id=_OWNER_TENANT, slug="o", title="Проект владельца", topic="t"))
        await s.commit()
        await cl.topup(s, _OWNER_TENANT, 4_000_000_000, memo="пополнение владельца")
        hold = await cl.open_hold(
            s, _OWNER_TENANT, project_id=project_id, step_code="photo", amount_micro=600_000_000
        )
        await cl.settle_hold(
            s,
            hold.id,
            cost_usd=1.0,
            ref_table="media_calls",
            ref_ids=[{"table": "media_calls", "id": 5}],
            memo="шаг photo",
        )
        await s.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        res = await c.get("/api/billing/ledger")
    await engine.dispose()

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["enabled"] is False, "в owner-режиме касса выключена"
    assert body["unlimited"] is True
    assert body["total"] >= 2
    kinds = [e["kind"] for e in body["entries"]]
    assert "topup" in kinds and "settle" in kinds
    topup = next(e for e in body["entries"] if e["kind"] == "topup")
    assert topup["delta_micro"] == 4_000_000_000
    settle = next(e for e in body["entries"] if e["kind"] == "settle")
    assert settle["project_id"] == project_id
    assert settle["project_title"] == "Проект владельца"
    assert settle["step_code"] == "photo"
    assert settle["ref_ids"] == [{"table": "media_calls", "id": 5}]
    assert body["summary"]["topup_micro"] == 4_000_000_000
    assert body["summary"]["spent_micro"] == -settle["delta_micro"]
    assert body["summary"]["balance_micro"] == 4_000_000_000 + settle["delta_micro"]


async def test_ledger_admin_mode_is_unlimited_without_cash(env) -> None:
    admin = env["admin"]
    res = await env["client"].get("/api/billing/ledger", headers=admin.auth)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["enabled"] is False
    assert body["unlimited"] is True
    assert body["entries"] == []
    assert body["total"] == 0
    assert body["summary"]["balance_micro"] == 0


async def test_settle_and_release_carry_project_and_step(env) -> None:
    """Старые вызовы не ломаются, но атрибуция проекта/шага теперь в проводке."""
    from app.services import credit_ledger as cl

    member = env["member"]
    tenant = member.user_id
    async with env["factory"]() as s:
        await cl.topup(s, tenant, 1_000_000_000, memo="старт")
        hold = await cl.open_hold(
            s, tenant, project_id=42, step_code="kie_image", amount_micro=300_000_000
        )
        settle = await cl.settle_hold(
            s, hold.id, cost_usd=0.04, ref_table="media_calls", ref_ids=[11, 12]
        )
        release_hold = await cl.open_hold(
            s, tenant, project_id=43, step_code="outsee_image", amount_micro=100_000_000
        )
        released = await cl.release_hold(s, release_hold.id, memo="провайдер отказал")
        await s.commit()

        entries = (
            await s.execute(
                select(CreditEntry).where(CreditEntry.tenant_id == tenant).order_by(CreditEntry.created_at)
            )
        ).scalars().all()

    by_kind = {e.kind: e for e in entries}
    assert by_kind["settle"].project_id == 42
    assert by_kind["settle"].step_code == "kie_image"
    assert by_kind["settle"].ref_ids == [11, 12]  # legacy bare ids не сломаны
    assert by_kind["settle"].delta_micro == -settle.charged_micro
    assert by_kind["release"].project_id == 43
    assert by_kind["release"].step_code == "outsee_image"
    assert by_kind["release"].delta_micro == 0
    assert by_kind["release"].hold_id == release_hold.id
    assert released == 100_000_000
