"""Цена до нажатия и состояние счёта. То, из чего чат рисует карточку шага.

Три ручки, и каждая отвечает на вопрос, который пользователь задаёт вслух:

* «сколько стоит этот шаг» — `GET /projects/{id}/steps/{code}/quote`;
* «что сгорит, если я это переделаю» — тот же путь с `?cascade=1`;
* «сколько у меня осталось» — `GET /billing/balance`.

**Почему каскад — не отдельная ручка, а флаг.** Разброс двадцатикратный:
перерисовать кадр стоит 0.68 кредита, переделать раскадровку — 16.59
(`docs/SAAS-PIVOT.md` §7.1). Это две цены одного и того же действия, и
показывать их надо рядом, а не по разным адресам: интерфейс обязан объяснить
разницу до нажатия, а не после списания.

**Деньги наружу уходят в микрокредитах и строкой сразу.** Микрокредиты —
чтобы клиент не округлял их сам и не получил 0.01 там, где 0.0105 (это
завышение на 90% на самой частой операции). Строка — чтобы правило
округления жило в одном месте: цена вверх, баланс вниз.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.web.deps import get_session

router = APIRouter(tags=["billing"])


class StepPrice(BaseModel):
    """Смета одного шага в том виде, в каком её показывают человеку."""

    step_code: str
    price_micro: int
    price_credits: str
    hold_micro: int
    hold_credits: str
    #: media — цена точна по прайсу; history — по прогонам; prior — справка.
    basis: str
    samples: int = 0
    exact: bool = False
    note: str = ""


class CascadePrice(BaseModel):
    """Радиус поражения: что именно сгорит и во сколько это обойдётся."""

    root: str
    price_micro: int
    price_credits: str
    hold_micro: int
    hold_credits: str
    exact: bool
    #: Самый дорогой шаг каскада — то, что человеку показывают первым.
    dominant: str = ""
    steps: list[StepPrice] = []


class FreeTierOut(BaseModel):
    """Состояние подарка. Пока он действует, цену показывать нечего."""

    active: bool = False
    granted_usd: float = 0.0
    cap_usd: float = 0.0
    projects: int = 0
    max_projects: int = 0
    reason: str = ""


class BalanceOut(BaseModel):
    """Остаток и последние проводки."""

    tenant_id: str | None = None
    #: true — кассы для этого пользователя нет (админ или режим владельца).
    #: Интерфейс рисует по этому флагу «∞», а не число: выдать сюда огромный
    #: остаток значило бы соврать леджеру, и ночная сверка
    #: `balance = Σ delta − Σ held` перестала бы сходиться.
    unlimited: bool = False
    balance_micro: int = 0
    balance_credits: str = "0"
    held_micro: int = 0
    free_tier: FreeTierOut = FreeTierOut()
    entries: list[dict] = []


class LedgerEntryOut(BaseModel):
    """Одна проводка леджера. ``delta_credits`` — БЕЗ знака (знак в ``delta_micro``)."""

    id: str
    kind: str
    delta_micro: int
    delta_credits: str
    memo: str | None = None
    project_id: int | None = None
    project_title: str | None = None
    step_code: str | None = None
    ref_table: str | None = None
    created_at: str
    balance_after_micro: int | None = None
    status: str | None = None
    ref_ids: list = []


class LedgerSummaryOut(BaseModel):
    """Сводка по ВСЕМ проводкам под фильтром, а не только по странице."""

    spent_micro: int
    spent_credits: str
    topup_micro: int
    topup_credits: str
    promo_micro: int
    promo_credits: str
    released_micro: int
    released_credits: str
    balance_micro: int
    balance_credits: str
    held_micro: int
    held_credits: str


class LedgerResponse(BaseModel):
    """История денег от леджера: проводки, страница, итог и состояние счёта."""

    enabled: bool
    unlimited: bool
    entries: list[LedgerEntryOut]
    total: int
    limit: int
    offset: int
    summary: LedgerSummaryOut


@router.get("/projects/{project_id}/steps/video/options")
async def video_options(project_id: int, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Во что обойдётся видео при каждом доступном разрешении.

    Решение владельца: разрешение выбирается на шаге генерации, а не задаётся
    один раз на проект. Значит выбор обязан быть выбором ЦЕНЫ, а не качества
    в вакууме: 720p и 1080p отличаются вдвое по деньгам, и человек, которому
    показали только два слова, выбирает не то.

    Цена считается для каждого варианта отдельно и в тех же кредитах, что
    спишет касса, — иначе выбор делается по одной цифре, а платится другая.
    """
    from app.generation_options import VIDEO_RESOLUTIONS_BY_ID
    from app.models import Project
    from app.services.quote import quote_step

    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="проект не найден")

    frames, _ = await _cascade_volume(session, project_id)
    original = project.video_resolution
    out: list[dict] = []
    try:
        for res_id, choice in VIDEO_RESOLUTIONS_BY_ID.items():
            # Смета читает разрешение с проекта, поэтому подменяем поле в
            # памяти. В базу это не уезжает: смета — вопрос, а не выбор.
            project.video_resolution = res_id
            est = await quote_step(project, "video", frames=frames, session=session)
            out.append(
                {
                    "id": res_id,
                    "label": getattr(choice, "label", res_id),
                    "price_micro": est.price_micro,
                    "price_credits": _up(est.price_micro),
                    "exact": est.exact,
                    "current": res_id == (original or ""),
                    "note": est.note,
                }
            )
    finally:
        project.video_resolution = original
    return out


@router.get("/projects/{project_id}/steps/{step_code}/quote")
async def quote(
    project_id: int,
    step_code: str,
    *,
    cascade: bool = False,
    resolution: str = "",
    session: AsyncSession = Depends(get_session),
) -> StepPrice | CascadePrice:
    """Сколько стоит шаг — и, по флагу, весь каскад под ним.

    ``resolution`` спрашивает «а если так»: смета считается для указанного
    разрешения, но выбор проекта не меняется. Смета — вопрос, а не решение.
    """
    from app.models import Project
    from app.services.quote import quote_cascade, quote_step
    from app.services.step_billing import step_volume

    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="проект не найден")
    if resolution:
        _assert_known_resolution(resolution)
        project.video_resolution = resolution

    frames, voice_chars = await step_volume(session, project_id, step_code)
    if cascade:
        # Объём каскада считается по кадрам того же проекта: шаги внутри
        # конуса тарифицируются тем же числом генераций, что и корень.
        frames, voice_chars = await _cascade_volume(session, project_id)
        est = await quote_cascade(project, step_code, frames=frames, voice_chars=voice_chars, session=session)
        top = est.dominant()
        return CascadePrice(
            root=est.root,
            price_micro=est.price_micro,
            price_credits=_up(est.price_micro),
            hold_micro=est.hold_micro,
            hold_credits=_up(est.hold_micro),
            exact=est.exact,
            dominant=(top.step_code if top is not None else ""),
            steps=[_as_price(s) for s in est.steps if s.median_usd > 0],
        )

    return _as_price(
        await quote_step(project, step_code, frames=frames, voice_chars=voice_chars, session=session)
    )


@router.get("/projects/{project_id}/steps/quotes")
async def quotes(project_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    """Цены всех шагов разом — для карточек канваса.

    Одним запросом, а не по запросу на узел: на холсте два десятка нод, и
    двадцать отдельных смет означали бы двадцать обходов истории вызовов на
    каждое открытие проекта. Здесь история читается один раз.

    Отдаётся и раскладка «тип ноды → код шага»: канвас знает про типы нод, а
    прайс — про коды шагов, и переводить одно в другое на фронте значит
    завести там вторую копию реестра, которая разойдётся с первой.
    """
    from app.models import Project
    from app.orchestrator.node_registry import NODE_TYPE_TO_STEP_CODE
    from app.orchestrator.step_dependencies import TOPO_ORDER
    from app.services.quote import quote_step

    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="проект не найден")

    frames, chars = await _cascade_volume(session, project_id)
    out: dict[str, dict] = {}
    for code in TOPO_ORDER:
        est = await quote_step(project, code, frames=frames, voice_chars=chars, session=session)
        if est.median_usd <= 0:
            # Локальные шаги (сборка, монтаж) денег не стоят. Показывать им
            # «0.00 кр» значит приучить не читать цену там, где она есть.
            continue
        out[code] = _as_price(est).model_dump()
    return {"prices": out, "by_node_type": dict(NODE_TYPE_TO_STEP_CODE)}


