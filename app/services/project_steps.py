"""Запуск шагов пайплайна без Telegram (из веб-API)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Project, ProjectStatus
from app.orchestrator.pipeline_steps import step_by_code, step_by_running_status
from app.services.chatgpt_xlsx import purge_tmp_gpt_for_step
from app.services.mass_factory import assert_not_factory_template_for_generation
from app.services.project_state import is_running_status
from app.services.reset_step import _WRAPPER_TO_CODES, clear_step_outputs_for_rerun
from app.services.step_cancel import clear_stop


def list_step_codes() -> list[dict[str, str]]:
    """Краткий каталог шагов для UI."""
    from app.orchestrator.pipeline_steps import steps_for

    out: list[dict[str, str]] = []
    for st in steps_for(None):
        out.append(
            {
                "code": st.code,
                "label": st.title,
                "running_status": st.running_status.value,
                "ready_status": st.ready_status.value,
            }
        )
    return out


async def _clear_logic_on_full_restart(
    session: AsyncSession, project: Project, step_code: str, node_key: str | None, force_wipe: bool | None
) -> None:
    if force_wipe is not True or step_code != "excel_gpt" or not node_key:
        return
    from app.services.plan_cinema.nodes import plan_cinema_node_spec

    spec = plan_cinema_node_spec(node_key)
    if spec is None or spec.kind != "logic":
        return
    from app.services.plan_cinema.apply import load_scenes

    for frame in await load_scenes(session, project):
        attrs = dict(frame.attrs or {})
        if "логика_сцены" in attrs:
            attrs.pop("логика_сцены")
            frame.attrs = attrs
    await session.flush()


MANUAL_QUEUE_KEY = "queued_manual_start"
#: Проекты с отложенным ручным ▶ — чтобы воркер поднял их сразу после
#: завершения текущего шага, даже когда статус уже *_ready.
QUEUED_START_IDS: set[int] = set()
#: Шаги, которые рисуют картинки. Повторный ▶ по ним во время уже идущей
#: генерации ставится в очередь: три перегенерации подряд не должны убивать
#: первую картинку и не должны терять уже снятые версии.
_IMAGE_GENERATION_STEPS = frozenset({"hero", "loc", "bg", "items", "img"})


def _now_iso() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="seconds")


def manual_start_is_busy(project: Project, step_code: str, node_key: str | None = None) -> bool:
    """Check the live target before request options can replace its active key."""
    if not is_running_status(project.status):
        # Статус мог откатиться после STOP, а старый advance-таск ещё
        # отменяется в памяти. Раньше такой запуск проходил мимо очереди:
        # NodeRun создавался, но воркер минутами писал «шаг уже выполняется».
        # Пока старая задача жива, ручной старт должен идти как параллельный
        # либо в очередь, а не подменять статус и висеть в 0%.
        from app.services.step_cancel import is_advance_active

        return bool(is_advance_active(project.id))
    step = step_by_code(step_code)
    if step is None and step_code != "excel_gpt":
        return False
    target_status = step.running_status if step is not None else ProjectStatus.enriching_1
    if project.status is not target_status:
        return True
    if node_key:
        from app.services.excel_gpt_node import active_excel_gpt_node_key

        running_node = active_excel_gpt_node_key(project)
        return bool(running_node) and str(running_node) != str(node_key)
    return False


def queue_manual_start(
    project: Project,
    step_code: str,
    *,
    node_key: str | None = None,
    force_wipe: bool | None = None,
    mode: str = "resume",
    only_node: bool = False,
    waiting_step: str | None = None,
    meta_patch: dict[str, Any] | None = None,
    keep_chat_owner: bool = False,
) -> None:
    """Отложить ручной ▶ до конца текущего шага вместо остановки старой ноды."""
    meta = dict(project.meta or {}) if isinstance(project.meta, dict) else {}
    meta[MANUAL_QUEUE_KEY] = {
        "step_code": str(step_code),
        "node_key": node_key,
        "force_wipe": force_wipe,
        "mode": mode,
        "only_node": bool(only_node),
        "waiting_step": waiting_step,
        "queued_at": _now_iso(),
        "meta_patch": meta_patch,
        "keep_chat_owner": keep_chat_owner,
    }
    project.meta = meta
    QUEUED_START_IDS.add(int(getattr(project, "id", 0) or 0))
    try:
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(project, "meta")
    except Exception:  # noqa: BLE001 — не ORM-объект в тестах
        pass


def pop_queued_manual_start(project: Project) -> dict[str, Any] | None:
    """Снять отложенный ▶ из meta: он выполняется ровно один раз."""
    if not isinstance(project.meta, dict):
        return None
    queued = project.meta.get(MANUAL_QUEUE_KEY)
    if not isinstance(queued, dict):
        return None
    meta = dict(project.meta)
    meta.pop(MANUAL_QUEUE_KEY, None)
    project.meta = meta
    QUEUED_START_IDS.discard(int(getattr(project, "id", 0) or 0))
    try:
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(project, "meta")
    except Exception:  # noqa: BLE001
        pass
    return queued


async def start_queued_manual_start(session: AsyncSession, project: Project) -> str | None:
    """Запустить отложенный ручной ▶, когда текущий шаг уже не выполняется."""
    if is_running_status(project.status):
        return None
    queued = pop_queued_manual_start(project)
    if queued is None:
        return None
    step_code = str(queued.get("step_code") or "")
    node_key = queued.get("node_key")
    meta = dict(project.meta or {})
    for key, value in (queued.get("meta_patch") or {}).items():
        if value is None:
            meta.pop(key, None)
        else:
            meta[key] = value
    if queued.get("only_node") and node_key:
        meta["excel_gpt_stop_after_key"] = node_key
    if queued.get("force_wipe") is True and node_key and step_code == "excel_gpt":
        from app.services.excel_gpt_node import wipe_node_outputs

        meta["active_excel_gpt_node_key"] = str(node_key)
        project.meta = meta
        await wipe_node_outputs(session, project, str(node_key))
    else:
        project.meta = meta
    try:
        status = await start_step(
            session,
            project,
            step_code,
            node_key=node_key,
            force_wipe=queued.get("force_wipe"),
            explicit_ui_start=True,
            keep_chat_owner=bool(queued.get("keep_chat_owner")),
        )
    except ValueError as exc:
        logger.warning(
            "[#{}] отложенный ▶ {} не запустился: {}", project.id, step_code, exc
        )
        return None
    logger.info(
        "[#{}] отложенный ручной ▶ запущен: {} node={}", project.id, step_code, node_key
    )
    return status.value


async def _preempt_running_for_manual_start(
    session: AsyncSession,
    project: Project,
    target_running: ProjectStatus,
    *,
    keep_chat_owner: bool = False,
) -> None:
    """Остановить текущий running-шаг без user_stop — сразу стартуем другой."""
    if not is_running_status(project.status) or project.status is target_running:
        return
    from app.services.project_control import clear_user_stop_gate
    from app.services.run_sync import stop_active_running_node
    from app.services.step_cancel import clear_stop, kill_active_generation
    from app.services.xlsx_flow_locks import clear_xlsx_flow_locks

    prev = project.status
    kill_active_generation(project.id, reason="preempt_other_step")
    clear_xlsx_flow_locks(project.id)
    await stop_active_running_node(session, project)
    clear_stop(project.id)
    clear_user_stop_gate(project, by_human=not keep_chat_owner)
    step = step_by_running_status(prev)
    if step is not None and step.requires is not None:
        project.status = step.requires
    await session.flush()
    logger.info(
        "[#{}] start_step: preempt {} → {} перед ручным стартом {}",
        project.id,
        prev.value,
        project.status.value,
        target_running.value,
    )


async def start_step(
    session: AsyncSession,
    project: Project,
    step_code: str,
    *,
    node_key: str | None = None,
    skip_queue_guard: bool = False,
    require_node_fsm: bool = False,
    explicit_ui_start: bool = False,
    force_wipe: bool | None = None,
    keep_chat_owner: bool = False,
    queue_if_busy: bool = False,
) -> ProjectStatus:
    """Перевести проект в running-статус шага — воркер подхватит.

    ``keep_chat_owner``: ▶ дал чат (слой действий), номер очереди чата остаётся за ним —
    аварийный стоп чата его снимет. Только ▶ человека переводит номер к человеку.

    ``force_wipe`` — режим ▶ из студии (перенос форка 2026-09, 052db0b1):
    None — как раньше (полный wipe только для явного ▶ img_pr), True —
    полный перезапуск шага, False — мягкий догон недостающих кадров.
    """
    # Ноды «Работа с GPT» с маркером data.sd_agent — scene-агенты: их ▶
    # приходит как excel_gpt (таков тип ноды), но гоняется шагами
    # scene_d/scene_asm, а не enrich-слотами.
    if step_code == "excel_gpt" and node_key:
        try:
            from app.services.canvas_graph import canvas_graph_from_meta
            from app.services.excel_gpt_node import (
                SCENE_AGENT_ASSEMBLER,
                sd_agent_marker,
            )

            cg = canvas_graph_from_meta(project.meta if isinstance(project.meta, dict) else {})
            for n in (cg or {}).get("nodes") or []:
                if str(n.get("id") or "") != str(node_key):
                    continue
                marker = sd_agent_marker(n)
                if marker:
                    step_code = "scene_asm" if marker == SCENE_AGENT_ASSEMBLER else "scene_d"
                break
        except Exception:  # noqa: BLE001
            logger.debug(
                "[#{}] start_step: sd_agent reroute по node_key failed",
                project.id,
                exc_info=True,
            )
    # Studio/явный UI: очередь и «уже running» не блокируют — preempt + старт.
    if explicit_ui_start:
        skip_queue_guard = True
        from app.services.mass_factory import mass_parent_id
        from app.services.project_control import (
            clear_auto_await_manual_start,
            clear_mass_family_halt,
            clear_user_stop_gate,
        )
        from app.services.sidebar_layout import clear_gen_queue_halted

        clear_user_stop_gate(project, by_human=not keep_chat_owner)
        clear_auto_await_manual_start(project)
        # auto_mode здесь НЕ включаем: тумблер «Автозапуск шагов» — только
        # ручной. Ручной ▶ запускает один шаг; цепочка — лишь при включённом
        # тумблере (иначе ноды, которые гоняют вручную по очереди, убегали бы
        # дальше сами).
        # Явный ▶ снимает глобальный halt очереди и family-halt родителя.
        clear_gen_queue_halted(reason=f"start_step #{project.id}")
        parent_id = mass_parent_id(project)
        if parent_id is not None:
            parent = await session.get(Project, parent_id)
            if parent is not None:
                clear_mass_family_halt(parent)
    else:
        # Любой старт шага (очередь / цепочка) тоже снимает «ждать ▶».
        from app.services.project_control import clear_auto_await_manual_start

        clear_auto_await_manual_start(project)
    if not skip_queue_guard:
        from app.services.gen_queue import assert_can_start_in_queue

        await assert_can_start_in_queue(session, project)
    step = step_by_code(step_code)
    if step is None and step_code == "excel_gpt":
        from app.orchestrator.pipeline_steps import StepDef

        step = StepDef(
            -1,
            "excel_gpt",
            "Доп работа с Excel",
            ProjectStatus.enriching_1,
            ProjectStatus.enrich_1_ready,
            ProjectStatus.hero_ready,
        )
    if step is None:
        raise ValueError(f"unknown step code: {step_code}")
    assert_not_factory_template_for_generation(project)

    # Ручной ▶ по другой ноде НЕ убивает работающую ноду: она ставится в
    # очередь и стартует сразу после её завершения. Параллельность задаёт
    # число одновременных шагов (проектов), а не право терять чужой прогресс.
    busy_other_step = is_running_status(project.status) and project.status is not step.running_status
    busy_other_node = False
    if is_running_status(project.status) and node_key:
        try:
            from app.services.excel_gpt_node import active_excel_gpt_node_key

            running_node = active_excel_gpt_node_key(project)
        except Exception:  # noqa: BLE001
            running_node = None
        busy_other_node = bool(running_node) and str(running_node) != str(node_key)
    same_image_step_busy = bool(
        queue_if_busy
        and explicit_ui_start
        and is_running_status(project.status)
        and project.status is step.running_status
        and step_code in _IMAGE_GENERATION_STEPS
    )
    if queue_if_busy and explicit_ui_start and (
        busy_other_step or busy_other_node or same_image_step_busy
    ):
        queue_manual_start(
            project,
            step_code,
            node_key=node_key,
            force_wipe=force_wipe,
            waiting_step=project.status.value,
        )
        logger.info(
            "[#{}] start_step: {} поставлен в очередь после {}",
            project.id,
            node_key or step_code,
            project.status.value,
        )
        return project.status

    # Ручной ▶: убить хвост предыдущего GPT/xlsx (иначе worker видит
    # is_generation_active и не стартует split, а stale enrich дописывает
    # enrich_1_ready → reconcile ложно красит n_split в done).
    # НЕ request_stop: stop-файл → worker ложный ⏹ / user_stop mid-run.
    if explicit_ui_start:
        from app.services.step_cancel import kill_active_generation
        from app.services.xlsx_flow_locks import clear_xlsx_flow_locks

        kill_active_generation(project.id, reason="explicit_ui_start")
        clear_xlsx_flow_locks(project.id)

    if is_running_status(project.status) and project.status is not step.running_status:
        cur_step = step_by_running_status(project.status)
        same_family = cur_step is not None and cur_step.code == step_code
        if step_code == "excel_gpt":
            from app.services.excel_gpt_node import slot_from_running_status

            same_family = slot_from_running_status(project.status) is not None
        if explicit_ui_start and not same_family:
            if queue_if_busy:
                queue_manual_start(
                    project,
                    step_code,
                    node_key=node_key,
                    force_wipe=force_wipe,
                    waiting_step=project.status.value,
                )
                logger.info(
                    "[#{}] start_step: {} поставлен в очередь после {}",
                    project.id,
                    node_key or step_code,
                    project.status.value,
                )
                return project.status
            await _preempt_running_for_manual_start(
                session,
                project,
                step.running_status,
                keep_chat_owner=keep_chat_owner,
            )
        elif not explicit_ui_start:
            other_title = cur_step.title if cur_step is not None else project.status.value
            raise ValueError(
                f"сейчас выполняется «{other_title}» ({project.status.value}). "
                "Остановите ⏹ или дождитесь завершения."
            )

    # Ручной старт ранних шагов: сброс stale enrich/split meta + NodeRun
    # downstream → pending. Иначе канвас показывает ✅ на script/split и
    # recompute прыгает plan_ready → frames_ready.
    if explicit_ui_start and step_code in ("plan", "script", "split"):
        from app.services.project_state import clear_pipeline_progress_meta
        from app.services.run_sync import reset_nodes_from_step

        progress_cleared = clear_pipeline_progress_meta(project)
        if progress_cleared:
            logger.info(
                "[#{}] start_step {}: cleared progress meta {}",
                project.id,
                step_code,
                progress_cleared,
            )
        await reset_nodes_from_step(session, project.id, step_code)
        logger.info(
            "[#{}] start_step {}: reset NodeRuns from {} → pending",
            project.id,
            step_code,
            step_code,
        )

    # Per-agent перезапуск веера scene_design: сбросить чекпоинт ТОЛЬКО этого
    # агента (остальные возьмутся из чекпоинтов без GPT) + сборка → stale.
    # Два входа: шаги sd_char/sd_world/... ИЛИ scene_d с node_key ноды
    # sd_agent (кнопка ▶ на ноде агента на канвасе).
    from app.orchestrator.node_registry import SD_AGENT_STEP_CODES

    sd_agent_name = SD_AGENT_STEP_CODES.get(step_code)
    if sd_agent_name is None and step_code == "scene_d" and node_key:
        try:
            from app.services.canvas_graph import canvas_graph_from_meta
            from app.services.excel_gpt_node import (
                SCENE_AGENT_ASSEMBLER,
                sd_agent_marker,
            )

            cg = canvas_graph_from_meta(project.meta if isinstance(project.meta, dict) else {})
            for n in (cg or {}).get("nodes") or []:
                if str(n.get("id") or "") != str(node_key):
                    continue
                cand = sd_agent_marker(n)
                if cand and cand != SCENE_AGENT_ASSEMBLER:
                    sd_agent_name = cand
                break
        except Exception:  # noqa: BLE001
            logger.debug(
                "[#{}] start_step scene_d: agent resolve по node_key failed",
                project.id,
                exc_info=True,
            )
    if sd_agent_name:
        from app.services.scene_design import invalidate_agent
        from app.services.scene_design import runner as sd_runner

        invalidate_agent(project, sd_agent_name)
        # ▶ на одной ноде веера — GPT только для неё (не поднимать весь веер).
        sd_runner.set_only_agent(project, sd_agent_name)
        logger.info(
            "[#{}] start_step {}: чекпоинт агента {} сброшен (per-agent rerun)",
            project.id,
            step_code,
            sd_agent_name,
        )
    elif step_code in ("scene_d", "scene_asm"):
        from app.services.scene_design import runner as sd_runner

        sd_runner.clear_only_agent(project)

    if sd_agent_name or step_code in ("scene_d", "scene_asm"):
        # Нода сборщика на канвасе → pending (сборка устарела).
        try:
            from app.services.node_status_machine import reset_node_to_pending
            from app.services.run_sync import _workflow_run_with_nodes

            run = await _workflow_run_with_nodes(session, project.id)
            if run is not None:
                for nr in run.node_runs:
                    if nr.node_type == "sd_assemble" and nr.status.value == "done":
                        reset_node_to_pending(nr, project_id=project.id, initiator="ui_restart")
        except Exception:  # noqa: BLE001
            logger.debug(
                "[#{}] start_step {}: sd_assemble reset failed",
                project.id,
                step_code,
                exc_info=True,
            )

    # Ручной старт: порядок нод и data-guard не блокируют запуск.

    if step_code == "anim_pr":
        from sqlalchemy import select

        from app.models import Frame
        from app.models import ProjectStatus as _PS
        from app.services.animation_prompt_gpt import (
            count_animation_prompt_stats,
            scan_missing_animation_prompts_all,
        )
        from app.services.vision_check_loop import (
            clear_vision_check_meta,
            get_vision_kind,
            vision_check_loop_active,
        )

        # Ручной ▶ anim_pr — не тащим за собой scene vision-regen → картинки.
        if vision_check_loop_active(project) and get_vision_kind(project) == "scenes":
            clear_vision_check_meta(project)
            logger.info(
                "[#{}] start_step anim_pr: сброшен stale vision_check (scenes)",
                project.id,
            )

        # Ручной ▶: идём в generating_* (даже если промты уже есть); wipe — soft
        # (force_wipe=False ниже). Полный сброс промтов — reset_step.
        # Авто/очередь без missing — skip на ready (не прыгаем в video/images).
        if not explicit_ui_start:
            frames = (
                (
                    await session.execute(
                        select(Frame).where(Frame.project_id == project.id).order_by(Frame.number)
                    )
                )
                .scalars()
                .all()
            )
            frames = list(frames)
            missing_s1, missing_s2 = scan_missing_animation_prompts_all(project, frames)
            if not missing_s1 and not missing_s2:
                ready, xlsx_filled, with_image = count_animation_prompt_stats(project, frames)
                project.status = _PS.animation_prompts_ready
                project.updated_at = datetime.utcnow()
                await session.flush()
                logger.info(
                    "[#{}] start_step anim_pr: авто-пропуск — нечего генерировать "
                    "(plan R48 mirror={}, картинок={}, status={})",
                    project.id,
                    xlsx_filled,
                    with_image,
                    project.status.value,
                )
                return project.status

    clear_stop(project.id)
    from app.services.step_failure_policy import clear_failure_backoff_for_manual_start

    if clear_failure_backoff_for_manual_start(project, running_key=step.running_status.value):
        logger.info(
            "[#{}] start_step {}: снята пауза после ошибок (ручной запуск)",
            project.id,
            step_code,
        )

    # Excel → DB только через явный Import (excel_io), не на старте шага.

    # Отпечаток промта, с которым шаг реально пойдёт. В графе лежит только имя
    # варианта, а текст — в `prompts/` вне git: один и тот же JSON графа на
    # двух машинах даёт разные ролики, и заметить это было нечем. Здесь одна
    # точка на все шаги: запомнить хэш и сказать вслух, если он разошёлся с
    # прошлым прогоном узла. Воспроизводимости это ещё не даёт (тексты
    # переезжают в базу следующим шагом) — но объясняет, почему результат
    # поехал, не заставляя подозревать модель.
    try:
        from app.services.prompt_drift import note_prompt_used
        from app.services.prompt_library import STEP_FOLDERS, read_resolved_project_prompt

        if step_code in STEP_FOLDERS:
            _name, _path, _text, _src = read_resolved_project_prompt(project, step_code, node_key=node_key)
            note_prompt_used(
                project,
                node_key=str(node_key or step_code),
                step_code=step_code,
                variant=_name,
                text=_text,
            )
            await session.flush()
    except Exception:  # noqa: BLE001 — отпечаток не повод не запускать шаг
        logger.debug("[#{}] отпечаток промта {} не снят", project.id, step_code, exc_info=True)

    # Ноды «Работы с GPT» вне слотов 1..5 (data.slotOverflow — все проверки,
    # включая те, что приходят в штатной группе «Сцены: веер агентов») дают
    # slot=0, а running-статуса под такой слот не существует. Проверяем это
    # ЗДЕСЬ, до wipe: раньше `running_status_for_slot(0)` падал `KeyError: 0`
    # ниже по функции — уже после `clear_step_outputs_for_rerun`, и неудачный
    # старт стирал результат шага.
    if step_code == "excel_gpt" and node_key:
        from app.orchestrator.graph.planner import load_graph_for_project
        from app.services.excel_gpt_node import slot_index_from_node as _slot_of

        _graph = await load_graph_for_project(session, project)
        _node = _graph._by_id.get(str(node_key))
        if _node is not None and _slot_of(_node) == 0:
            # Группа plan_cinema ставит 9 нод одной цепочкой: в слоты 1..5 они не
            # влезают и помечены data.slotOverflow — штатный для группы режим
            # «запуск по node_key». Для них slot 0 поддержан: running-статус
            # берётся из _slot_status_pair (enriching_1), фактическая нода — из
            # meta.active_excel_gpt_node_key, а enrich_xlsx разводит pk_* своим
            # раннером. Остальные overflow-ноды (проверки scene-веера) остаются
            # под запретом: у них свой шаг.
            from app.services.plan_cinema.nodes import is_plan_cinema_node as _is_pk

            if not _is_pk(str(node_key)):
                raise ValueError(
                    f"excel_gpt: нода {node_key!r} стоит вне слотов доработки (1..5) и "
                    "не может быть запущена шагом — снимите у неё «вне слотов» "
                    "(data.slotOverflow) или поставьте на свободный слот"
                )

    for code in _WRAPPER_TO_CODES.get(step_code, [step_code]):
        purge_tmp_gpt_for_step(project, code)

    meta = dict(project.meta or {})
    stop_flags_cleared: list[str] = []
    if meta.pop("user_stop", None) is not None:
        stop_flags_cleared.append("user_stop")
    if meta.pop("mass_lane_user_stop", None) is not None:
        stop_flags_cleared.append("mass_lane_user_stop")
    if stop_flags_cleared:
        project.meta = meta
        logger.info(
            "[#{}] start_step {}: cleared {}",
            project.id,
            step_code,
            ", ".join(stop_flags_cleared),
        )
    try:
        # Soft ▶ anim_pr / img / video: не wipe готовые пачки.
        # Явный ▶ img_pr — всегда пересобрать промты (иначе skip «already in DB»).
        if force_wipe is None:
            force_wipe = bool(explicit_ui_start and step_code == "img_pr")
        # ▶ одной sd_agent-ноды: invalidate_agent уже сбросил чекпоинт.
        # Полный wipe scene_d удаляет meta.scene_design целиком — вместе с
        # only_agent → worker prepare без only_agent зажигает весь веер.
        if sd_agent_name and step_code == "scene_d":
            wiped = {}
            logger.info(
                "[#{}] start_step scene_d: skip full wipe (only_agent={})",
                project.id,
                sd_agent_name,
            )
        else:
            wiped = await clear_step_outputs_for_rerun(session, project, step_code, force_wipe=force_wipe)
        if wiped:
            logger.info(
                "[#{}] start_step {}: очищены выходы шага перед запуском: {} (force_wipe={})",
                project.id,
                step_code,
                list(wiped.keys()),
                force_wipe,
            )
    except Exception as e:  # noqa: BLE001
        logger.exception(
            "[#{}] start_step {}: не удалось очистить выходы шага: {}",
            project.id,
            step_code,
            e,
        )
    await _clear_logic_on_full_restart(session, project, step_code, node_key, force_wipe)
    if force_wipe is True and node_key:
        from app.services.plan_cinema.nodes import plan_cinema_node_spec

        spec = plan_cinema_node_spec(node_key)
        if spec is not None and spec.kind == "light":
            from app.services.plan_cinema.location_lights import invalidate_source_keys

            invalidated = invalidate_source_keys(project)
            logger.info(
                "[#{}] start_step light: сброшен кэш профилей света ({}) для {}",
                project.id,
                invalidated,
                node_key,
            )
    # only_agent обязан пережить clear_step_outputs (wipe scene_d).
    if sd_agent_name:
        from app.services.scene_design import runner as sd_runner

        sd_runner.set_only_agent(project, sd_agent_name)
    running_status = step.running_status
    # Явный node_key обязан побеждать `meta.active_excel_gpt_node_key` на любом
    # коде шага, а не только на «excel_gpt». Раньше при `enrich_1..5` ключ молча
    # выбрасывался, а `enrich_xlsx` брал узел из протухшей meta: запрошенный
    # слот 2 (`n_check_images`) исполнялся как `n_check_hero` — оплаченная
    # vision-проверка не по адресу, без ошибки и предупреждения.
    if step_code != "excel_gpt" and node_key and str(step_code).startswith("enrich_"):
        meta = dict(project.meta or {})
        if meta.get("active_excel_gpt_node_key") != str(node_key):
            meta["active_excel_gpt_node_key"] = str(node_key)
            project.meta = meta
            await session.flush()
            logger.info(
                "[#{}] start_step {}: активная нода → {} (явный node_key)",
                project.id,
                step_code,
                node_key,
            )
    if step_code == "excel_gpt":
        from app.orchestrator.graph.planner import load_graph_for_project
        from app.services.excel_gpt_node import (
            EXCEL_GPT_NODE_TYPE,
            running_status_for_slot,
            slot_index_from_node,
        )

        meta = dict(project.meta or {})
        graph = await load_graph_for_project(session, project)
        nk = str(node_key or meta.get("active_excel_gpt_node_key") or "")
        if not nk:
            excel_keys = [
                k for k, n in graph._by_id.items() if str(n.get("type") or "") == EXCEL_GPT_NODE_TYPE
            ]
            if len(excel_keys) == 1:
                nk = excel_keys[0]
            else:
                raise ValueError(
                    "excel_gpt: выберите ноду на канвасе и запустите шаг из меню V "
                    f"(в графе excel_gpt нод: {len(excel_keys)})"
                )
        node = graph._by_id.get(nk)
        if node is None or str(node.get("type") or "") != EXCEL_GPT_NODE_TYPE:
            if "active_excel_gpt_node_key" in meta:
                meta.pop("active_excel_gpt_node_key", None)
                project.meta = meta
                await session.flush()
            raise ValueError(f"excel_gpt: нода {nk!r} не найдена в графе — сохраните workflow")
        running_status = running_status_for_slot(slot_index_from_node(node))
        meta["active_excel_gpt_node_key"] = nk
        # Цепочка до последней excel_gpt + сброс «готово» у хвоста —
        # иначе already-done 3-я нода пропускается и не перегенерируется.
        from app.services.excel_gpt_node import (
            clear_excel_gpt_tail_completion,
            ensure_enrich_auto_chain_to,
        )

        started_slot = slot_index_from_node(node)
        project.meta = meta
        tail_cleared = clear_excel_gpt_tail_completion(project, started_slot)
        chain_to = ensure_enrich_auto_chain_to(project, started_slot)
        if tail_cleared.get("slots_cleared") or tail_cleared.get("keys_cleared"):
            logger.info(
                "[#{}] start_step excel_gpt: cleared done for slots>={} slots={} keys={}",
                project.id,
                started_slot,
                tail_cleared.get("slots_cleared"),
                tail_cleared.get("keys_cleared"),
            )
        if chain_to is not None:
            logger.info(
                "[#{}] start_step excel_gpt: enrich_auto_chain_to={} (from slot {}, node={})",
                project.id,
                chain_to,
                started_slot,
                nk,
            )
        # NodeRun done → pending для хвоста, иначе UI/FSM думают «уже готово».
        try:
            from sqlalchemy import select
            from sqlalchemy.orm import selectinload

            from app.models import NodeRunStatus, WorkflowRun
            from app.services.node_status_machine import reset_node_to_pending

            run = (
                await session.execute(
                    select(WorkflowRun)
                    .where(WorkflowRun.project_id == project.id)
                    .options(selectinload(WorkflowRun.node_runs))
                )
            ).scalar_one_or_none()
            if run is not None:
                keys_reset = set(tail_cleared.get("keys_cleared") or [])
                if nk:
                    keys_reset.add(nk)
                for nr in run.node_runs:
                    if nr.node_key not in keys_reset:
                        continue
                    if nr.status in (
                        NodeRunStatus.done,
                        NodeRunStatus.failed,
                        NodeRunStatus.waiting_hitl,
                        NodeRunStatus.skipped,
                    ):
                        reset_node_to_pending(nr, project_id=project.id, initiator="ui_restart")
        except Exception:  # noqa: BLE001
            logger.debug(
                "[#{}] start_step excel_gpt: NodeRun reset skipped",
                project.id,
                exc_info=True,
            )
        try:
            from app.services.step_data_guard import can_enter_running

            ok, reason, _fix = await can_enter_running(session, project, running_status)
            if not ok:
                logger.warning(
                    "[#{}] start_step excel_gpt: data-guard soft — {} (status={})",
                    project.id,
                    reason,
                    project.status.value,
                )
        except Exception:  # noqa: BLE001
            logger.debug(
                "[#{}] start_step excel_gpt: data-guard skipped",
                project.id,
                exc_info=True,
            )
    from app.services.run_sync import prepare_node_for_step_start

    prepare_key = node_key
    if step_code == "excel_gpt":
        meta = project.meta if isinstance(project.meta, dict) else {}
        prepare_key = str(node_key or meta.get("active_excel_gpt_node_key") or "") or None

    await prepare_node_for_step_start(
        session,
        project,
        step_code,
        node_key=prepare_key,
        strict=require_node_fsm,
        explicit_ui_start=explicit_ui_start,
    )
    if explicit_ui_start and prepare_key and (step_code == "excel_gpt" or step_code.startswith("enrich_")):
        # A real own-node restart is not a leftover worker tick. Do not rely
        # on graph-derived tail clearing: overflow/group keys may be absent
        # there. Preserve every other completed node and all saved outputs.
        meta = dict(project.meta or {})
        meta["excel_gpt_completed_keys"] = [
            key for key in meta.get("excel_gpt_completed_keys", []) if str(key) != prepare_key
        ]
        project.meta = meta
    # Этап 2 (E.1): ▶ оператора снимает осиротевшую метку рестарта —
    # воркер снова подхватывает проект (resume с курсора).
    meta = dict(project.meta or {})
    if meta.pop("orphaned_running", None) is not None:
        meta.pop("orphaned_running_at", None)
        meta.pop("orphaned_running_status", None)
        project.meta = meta
        logger.info("[#{}] start_step: orphaned_running снят (▶)", project.id)
    if step_code == "bg":
        from app.services.plan_cinema.background_reference import set_reference_retry_run

        set_reference_retry_run(project, explicit_ui_start=explicit_ui_start)
    if step_code == "loc":
        import uuid

        meta = dict(project.meta or {})
        if explicit_ui_start:
            meta["locations_retry_run"] = uuid.uuid4().hex
        else:
            meta.pop("locations_retry_run", None)
        project.meta = meta
    # Подготовка FSM может обновить meta; выбранная нода должна сохраняться
    # вместе с running-статусом, иначе overflow-нода попадёт в общий Excel-путь.
    if prepare_key and (step_code == "excel_gpt" or step_code.startswith("enrich_")):
        meta = dict(project.meta or {})
        meta["active_excel_gpt_node_key"] = str(prepare_key)
        project.meta = meta
    project.status = running_status
    project.updated_at = datetime.utcnow()
    await session.flush()
    try:
        from app.services.pipeline_worker import wake_worker
        wake_worker()
    except Exception:
        pass
    return project.status
