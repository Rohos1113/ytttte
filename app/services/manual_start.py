"""Ручной старт (▶ человека) — одна точка снятия блокировок политики падений.

Правило владельца: если человек сам нажал «Запустить» у ноды, она обязана
стартовать. Сон после ошибок (``step_failure.sleep_until``) и исчерпанные
ретраи (``abandoned_at``) ручной запуск снимает, счётчик падений именно
этого шага начинает новый отсчёт. Счётчики других шагов остаются — они
статистика, а не блокировка.

Кто зовёт (только ручные входы):
  * ``project_steps.start_step(explicit_ui_start=True)`` — ▶ ноды на канвасе и
    кнопки шагов (``POST /projects/{id}/steps/{code}/run``);
  * ``project_control.resume_project(manual=True)`` — «Продолжить» / снять
    паузу (``POST /projects/{id}/resume`` и ``/continue`` от человека);
  * ``finish_missing`` — «доделка» недостающих кадров;
  * ``managed_launch`` — управляемый запуск ноды из панели.

Кто НЕ зовёт (авто-режим политику уважает как раньше): воркер
(``main._run_worker_loop``), ``auto_advance``, ``gen_queue``,
``maybe_resume_after_sleep``. Их поведение этим модулем не меняется.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from loguru import logger

from app.models import Project, ProjectStatus

#: Мета-ключи аудита: когда и какой шаг человек запустил руками, сколько раз.
MANUAL_START_AT_KEY = "manual_start_at"
MANUAL_START_STEP_KEY = "manual_start_step"
MANUAL_STARTS_KEY = "manual_starts"

#: Признаки исчерпания ретраев: пока они лежат в ``step_failure``,
#: авто-решения считают шаг мёртвым (``is_retry_exhausted``).
_EXHAUSTED_KEYS = ("abandoned_at", "abandoned_reason", "abandoned_threshold")


def release_failure_policy_hold(
    project: Project,
    *,
    running_key: str | None = None,
    manual: bool = True,
) -> list[str]:
    """Снять с проекта блокировки политики падений перед ручным запуском.

    ``running_key`` — running-статус шага, который человек запускает: счётчик
    падений именно этого шага обнуляется, у остальных остаётся.

    ``manual=False`` — старый узкий режим (только сон и счётчик шага), для
    нечеловеческих стартов: исчерпанные ретраи остаются в силе.

    Возвращает список снятых блокировок для лога; пустой — снимать было нечего.
    """
    meta: dict[str, Any] = dict(project.meta or {})
    raw = meta.get("step_failure")
    fs: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    cleared: list[str] = []

    if fs.pop("sleep_until", None) is not None:
        cleared.append("failure_sleep")

    if manual:
        if any(key in fs for key in _EXHAUSTED_KEYS):
            cleared.append("failure_exhausted")
        for key in _EXHAUSTED_KEYS:
            fs.pop(key, None)
        if fs.pop("recovery_cycles", None) is not None:
            cleared.append("failure_cycles")

    key = str(running_key or "")
    totals = dict(fs.get("total_fails") or {})
    if key and key in totals:
        # Счётчик этого шага начинает новый отсчёт; прежнее значение остаётся
        # в истории для статистики и не мешает запуску.
        try:
            previous = int(totals.pop(key) or 0)
        except (TypeError, ValueError):
            previous = 0
        fs["total_fails"] = totals
        history = dict(fs.get("manual_start_reset_counts") or {})
        history[key] = previous
        fs["manual_start_reset_counts"] = history
        cleared.append(f"failure_counter:{key}")

    # Ручной ▶ img_pr после починки данных сцен — снять стоп «нет исходных данных».
    if key == ProjectStatus.generating_image_prompts.value and fs.pop("img_pr_no_source", None) is not None:
        cleared.append("img_pr_no_source")

    if not cleared:
        return []

    fs[MANUAL_START_AT_KEY] = datetime.now(UTC).isoformat()
    fs[MANUAL_START_STEP_KEY] = key or None
    try:
        starts = int(fs.get(MANUAL_STARTS_KEY) or 0)
    except (TypeError, ValueError):
        starts = 0
    fs[MANUAL_STARTS_KEY] = starts + 1
    meta["step_failure"] = fs
    project.meta = meta
    logger.info(
        "[#{}] ручной запуск{}: сняты блокировки политики падений: {}",
        project.id,
        f" ({key})" if key else "",
        ", ".join(cleared),
    )
    return cleared