@router.get("/billing/balance")
async def balance(limit: int = 20, session: AsyncSession = Depends(get_session)) -> BalanceOut:
    """Остаток, сумма живых резервов и последние проводки.

    Резервы показываются отдельной строкой не для красоты: деньги под идущим
    шагом уже вычтены из остатка, и без этой строки клиент видит, что баланс
    упал, но не видит, куда.
    """
    from sqlalchemy import func, select

    from app.models import CreditEntry, CreditHold
    from app.services.credit_ledger import balance_micro
    from app.services.credits import format_credits
    from app.services.free_tier import free_tier_state
    from app.services.studio_auth import current_is_admin
    from app.services.tenant import current_tenant
    from app.settings import settings

    tenant = current_tenant()
    if tenant is None:
        # Режим владельца: кредитов нет вовсе, владелец платит провайдерам
        # напрямую. Пустой ответ честнее нуля, выданного за остаток.
        return BalanceOut(unlimited=True)
    if current_is_admin():
        # У админа не бесконечный баланс, а отсутствие кассы: `step_billing`
        # его не тарифицирует, холдов под его шагами не возникает, проводок
        # не появляется. Показывать ему ноль было бы неверно — это не «денег
        # нет», а «денег здесь не считают».
        return BalanceOut(tenant_id=tenant, unlimited=True)

    held = (
        await session.execute(
            select(func.coalesce(func.sum(CreditHold.amount_micro), 0)).where(
                CreditHold.tenant_id == tenant, CreditHold.state == "held"
            )
        )
    ).scalar_one()
    rows = (
        (
            await session.execute(
                select(CreditEntry)
                .where(CreditEntry.tenant_id == tenant)
                .order_by(CreditEntry.created_at.desc())
                .limit(max(1, min(int(limit), 200)))
            )
        )
        .scalars()
        .all()
    )
    available = await balance_micro(session, tenant)
    free = await free_tier_state(session, tenant)
    return BalanceOut(
        tenant_id=tenant,
        balance_micro=available,
        balance_credits=format_credits(available, rounding="down"),
        held_micro=int(held or 0),
        free_tier=FreeTierOut(
            active=free.active,
            granted_usd=round(free.granted_usd, 4),
            cap_usd=float(settings.free_tier_spend_cap_usd),
            projects=free.project_count,
            max_projects=int(settings.free_tier_max_projects),
            reason=free.reason,
        ),
        entries=[
            {
                "kind": r.kind,
                "delta_micro": int(r.delta_micro),
                "delta_credits": format_credits(abs(int(r.delta_micro)), rounding="down"),
                "cost_usd": float(r.cost_usd) if r.cost_usd is not None else None,
                "memo": r.memo,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    )


_LEDGER_KINDS = ("topup", "settle", "release", "refund", "adjust", "promo")
_LEDGER_STATUS = {
    "settle": "charged",
    "release": "released",
    "promo": "free",
    "topup": "topup",
    "refund": "refunded",
    "adjust": "adjusted",
}


def _ledger_bound(raw: str, *, is_end: bool) -> tuple[Any, bool] | None:
    """Граница периода для леджера: день МСК или ISO-время (naive = UTC).

    Возвращает ``(dt_naive_utc, date_only)``. Для даты ``to`` это начало
    следующего дня (граница исключающая), чтобы день входил целиком.
    """
    from datetime import date as date_cls
    from datetime import datetime, time, timedelta

    text = (raw or "").strip()
    if not text:
        return None
    msk = timezone(timedelta(hours=3))
    try:
        day = date_cls.fromisoformat(text)
    except ValueError:
        day = None
    if day is not None:
        base = datetime.combine(day + timedelta(days=1) if is_end else day, time.min, tzinfo=msk)
        return base.astimezone(UTC).replace(tzinfo=None), True
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"неверная дата: {raw!r}") from None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt, False


def _ledger_kinds(raw: str | None) -> list[str] | None:
    """CSV kind → список. ``None`` — без фильтра; незнакомый kind — 400."""
    parts = [p.strip().lower() for p in str(raw or "").split(",") if p.strip()]
    if not parts or "all" in parts:
        return None
    unknown = [p for p in parts if p not in _LEDGER_KINDS]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"неизвестный вид проводки: {', '.join(unknown)} (доступно: {', '.join(_LEDGER_KINDS)})",
        )
    # Порядок сохраняем, дубли убираем.
    return list(dict.fromkeys(parts))


@router.get("/billing/ledger", response_model=LedgerResponse)
async def billing_ledger(
    kind: str | None = None,
    project_id: int | None = None,
    from_: str | None = Query(None, alias="from"),
    to: str | None = None,
    limit: int = 50,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
) -> LedgerResponse:
    """Леджер-first история денег: проводки, фильтры, итог и состояние счёта.

    Единственный источник правды по списаниям — `credit_entries`. В отличие
    от `usage-history` (оценка по журналам вызовов), здесь видны реальные
    проводки: пополнения, списания, снятые резервы, возвраты, корректировки и
    промо. Поэтому «Списания» в интерфейсе считаются по леджеру, а не по
    оценке, и не показывают ошибки/бесплатные шаги как минус.

    **Фильтры.** ``kind`` — один вид или CSV (`settle`, `topup`, ...);
    ``project_id`` — проект проводки; ``from``/``to`` — день МСК
    (`YYYY-MM-DD`, включительно) или ISO-время (naive считается UTC).
    ``total`` и ``summary`` считаются по ВСЕМ подходящим проводкам, а не по
    странице. ``limit`` — 1..200 (по умолчанию 50).

    **Режимы.** У участника ``enabled=true, unlimited=false``. У админа и в
    режиме владельца кассы нет: ``enabled=false, unlimited=true``, но история
    не пустая — у владельца это системный счёт (`_OWNER_TENANT`), у админа —
    его собственный (обычно без проводок). Владелец не должен видеть пустую
    историю только потому, что у него нет личности: его пополнения лежат на
    системном счёте.

    ``balance_after_micro`` — бегущий итог по всем проводкам арендатора
    (включая те, что не попали в фильтр), чтобы «остаток после» был правдой.
    """
    from typing import Any  # noqa: F401

    from sqlalchemy import case, func, select

    from app.models import CreditAccount, CreditEntry, CreditHold, Project
    from app.services.credits import format_credits
    from app.services.studio_auth import current_is_admin
    from app.services.tenant import current_tenant

    tenant = current_tenant()
    admin = current_is_admin()
    owner_mode = tenant is None
    if tenant is None:
        from app.web.routers.crypto_payments import _OWNER_TENANT

        owner_ids = [_OWNER_TENANT, _OWNER_TENANT.replace("-", "")]
        scope: Any = CreditEntry.tenant_id.in_(owner_ids)
        target = owner_ids[-1]
    else:
        owner_ids = []
        scope = CreditEntry.tenant_id == tenant
        target = tenant

    kinds = _ledger_kinds(kind)
    filters: list[Any] = [scope]
    if kinds:
        filters.append(CreditEntry.kind.in_(kinds))
    if project_id is not None:
        filters.append(CreditEntry.project_id == int(project_id))

    from_bound = _ledger_bound(from_, is_end=False) if from_ else None
    to_bound = _ledger_bound(to, is_end=True) if to else None
    from_dt = from_bound[0] if from_bound else None
    to_dt = to_bound[0] if to_bound else None
    to_date_only = bool(to_bound[1]) if to_bound else False
    if from_dt is not None and to_dt is not None:
        if to_date_only:
            if from_dt >= to_dt:
                raise HTTPException(status_code=400, detail="from позже to")
        elif from_dt > to_dt:
            raise HTTPException(status_code=400, detail="from позже to")
    if from_dt is not None:
        filters.append(CreditEntry.created_at >= from_dt)
    if to_dt is not None:
        filters.append(CreditEntry.created_at < to_dt if to_date_only else CreditEntry.created_at <= to_dt)

    limit_eff = max(1, min(int(limit), 200))
    offset_eff = max(0, int(offset))

    total = int(
        (
            await session.execute(select(func.count()).select_from(CreditEntry).where(*filters))
        ).scalar_one()
    )

    # Бегущий итог считаем по всем проводкам арендатора ДО фильтров, иначе
    # «остаток после» в отфильтрованной истории был бы не остатком.
    running = func.sum(CreditEntry.delta_micro).over(
        order_by=(CreditEntry.created_at.asc(), CreditEntry.id.asc()),
        rows=(None, 0),
    ).label("balance_after_micro")
    tenant_ledger = select(CreditEntry.id.label("entry_id"), running).where(scope).subquery()
    page_stmt = (
        select(CreditEntry, tenant_ledger.c.balance_after_micro)
        .join(tenant_ledger, tenant_ledger.c.entry_id == CreditEntry.id)
        .where(*filters)
        .order_by(CreditEntry.created_at.desc(), CreditEntry.id.desc())
        .limit(limit_eff)
        .offset(offset_eff)
    )
    page = (await session.execute(page_stmt)).all()

    project_ids = {int(e.project_id) for e, _ in page if e.project_id}
    titles: dict[int, str] = {}
    if project_ids:
        title_rows = (
            await session.execute(select(Project.id, Project.title).where(Project.id.in_(project_ids)))
        ).all()
        titles = {int(pid): str(title or "") for pid, title in title_rows}

    def _credits(micro: int) -> str:
        return format_credits(int(micro), rounding="down")

    entries = [
        LedgerEntryOut(
            id=str(e.id),
            kind=str(e.kind or ""),
            delta_micro=int(e.delta_micro or 0),
            delta_credits=_credits(abs(int(e.delta_micro or 0))),
            memo=(e.memo or None),
            project_id=int(e.project_id) if e.project_id is not None else None,
            project_title=titles.get(int(e.project_id)) if e.project_id else None,
            step_code=(e.step_code or None),
            ref_table=(e.ref_table or None),
            created_at=e.created_at.isoformat() if e.created_at else "",
            balance_after_micro=int(balance) if balance is not None else None,
            status=_LEDGER_STATUS.get(str(e.kind or "")),
            ref_ids=list(e.ref_ids or []),
        )
        for e, balance in page
    ]

    # Сводка по всем отфильтрованным проводкам.
    agg = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(
                        case(
                            (
                                CreditEntry.kind.in_(("settle", "refund", "adjust")),
                                CreditEntry.delta_micro,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(case((CreditEntry.kind == "topup", CreditEntry.delta_micro), else_=0)), 0
                ),
                func.coalesce(
                    func.sum(case((CreditEntry.kind == "promo", CreditEntry.delta_micro), else_=0)), 0
                ),
            ).where(*filters)
        )
    ).one()
    spent_micro = -int(agg[0] or 0)
    topup_micro = int(agg[1] or 0)
    promo_micro = int(agg[2] or 0)

    # Снятые резервы: сумма самого резерва по release-проводкам (delta у них 0,
    # поэтому сумму движения денег из проводки не узнать — берём из холда).
    released_micro = int(
        (
            await session.execute(
                select(func.coalesce(func.sum(CreditHold.amount_micro), 0))
                .select_from(CreditEntry)
                .join(CreditHold, CreditHold.id == CreditEntry.hold_id)
                .where(*filters, CreditEntry.kind == "release")
            )
        ).scalar_one()
    )

    if owner_mode:
        balance_micro = int(
            (
                await session.execute(
                    select(func.coalesce(func.sum(CreditAccount.balance_micro), 0)).where(
                        CreditAccount.tenant_id.in_(owner_ids)
                    )
                )
            ).scalar_one()
        )
        held_micro = int(
            (
                await session.execute(
                    select(func.coalesce(func.sum(CreditHold.amount_micro), 0)).where(
                        CreditHold.tenant_id.in_(owner_ids), CreditHold.state == "held"
                    )
                )
            ).scalar_one()
        )
    else:
        from app.services.credit_ledger import balance_micro as _balance_micro

        balance_micro = int(await _balance_micro(session, target))
        held_micro = int(
            (
                await session.execute(
                    select(func.coalesce(func.sum(CreditHold.amount_micro), 0)).where(
                        CreditHold.tenant_id == target, CreditHold.state == "held"
                    )
                )
            ).scalar_one()
        )

    unlimited = owner_mode or admin
    enabled = not unlimited
    return LedgerResponse(
        enabled=enabled,
        unlimited=unlimited,
        entries=entries,
        total=total,
        limit=limit_eff,
        offset=offset_eff,
        summary=LedgerSummaryOut(
            spent_micro=spent_micro,
            spent_credits=_credits(spent_micro),
            topup_micro=topup_micro,
            topup_credits=_credits(topup_micro),
            promo_micro=promo_micro,
            promo_credits=_credits(promo_micro),
            released_micro=released_micro,
            released_credits=_credits(released_micro),
            balance_micro=balance_micro,
            balance_credits=_credits(balance_micro),
            held_micro=held_micro,
            held_credits=_credits(held_micro),
        ),
    )


class RedeemCouponIn(BaseModel):
    code: str


class RedeemCouponOut(BaseModel):
    ok: bool
    code: str
    credits_added: int
    balance_micro: int
    balance_credits: str
    message: str


@router.post("/billing/coupons/redeem", response_model=RedeemCouponOut)
async def redeem_coupon_endpoint(
    body: RedeemCouponIn,
    session: AsyncSession = Depends(get_session),
) -> RedeemCouponOut:
    """Активировать купон для текущего арендатора."""
    from loguru import logger

    from app.services.coupon_service import (
        CouponAlreadyRedeemedByUserError,
        CouponAlreadyUsedError,
        CouponNotFoundError,
        redeem_coupon,
    )
    from app.services.studio_auth import current_identity
    from app.services.tenant import current_tenant

    tenant = current_tenant()
    if tenant is None:
        raise HTTPException(
            status_code=400,
            detail="Активация купонов доступна только авторизованным пользователям",
        )

    ident = current_identity()
    user_id = getattr(ident, "user_id", None)

    try:
        res = await redeem_coupon(session, body.code, tenant_id=tenant, user_id=user_id)
        await session.commit()
        return RedeemCouponOut(**res)
    except CouponNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CouponAlreadyUsedError, CouponAlreadyRedeemedByUserError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("ошибка активации купона {}: {}", body.code, exc)
        raise HTTPException(status_code=500, detail="Не удалось активировать купон") from exc


class CreateCouponIn(BaseModel):
    code: str | None = None
    credits: int
    max_uses: int = 1
    days: int | None = None


class DeactivateCouponIn(BaseModel):
    code: str


@router.get("/billing/admin/coupons")
async def list_coupons_endpoint(
    limit: int = 50,
    offset: int = 0,
    active_only: bool = False,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """Список купонов (только для администратора)."""
    from app.services.coupon_service import list_coupons
    from app.services.studio_auth import current_identity

    ident = current_identity()
    if ident is not None and not ident.is_admin:
        raise HTTPException(status_code=403, detail="Доступно только администратору студии")

    return await list_coupons(session, limit=limit, offset=offset, active_only=active_only)


@router.post("/billing/admin/coupons")
async def create_coupon_endpoint(
    body: CreateCouponIn,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Создать купон (только для администратора)."""
    import secrets
    from datetime import UTC, datetime, timedelta

    from app.services.coupon_service import create_coupon
    from app.services.studio_auth import current_identity

    ident = current_identity()
    if ident is not None and not ident.is_admin:
        raise HTTPException(status_code=403, detail="Доступно только администратору студии")

    code = body.code
    if not code:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        part1 = "".join(secrets.choice(alphabet) for _ in range(4))
        part2 = "".join(secrets.choice(alphabet) for _ in range(4))
        code = f"VP-{part1}-{part2}"

    expires_at = None
    if body.days:
        expires_at = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=body.days)

    try:
        c = await create_coupon(
            session,
            code=code,
            amount_credits=body.credits,
            max_uses=body.max_uses,
            expires_at=expires_at,
        )
        await session.commit()
        return {
            "ok": True,
            "id": c.id,
            "code": c.code,
            "credits": c.amount_micro // 1_000_000,
            "max_uses": c.max_uses,
            "expires_at": c.expires_at.isoformat() if c.expires_at else None,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/billing/admin/coupons/deactivate")
async def deactivate_coupon_endpoint(
    body: DeactivateCouponIn,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Деактивировать купон (только для администратора)."""
    from app.services.coupon_service import deactivate_coupon
    from app.services.studio_auth import current_identity

    ident = current_identity()
    if ident is not None and not ident.is_admin:
        raise HTTPException(status_code=403, detail="Доступно только администратору студии")

    ok = await deactivate_coupon(session, body.code)
    if not ok:
        raise HTTPException(status_code=404, detail="Купон не найден")
    await session.commit()
    return {"ok": True, "code": body.code.strip().upper(), "message": "Купон деактивирован"}


async def _cascade_volume(session, project_id: int) -> tuple[int | None, int | None]:
    """Кадры и символы проекта разом: каскад задевает и картинки, и озвучку."""
    from app.services.step_billing import step_volume

    frames, _ = await step_volume(session, project_id, "video")
    _, chars = await step_volume(session, project_id, "audio")
    return frames, chars


def _as_price(est) -> StepPrice:
    return StepPrice(
        step_code=est.step_code,
        price_micro=est.price_micro,
        price_credits=_up(est.price_micro),
        hold_micro=est.hold_micro,
        hold_credits=_up(est.hold_micro),
        basis=est.basis,
        samples=est.samples,
        exact=est.exact,
        note=est.note,
    )


def _assert_known_resolution(value: str) -> None:
    """Разрешение из списка, а не любая строка.

    Значение уезжает в ключ прайса; неизвестное дало бы не ошибку, а тихий
    откат к справочной цене — то есть неверную цифру, показанную как точную.
    """
    from app.generation_options import VIDEO_RESOLUTIONS_BY_ID

    if value not in VIDEO_RESOLUTIONS_BY_ID:
        raise HTTPException(
            status_code=400,
            detail=f"разрешение {value!r} неизвестно; есть: {', '.join(VIDEO_RESOLUTIONS_BY_ID)}",
        )


def _up(micro: int) -> str:
    """Цена округляется ВВЕРХ: клиент не платит меньше себестоимости с маржой."""
    from app.services.credits import format_credits

    return format_credits(micro, rounding="up")


class ModelUsageItem(BaseModel):
    model: str
    display_name: str
    kind: str  # image | video | audio | llm
    provider: str
    calls: int
    success_calls: int
    error_calls: int
    units: float
    unit_label: str
    credits_spent: str
    credits_spent_micro: int
    cost_usd: float | None = None


class KindSummaryItem(BaseModel):
    kind: str
    calls: int
    credits: str
    credits_micro: int
    cost_usd: float | None = None


class RecentUsageEntry(BaseModel):
    id: str
    created_at: str
    kind: str  # image | video | audio | llm | topup | settle | promo
    model: str
    provider: str
    description: str
    units_label: str = ""
    credits_delta: str
    credits_delta_micro: int
    cost_usd: float | None = None
    status: str
    duration_sec: int | None = None
    preview_url: str | None = None
    #: Явная классификация: списано ли на самом деле и почему нет.
    charged: bool = True
    charge_reason: str = ""
    free: bool = False


class UsageSummary(BaseModel):
    total_spent_credits: str
    total_spent_micro: int
    total_cost_usd: float | None = None
    by_kind: dict[str, KindSummaryItem]
    #: Суммы по леджеру (факт), а не оценка по журналам вызовов.
    spent_micro: int = 0
    spent_credits: str = "0"
    topup_micro: int = 0
    topup_credits: str = "0"
    promo_micro: int = 0
    promo_credits: str = "0"
    released_micro: int = 0
    released_credits: str = "0"
    balance_micro: int = 0
    balance_credits: str = "0"
    held_micro: int = 0
    held_credits: str = "0"


class UsageHistoryResponse(BaseModel):
    summary: UsageSummary
    models: list[ModelUsageItem]
    recent: list[RecentUsageEntry]
    is_admin: bool = False


def _clean_model_name(raw: str) -> tuple[str, str]:
    import re

    from app.services.text_llm_catalog import catalog_item

    raw_clean = (raw or "unknown").strip()
    clean = raw_clean
    for pfx in ("kie:", "outsee:", "elevenlabs:", "wavespeed:", "minimax:", "vibecode:", "pay52:"):
        if clean.lower().startswith(pfx):
            clean = clean[len(pfx) :]
            break

    # 1. Динамическое разрешение через каталог текстовых LLM
    item = catalog_item(clean) or catalog_item(raw_clean)
    if item and item.get("label"):
        return clean, item["label"]

    # 2. Статический справочник для всех медиа (видео, картинки, аудио/SFX) и известных LLM
    display_map = {
        # OpenAI
        "gpt-6.1-sol": "GPT 6.1 Sol",
        "gpt-6-1-sol": "GPT 6.1 Sol",
        "gpt-6-sol": "GPT 6 Sol",
        "gpt-6-astra": "GPT 6 Astra",
        "gpt-6-luna": "GPT 6 Luna",
        "gpt-5.6-sol": "GPT 5.6 Sol",
        "gpt-5-6-sol": "GPT 5.6 Sol",
        "gpt-5.6-terra": "GPT 5.6 Terra",
        "gpt-5.6-luna": "GPT 5.6 Luna",
        "gpt-5.5": "GPT 5.5",
        "gpt-5.5-openai-compact": "GPT 5.5 Compact",
        "gpt-5.4-mini": "GPT 5.4 Mini",
        "gpt-4o": "GPT-4o",
        "gpt-4o-mini": "GPT-4o Mini",
        "gpt-image-2": "GPT Image 2",
        "gpt-image-2.5": "GPT Image 2.5",
        "gpt-image-2.5-flare": "GPT Image 2.5 Flare",
        "gpt-kie": "GPT (kie.ai)",
        # Anthropic
        "claude-sonnet-5-5": "Claude Sonnet 5.5",
        "claude-sonnet-5": "Claude Sonnet 5",
        "claude-opus-5-5": "Claude Opus 5.5",
        "claude-opus-5": "Claude Opus 5",
        "claude-opus-4-8": "Claude Opus 4.8",
        "claude-opus-4-7": "Claude Opus 4.7",
        "claude-opus-4-6": "Claude Opus 4.6",
        "claude-haiku-5-5": "Claude Haiku 5.5",
        "claude-haiku-4-5": "Claude Haiku 4.5",
        "claude-haiku-4-5-20251001": "Claude Haiku 4.5",
        "claude-sonnet-4-5-20250929": "Claude Sonnet 4.5",
        "claude-fable-5-1": "Claude Fable 5.1",
        "claude-fable-5": "Claude Fable 5",
        "claude-3-5-sonnet": "Claude 3.5 Sonnet",
        "claude-3.5-sonnet": "Claude 3.5 Sonnet",
        # Google Gemini
        "gemini-3.8-flash": "Gemini 3.8 Flash",
        "gemini-3.7-flash": "Gemini 3.7 Flash",
        "gemini-3.6-flash": "Gemini 3.6 Flash",
        "gemini-3.5-flash": "Gemini 3.5 Flash",
        "gemini-3-flash": "Gemini 3 Flash",
        "gemini-3-flash-preview": "Gemini 3 Flash",
        "gemini-3.1-pro-preview": "Gemini 3.1 Pro",
        "gemini-4-argon": "Gemini 4 Argon",
        # xAI
        "grok-4-7": "Grok 4.7",
        "grok-4.7": "Grok 4.7",
        "grok-4-6": "Grok 4.6",
        "grok-4.6": "Grok 4.6",
        "grok-4-5": "Grok 4.5",
        "grok-4.5": "Grok 4.5",
        # GLM & DeepSeek
        "glm-5.3-flash": "GLM 5.3 Flash",
        "glm-5.3-flashx": "GLM 5.3 FlashX",
        "glm-5.3": "GLM 5.3",
        "glm-5.2": "GLM 5.2",
        "deepseek-v4-flash": "DeepSeek v4 Flash",
        "deepseek-v4-pro": "DeepSeek v4 Pro",
        "deepseek-v4.1-flash": "DeepSeek v4.1 Flash",
        # Картинки (Images)
        "flux-2-pro": "Flux 2 Pro",
        "flux-dev": "Flux Dev",
        "nano-banana-2": "Nano Banana 2",
        "nano-banana-2-lite": "Nano Banana 2 Lite",
        "nano-banana-fast": "Nano Banana Fast",
        "nano-banana-pro": "Nano Banana Pro",
        "nano-banana": "Nano Banana",
        "seedream-5-pro": "Seedream 5 Pro",
        "seedream-5.5": "Seedream 5.5",
        "gemini-nano-banana-3": "Gemini Nano Banana 3",
        "z-image": "Z-Image",
        "qwen3-image": "Alibaba Qwen Image 3",
        "alibaba-qwen-image-3": "Alibaba Qwen Image 3",
        # Видео (Video)
        "veo-3-1-lite": "Veo 3.1 Lite",
        "veo-3-1-pro": "Veo 3.1 Pro",
        "veo-3-1-fast": "Veo 3.1 Fast",
        "veo-3-fast": "Veo 3.1 Fast",
        "seedance-2-0-mini": "Seedance 2.0 Mini",
        "seedance-2-0-fast-overseas": "Seedance 2.0 Fast",
        "seedance-2-5": "Seedance 2.5",
        "seedance-1-5-pro": "Seedance 1.5 Pro",
        "kling-2-6": "Kling 2.6",
        "kling-3-0": "Kling 3.0 Pro",
        "kling-v3-turbo-t2v": "Kling 3.0 Turbo (T2V)",
        "kling-v3-turbo-i2v": "Kling 3.0 Turbo (I2V)",
        "kling-3-0-omni-t2v": "Kling 3.0 Omni",
        "hailuo-2-3-i2v": "MiniMax Hailuo 2.3",
        "hailuo-01": "MiniMax Hailuo 01",
        "hailuo-02": "MiniMax Hailuo 02",
        "minimax-hailuo-2.3": "MiniMax Hailuo 2.3",
        "minimax-hailuo-02": "MiniMax Hailuo 02",
        "minimax": "MiniMax",
        "wan-2-7-t2v": "Wan 2.7 (T2V)",
        "wan-2-7-i2v": "Wan 2.7 (I2V)",
        "pixverse-v6-t2v": "PixVerse v6",
        "topaz-video-upscale": "Topaz Video Upscale",
        # Аудио / Озвучка / Музыка / SFX
        "suno-v5.5": "Suno v5.5",
        "suno-v5": "Suno v5",
        "suno-v4": "Suno v4",
        "suno-music": "Suno Music",
        "elevenlabs-sfx": "ElevenLabs SFX",
        "elevenlabs/eleven-v4": "ElevenLabs v4 (TTS)",
        "eleven_multilingual_v2": "ElevenLabs Multilingual v2",
        "eleven_flash_v2_5": "ElevenLabs Flash v2.5",
        "eleven_turbo_v2_5": "ElevenLabs Turbo v2.5",
        "elevenlabs": "ElevenLabs",
        "tts": "ElevenLabs TTS",
    }
    low = clean.lower()
    for k, v in display_map.items():
        if low == k or low == k.lower():
            return clean, v

    # 3. Аккуратный fallback: замена дефисов на пробелы и Title Case
    formatted = clean.replace("-", " ").replace("_", " ").title()
    formatted = re.sub(r"\bGpt\b", "GPT", formatted)
    formatted = re.sub(r"\bLlm\b", "LLM", formatted)
    formatted = re.sub(r"\bTts\b", "TTS", formatted)
    formatted = re.sub(r"\bSfx\b", "SFX", formatted)
    formatted = re.sub(r"\bAi\b", "AI", formatted)
    return clean, formatted


def _unit_label(kind: str, unit: str = "") -> str:
    if kind == "image":
        return "кадров"
    if kind == "video":
        return "сек."
    if kind == "audio":
        if unit == "char":
            return "симв."
        if unit in ("item", "sfx", "sound"):
            return "звуков"
        return "треков"
    if kind == "llm":
        return "токенов"
    return unit or "шт."


def _usage_ref_targets(entry: Any) -> list[tuple[str, int]]:
    """Какие вызовы (`media` / `llm`) упоминает проводка леджера.

    Новые проводки хранят типизированные ссылки `{"table", "id"}`. Старые
    голые id разбираем по `ref_table`: точная подсказка сужает до одного
    журнала, пустая или смешанная — как раньше, оба (иначе старые списания
    потеряют привязку, а новые не должны цеплять одноимённый чужой вызов).
    """
    raw = list(getattr(entry, "ref_ids", None) or [])
    hint = str(getattr(entry, "ref_table", "") or "").lower()
    hint_media = "media" in hint
    hint_llm = "llm" in hint
    out: list[tuple[str, int]] = []
    for ref in raw:
        if isinstance(ref, dict):
            table = str(ref.get("table", ref.get("t", ref.get("type", "")))).lower()
            try:
                row_id = int(ref.get("id", ref.get("row_id", 0)) or 0)
            except (TypeError, ValueError):
                row_id = 0
            if not row_id:
                continue
            if "media" in table:
                out.append(("media", row_id))
            elif "llm" in table:
                out.append(("llm", row_id))
            continue
        try:
            row_id = int(ref or 0)
        except (TypeError, ValueError):
            row_id = 0
        if not row_id:
            continue
        if hint_media and not hint_llm:
            out.append(("media", row_id))
        elif hint_llm and not hint_media:
            out.append(("llm", row_id))
        else:
            out.extend((("media", row_id), ("llm", row_id)))
    return out


def _usage_call_evidence(
    ce_rows: list[Any],
) -> tuple[
    dict[tuple[str, int], Any],
    dict[tuple[str, int], Any],
    dict[tuple[str, int], Any],
]:
    """Карты «вызов → проводка»: списание, промо и снятый резерв."""
    settle: dict[tuple[str, int], Any] = {}
    promo: dict[tuple[str, int], Any] = {}
    release: dict[tuple[str, int], Any] = {}
    for entry in ce_rows:
        kind = str(getattr(entry, "kind", "") or "").lower()
        target = {"settle": settle, "promo": promo, "release": release}.get(kind)
        if target is None:
            continue
        for key in _usage_ref_targets(entry):
            target.setdefault(key, entry)
    return settle, promo, release


def _usage_parse_utc(raw: Any) -> datetime | None:
    """ISO/«ГГГГ-ММ-ДД ЧЧ:ММ:СС» → naive UTC (как хранится в БД)."""
    text = str(raw or "").strip()
    if not text:
        return None
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        try:
            dt = datetime.fromisoformat(text.replace(" ", "T"))
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def _usage_sidecar_ids(g: dict[str, Any]) -> set[str]:
    """Идентификаторы sidecar'а: id, job_id, имя файла и числа из raw_url."""
    ids: set[str] = set()
    for key in ("id", "job_id"):
        val = str(g.get(key) or "").strip()
        if val:
            ids.add(val)
            if val.startswith("gen-"):
                ids.add(val[4:])
    raw_url = str(g.get("raw_url") or "")
    ids.update(re.findall(r"\d{4,}", raw_url))
    path = str(g.get("path") or "")
    if path:
        stem = Path(path).stem
        if stem:
            ids.add(stem)
            if stem.startswith("gen-"):
                ids.add(stem[4:])
    return ids


def _usage_sidecar_matches_media(g: dict[str, Any], media_calls: list[Any]) -> bool:
    """Sidecar — тот же вызов, что уже пришёл из `media_calls`?

    Сначала точные id (`external_id`, id вызова, числа из raw_url). Если их
    нет — мягкое совпадение по времени (±15с), модели, провайдеру и проекту.
    Раньше сверяли только `job_id`/`id` с `external_id`, поэтому один и тот
    же вызов показывался дважды и удваивал «оценку».
    """
    ids = _usage_sidecar_ids(g)
    for mc in media_calls:
        if str(mc.id) in ids:
            return True
        if mc.external_id and str(mc.external_id) in ids:
            return True

    g_at = _usage_parse_utc(g.get("created_at") or g.get("started_at"))
    if g_at is None:
        return False
    g_model = _clean_model_name(str(g.get("model") or "unknown"))[0].lower()
    g_provider = str(g.get("provider") or "outsee").lower()
    raw_params = g.get("params")
    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
    raw_pid = params.get("project_id")
    try:
        g_pid = int(raw_pid) if raw_pid is not None else None
    except (TypeError, ValueError):
        g_pid = None
    for mc in media_calls:
        if mc.created_at is None:
            continue
        if g_pid is not None and (mc.project_id is None or int(mc.project_id) != g_pid):
            continue
        if _clean_model_name(str(mc.model or "unknown"))[0].lower() != g_model:
            continue
        if str(mc.provider or "outsee").lower() != g_provider:
            continue
        if abs((mc.created_at - g_at).total_seconds()) <= 15:
            return True
    return False


def _usage_sidecar_quote(g: dict[str, Any]) -> tuple[float, float]:
    """Смета sidecar'а: `quote.credits` / `quote.usd`. Нет сметы — (0, 0).

    `list_generation_files` не отдаёт quote, поэтому читаем рядом лежащий
    `.json` (только чтение). Выдуманные 500k/5M за «одну картинку» убраны:
    без сметы вызов не списан и не должен рисовать минус.
    """
    raw_quote = g.get("quote")
    quote: dict[str, Any] = raw_quote if isinstance(raw_quote, dict) else {}
    if not quote:
        path = str(g.get("path") or "")
        if path:
            try:
                side = Path(path).with_suffix(".json")
                meta = json.loads(side.read_text(encoding="utf-8"))
                raw_meta_quote = meta.get("quote")
                quote = raw_meta_quote if isinstance(raw_meta_quote, dict) else {}
            except (OSError, ValueError):
                quote = {}
    try:
        credits = float(quote.get("credits") or 0.0)
    except (TypeError, ValueError):
        credits = 0.0
    try:
        usd = float(quote.get("usd") or 0.0)
    except (TypeError, ValueError):
        usd = 0.0
    return credits, usd


@router.get("/billing/usage-history", response_model=UsageHistoryResponse)
async def usage_history(
    project_id: int | None = None,
    kind: str = "all",
    all_tenants: bool = False,
    limit: int = 100,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
) -> UsageHistoryResponse:
    """История расходов и использования всех моделей (изображения, видео, аудио, LLM)."""

    from sqlalchemy import func, or_, select

    from app.models import CreditAccount, CreditEntry, CreditHold, LlmCall, MediaCall, Project
    from app.services.credits import format_credits, price_micro
    from app.services.generation_storage import list_generation_files
    from app.services.studio_auth import current_is_admin
    from app.services.tenant import current_tenant
    from app.settings import settings

    tenant = current_tenant()
    is_admin = current_is_admin() or (tenant is None)

    if all_tenants and not is_admin:
        raise HTTPException(status_code=403, detail="Только администраторы могут просматривать общую историю")

    scope_all = bool(all_tenants and is_admin)

    # Получаем проекты арендатора для корректной фильтрации вызовов
    tenant_project_ids: list[int] = []
    if tenant is not None and not scope_all:
        p_rows = (await session.execute(select(Project.id).where(Project.tenant_id == tenant))).all()
        tenant_project_ids = [int(r[0]) for r in p_rows]

    # 1. Media calls (генерации изображений, видео, TTS)
    mc_query = select(MediaCall)
    if not scope_all and tenant is not None:
        conds = [MediaCall.tenant_id == tenant]
        if tenant_project_ids:
            conds.append(MediaCall.project_id.in_(tenant_project_ids))
        mc_query = mc_query.where(or_(*conds))
    if project_id is not None:
        mc_query = mc_query.where(MediaCall.project_id == project_id)
    mc_query = mc_query.order_by(MediaCall.created_at.desc())
    mc_rows = (await session.execute(mc_query)).scalars().all()

    # 2. LLM calls (текстовые модели)
    llm_query = select(LlmCall)
    if not scope_all and tenant is not None:
        conds = [LlmCall.tenant_id == tenant]
        if tenant_project_ids:
            conds.append(LlmCall.project_id.in_(tenant_project_ids))
        llm_query = llm_query.where(or_(*conds))
    if project_id is not None:
        llm_query = llm_query.where(LlmCall.project_id == project_id)
    llm_query = llm_query.order_by(LlmCall.created_at.desc())
    llm_rows = (await session.execute(llm_query)).scalars().all()

    # 3. Credit entries (проводки, купоны, списания)
    ce_query = select(CreditEntry)
    if not scope_all and tenant is not None:
        ce_query = ce_query.where(CreditEntry.tenant_id == tenant)
    if project_id is not None:
        ce_query = ce_query.where(CreditEntry.project_id == project_id)
    ce_query = ce_query.order_by(CreditEntry.created_at.desc())
    ce_rows = (await session.execute(ce_query)).scalars().all()

    # 4. Create workspace генерации (sidecar файлы на диске)
    create_gens: list[dict[str, Any]] = []
    if project_id is None:
        try:
            create_gens = list_generation_files(kind="all", limit=200, import_legacy=False)
        except Exception:
            create_gens = []

    # Агрегаты по моделям
    models_dict: dict[str, dict[str, Any]] = {}
    recent_entries: list[RecentUsageEntry] = []
    owner_mode = tenant is None
    accounts_on = bool(getattr(settings, "accounts_enabled", False))
    settle_refs, promo_refs, release_refs = _usage_call_evidence(list(ce_rows))

    # Сначала собираем все вызовы, потом размечаем их по леджеру: списание
    # относится к конкретным строкам, а не ко всей оценке журнала.
    call_records: list[dict[str, Any]] = []
    for mc in mc_rows:
        raw_model, display_name = _clean_model_name(mc.model or "unknown")
        m_kind = (mc.kind or "image").lower()
        if m_kind == "tts":
            m_kind = "audio"
        # Себестоимость может быть неизвестна (`unpriced`): не врём нулём —
        # admin увидит «—», а не «$0.00, значит бесплатно».
        cost_val = None if mc.unpriced else float(mc.cost_usd or 0.0)
        est_micro = price_micro(cost_val) if cost_val and cost_val > 0 else 0
        ref = ("media", int(mc.id))
        call_records.append(
            {
                "table": "media",
                "id": f"mc-{mc.id}",
                "kind": m_kind,
                "raw_model": raw_model,
                "display_name": display_name,
                "provider": mc.provider or "outsee",
                "cost_val": cost_val,
                "unpriced": bool(mc.unpriced) or cost_val is None,
                "est_micro": est_micro,
                "ok": mc.result == "ok",
                "created_at": mc.created_at.isoformat() if mc.created_at else "",
                "duration_sec": int(mc.duration_ms / 1000) if mc.duration_ms else None,
                "units": round(float(mc.units or 0.0), 1),
                "unit": mc.unit or "",
                "settle_ce": settle_refs.get(ref),
                "promo_ce": promo_refs.get(ref),
                "release_ce": release_refs.get(ref),
            }
        )

    for llm in llm_rows:
        raw_model, display_name = _clean_model_name(llm.served_model or llm.model or "unknown-llm")
        # NULL = цена неизвестна (миграция 0018), ноль = реально бесплатный вызов.
        cost_val = float(llm.cost_usd) if llm.cost_usd is not None else None
        est_micro = price_micro(cost_val) if cost_val and cost_val > 0 else 0
        tokens = int(llm.total_tokens or ((llm.prompt_tokens or 0) + (llm.completion_tokens or 0)))
        ref = ("llm", int(llm.id))
        call_records.append(
            {
                "table": "llm",
                "id": f"llm-{llm.id}",
                "kind": "llm",
                "raw_model": raw_model,
                "display_name": display_name,
                "provider": "relay",
                "cost_val": cost_val,
                "unpriced": cost_val is None,
                "est_micro": est_micro,
                "ok": llm.result == "ok",
                "created_at": llm.created_at.isoformat() if llm.created_at else "",
                "duration_sec": int(llm.duration_ms / 1000) if llm.duration_ms else None,
                "units": float(tokens),
                "unit": "tokens",
                "tokens": tokens,
                "settle_ce": settle_refs.get(ref),
                "promo_ce": promo_refs.get(ref),
                "release_ce": release_refs.get(ref),
            }
        )

    # Одна проводка `settle` может ссылаться на несколько вызовов. Делим
    # фактическую сумму проводки между ними (пропорционально оценке, с
    # точным остатком) — так сумма строк не разойдётся с леджером.
    settle_groups: dict[int, list[dict[str, Any]]] = {}
    for rec in call_records:
        ce = rec["settle_ce"]
        if ce is not None:
            settle_groups.setdefault(id(ce), []).append(rec)
    for group in settle_groups.values():
        ce = group[0]["settle_ce"]
        actual = abs(int(ce.delta_micro or 0))
        if len(group) == 1:
            group[0]["charged_micro"] = actual
            continue
        estimates = [int(r["est_micro"]) for r in group]
        total_est = sum(estimates)
        remaining = actual
        for i, rec in enumerate(group):
            if i == len(group) - 1:
                alloc = remaining
            elif total_est > 0:
                alloc = min(remaining, int(round(actual * estimates[i] / total_est)))
            else:
                alloc = min(remaining, actual // len(group))
            rec["charged_micro"] = alloc
            remaining -= alloc

    def _classify(rec: dict[str, Any]) -> tuple[bool, str, bool, int]:
        """(charged, reason, free, micro) — списано ли вызов и почему."""
        if not rec["ok"]:
            return False, "not_charged_error", False, 0
        if rec["settle_ce"] is not None:
            return True, "charged", False, int(rec.get("charged_micro") or 0)
        if rec["release_ce"] is not None:
            return False, "not_charged_released", False, 0
        if rec["promo_ce"] is not None:
            return False, "free_tier", True, 0
        if owner_mode:
            return False, "not_charged_owner", False, 0
        if is_admin and accounts_on:
            return False, "not_charged_unlimited", False, 0
        if rec["unpriced"]:
            return False, "not_charged_unpriced", False, 0
        return False, "not_charged_unlinked", False, 0

    for rec in call_records:
        charged, reason, free, micro = _classify(rec)
        raw_model = rec["raw_model"]
        display_name = rec["display_name"]
        m_kind = rec["kind"]
        key = f"{'llm' if rec['table'] == 'llm' else m_kind}:{raw_model}"
        entry = models_dict.setdefault(
            key,
            {
                "model": raw_model,
                "display_name": display_name,
                "kind": m_kind,
                "provider": rec["provider"],
                "calls": 0,
                "success_calls": 0,
                "error_calls": 0,
                "units": 0.0,
                "unit": rec["unit"],
                "credits_spent_micro": 0,
                "cost_usd": None,
            },
        )
        entry["calls"] += 1
        if rec["ok"]:
            entry["success_calls"] += 1
        else:
            entry["error_calls"] += 1
        entry["units"] += float(rec["units"] or 0.0)
        entry["credits_spent_micro"] += micro
        if rec["cost_val"] is not None:
            entry["cost_usd"] = (entry["cost_usd"] or 0.0) + rec["cost_val"]

        if rec["table"] == "llm":
            tokens = int(rec["tokens"])
            description = f"Текстовый запрос ({tokens:,} токенов)".replace(",", " ")
            units_label = f"{tokens:,} токенов".replace(",", " ")
        else:
            units_count = rec["units"]
            description = f"Генерация {m_kind} ({units_count} {_unit_label(m_kind, rec['unit'])})"
            units_label = f"{units_count} {_unit_label(m_kind, rec['unit'])}"

        recent_entries.append(
            RecentUsageEntry(
                id=rec["id"],
                created_at=rec["created_at"],
                kind=m_kind,
                model=display_name,
                provider=rec["provider"],
                description=description,
                units_label=units_label,
                credits_delta=f"-{format_credits(micro, rounding='up')}" if micro > 0 else "0",
                credits_delta_micro=-micro,
                cost_usd=rec["cost_val"] if is_admin else None,
                status="ok" if rec["ok"] else "error",
                duration_sec=rec["duration_sec"],
                preview_url=None,
                charged=charged,
                charge_reason=reason,
                free=free,
            )
        )

    for g in create_gens:
        # Тот же вызов уже пришёл из media_calls — не показываем его дважды.
        if _usage_sidecar_matches_media(g, list(mc_rows)):
            continue
        jid = str(g.get("job_id") or "")
        gid = str(g.get("id") or "").removeprefix("gen-")

        raw_model, display_name = _clean_model_name(str(g.get("model") or "unknown"))
        m_kind = str(g.get("kind") or "image").lower()
        key = f"{m_kind}:{raw_model}"

        cr_quote, usd_quote = _usage_sidecar_quote(g)
        quoted = cr_quote > 0 or usd_quote > 0
        sidecar_cost = usd_quote if usd_quote > 0 else None
        is_ok = g.get("status") == "done"

        if not is_ok:
            reason = "not_charged_error"
        elif owner_mode:
            reason = "not_charged_owner"
        elif is_admin and accounts_on:
            reason = "not_charged_unlimited"
        elif not quoted:
            reason = "not_charged_unpriced"
        else:
            reason = "not_charged_unlinked"

        entry = models_dict.setdefault(
            key,
            {
                "model": raw_model,
                "display_name": display_name,
                "kind": m_kind,
                "provider": g.get("provider") or "kie",
                "calls": 0,
                "success_calls": 0,
                "error_calls": 0,
                "units": 0.0,
                "unit": "item",
                "credits_spent_micro": 0,
                "cost_usd": None,
            },
        )
        entry["calls"] += 1
        if is_ok:
            entry["success_calls"] += 1
        else:
            entry["error_calls"] += 1
        entry["units"] += 1.0
        if sidecar_cost is not None:
            entry["cost_usd"] = (entry["cost_usd"] or 0.0) + sidecar_cost

        prompt_str = str(g.get("prompt") or "")[:70]
        desc = f"Генерация {m_kind}: «{prompt_str}…»" if prompt_str else f"Генерация {m_kind} (Create)"
        g_at = _usage_parse_utc(g.get("created_at") or g.get("started_at"))
        created_at = g_at.isoformat() if g_at else str(g.get("created_at") or g.get("started_at") or "")
        recent_entries.append(
            RecentUsageEntry(
                id=f"gen-{gid or jid}",
                created_at=created_at,
                kind=m_kind,
                model=display_name,
                provider=g.get("provider") or "kie",
                description=desc,
                units_label="1 кадр" if m_kind == "image" else ("1 клип" if m_kind == "video" else "1 трек"),
                credits_delta="0",
                credits_delta_micro=0,
                cost_usd=sidecar_cost if is_admin else None,
                status="ok" if is_ok else "error",
                duration_sec=g.get("elapsed_sec"),
                preview_url=g.get("preview_url"),
                charged=False,
                charge_reason=reason,
                free=False,
            )
        )

    # 4. Проводки купонов / пополнений / списаний
    for ce in ce_rows:
        if ce.kind == "topup":
            recent_entries.append(
                RecentUsageEntry(
                    id=f"ce-{ce.id}",
                    created_at=ce.created_at.isoformat() if ce.created_at else "",
                    kind="topup",
                    model="Купон / Пополнение",
                    provider="studio",
                    description=ce.memo or "Пополнение баланса",
                    units_label="баланс",
                    credits_delta=f"+{format_credits(int(ce.delta_micro), rounding='down')}",
                    credits_delta_micro=int(ce.delta_micro),
                    cost_usd=None,
                    status="ok",
                    duration_sec=None,
                    preview_url=None,
                )
            )
        elif ce.kind == "promo":
            recent_entries.append(
                RecentUsageEntry(
                    id=f"ce-{ce.id}",
                    created_at=ce.created_at.isoformat() if ce.created_at else "",
                    kind="promo",
                    model="Бесплатный уровень",
                    provider="studio",
                    description=ce.memo or "Бесплатный шаг конвейера",
                    units_label="промо",
                    credits_delta="0",
                    credits_delta_micro=0,
                    cost_usd=float(ce.cost_usd) if (is_admin and ce.cost_usd is not None) else None,
                    status="ok",
                    duration_sec=None,
                    preview_url=None,
                )
            )

    # Фильтрация по kind если запрошено (кроме all)
    target_kind = kind.lower().strip()
    if target_kind and target_kind != "all":
        models_filtered = [v for v in models_dict.values() if v["kind"] == target_kind]
        recent_filtered = [r for r in recent_entries if r.kind == target_kind]
    else:
        models_filtered = list(models_dict.values())
        recent_filtered = recent_entries

    # Сортировка: модели по сумме кредитов, операции по дате (свежие сверху)
    models_sorted = sorted(models_filtered, key=lambda m: m["credits_spent_micro"], reverse=True)
    recent_sorted = sorted(recent_filtered, key=lambda r: r.created_at, reverse=True)

    # Итоговые агрегаты
    by_kind_map: dict[str, KindSummaryItem] = {
        k: KindSummaryItem(kind=k, calls=0, credits="0", credits_micro=0, cost_usd=None)
        for k in ("image", "video", "audio", "llm")
    }

    total_spent_micro = 0
    total_cost_usd = 0.0
    cost_known = False

    for m in models_dict.values():
        k = m["kind"]
        if k in by_kind_map:
            by_kind_map[k].calls += m["calls"]
            by_kind_map[k].credits_micro += m["credits_spent_micro"]
            if is_admin and m["cost_usd"] is not None:
                by_kind_map[k].cost_usd = round((by_kind_map[k].cost_usd or 0.0) + m["cost_usd"], 4)

        total_spent_micro += m["credits_spent_micro"]
        if m["cost_usd"] is not None:
            total_cost_usd += m["cost_usd"]
            cost_known = True

    for item in by_kind_map.values():
        item.credits = format_credits(item.credits_micro, rounding="up")

    models_out = [
        ModelUsageItem(
            model=m["model"],
            display_name=m["display_name"],
            kind=m["kind"],
            provider=m["provider"],
            calls=m["calls"],
            success_calls=m["success_calls"],
            error_calls=m["error_calls"],
            units=round(m["units"], 2),
            unit_label=_unit_label(m["kind"], m["unit"]),
            credits_spent=format_credits(m["credits_spent_micro"], rounding="up"),
            credits_spent_micro=m["credits_spent_micro"],
            cost_usd=round(m["cost_usd"], 4) if (is_admin and m["cost_usd"] is not None) else None,
        )
        for m in models_sorted
    ]

    # Фактические суммы — по проводкам леджера (как /billing/ledger), а не по
    # оценке журналов: иначе ошибки/бесплатные шаги/несвязанные вызовы снова
    # превращаются в фантомные «списания».
    ledger_spent_micro = -sum(
        int(c.delta_micro or 0) for c in ce_rows if c.kind in ("settle", "refund", "adjust")
    )
    topup_micro = sum(int(c.delta_micro or 0) for c in ce_rows if c.kind == "topup")
    promo_micro = sum(int(c.delta_micro or 0) for c in ce_rows if c.kind == "promo")
    release_hold_ids = [c.hold_id for c in ce_rows if c.kind == "release" and c.hold_id]
    released_micro = 0
    if release_hold_ids:
        released_micro = int(
            (
                await session.execute(
                    select(func.coalesce(func.sum(CreditHold.amount_micro), 0)).where(
                        CreditHold.id.in_(release_hold_ids)
                    )
                )
            ).scalar_one()
        )

    if scope_all:
        balance_micro = int(
            (
                await session.execute(
                    select(func.coalesce(func.sum(CreditAccount.balance_micro), 0))
                )
            ).scalar_one()
        )
        held_micro = int(
            (
                await session.execute(
                    select(func.coalesce(func.sum(CreditHold.amount_micro), 0)).where(
                        CreditHold.state == "held"
                    )
                )
            ).scalar_one()
        )
    elif owner_mode:
        from app.web.routers.crypto_payments import _OWNER_TENANT

        owner_ids = [_OWNER_TENANT, _OWNER_TENANT.replace("-", "")]
        balance_micro = int(
            (
                await session.execute(
                    select(func.coalesce(func.sum(CreditAccount.balance_micro), 0)).where(
                        CreditAccount.tenant_id.in_(owner_ids)
                    )
                )
            ).scalar_one()
        )
        held_micro = int(
            (
                await session.execute(
                    select(func.coalesce(func.sum(CreditHold.amount_micro), 0)).where(
                        CreditHold.tenant_id.in_(owner_ids), CreditHold.state == "held"
                    )
                )
            ).scalar_one()
        )
    else:
        balance_micro = int(
            (
                await session.execute(
                    select(func.coalesce(func.sum(CreditAccount.balance_micro), 0)).where(
                        CreditAccount.tenant_id == tenant
                    )
                )
            ).scalar_one()
        )
        held_micro = int(
            (
                await session.execute(
                    select(func.coalesce(func.sum(CreditHold.amount_micro), 0)).where(
                        CreditHold.tenant_id == tenant, CreditHold.state == "held"
                    )
                )
            ).scalar_one()
        )

    paged_recent = recent_sorted[offset : offset + max(1, min(limit, 500))]

    return UsageHistoryResponse(
        summary=UsageSummary(
            total_spent_credits=format_credits(total_spent_micro, rounding="up"),
            total_spent_micro=total_spent_micro,
            total_cost_usd=round(total_cost_usd, 4) if (is_admin and cost_known) else None,
            by_kind=by_kind_map,
            spent_micro=ledger_spent_micro,
            spent_credits=format_credits(ledger_spent_micro, rounding="down"),
            topup_micro=topup_micro,
            topup_credits=format_credits(topup_micro, rounding="down"),
            promo_micro=promo_micro,
            promo_credits=format_credits(promo_micro, rounding="down"),
            released_micro=released_micro,
            released_credits=format_credits(released_micro, rounding="down"),
            balance_micro=balance_micro,
            balance_credits=format_credits(balance_micro, rounding="down"),
            held_micro=held_micro,
            held_credits=format_credits(held_micro, rounding="down"),
        ),
        models=models_out,
        recent=paged_recent,
        is_admin=is_admin,
    )
