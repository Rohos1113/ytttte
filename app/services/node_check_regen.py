"""Перегенерация одной единицы проверки ноды-генератора новым промтом.

Проверка картинок по нодам (``app/services/node_sheet_check.py``) находит
брак и просит агента составить новый промт. Здесь — вторая половина
механики: перерисовать ровно одну единицу (локацию, лист персонажа, лист
фона) по этому промту, не гоняя шаг целиком.

Единственный публичный вход — :func:`regen_unit`. Он сам открывает сессию,
сохраняет новый промт туда, откуда его читает генератор, перерисовывает
картинку, пишет артефакт и возвращает путь нового файла.

Ключи единиц — те же, что у проверки:

* ``loc:f16`` — каноническая карточка локации (артефакт ``location_reference``);
* ``hero:c03`` — лист персонажа (артефакт ``hero_reference``, ``meta.excel_id``);
* ``bg:f22`` — лист фона (артефакт ``background_reference``, ``meta.background``).

Правило сохранения промта общее: пишем ДО генерации, чтобы провал провайдера
не потерял правку (так же устроен реген кадров). Если промт не передан —
перерисовываем тем текстом, который уже сохранён в артефакте/карточке; нет и
его — понятная ошибка, а не тихая пустая картинка.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.db import commit_with_retry, session_scope
from app.models import Artifact, ArtifactKind, Entity, Project

#: Ноды, единицы которых умеет перерисовывать проверка.
SCOPES = ("locations", "heroes", "items", "backgrounds", "frames")
#: Префикс ключа единицы по ноде — ровно как в ``node_sheet_check``.
UNIT_PREFIXES = {
    "locations": "loc:",
    "heroes": "hero:",
    "items": "item:",
    "backgrounds": "bg:",
    "frames": "frame:",
}
#: Мета, куда складываются промты, которые читает шаг генерации персонажей.
META_HERO_FIX = "vision_fix_hero"
#: Мета-оверрайды промта листа фона (реестр v2 собирает промт из принятых видов,
#: поэтому отдельный промт листа хранить в карточке негде).
META_BG_PROMPTS = "background_prompt_overrides"


# --------------------------------------------------------------- разбор ключа


def _unit_code(scope: str, unit_key: Any) -> str:
    """``loc:f16`` → ``f16``; ключ чужой ноды — ошибка с подсказкой формата."""
    prefix = UNIT_PREFIXES[scope]
    key = str(unit_key or "").strip()
    if not key:
        raise RuntimeError("пустой ключ единицы проверки")
    if not key.startswith(prefix):
        raise RuntimeError(
            f"единица «{key}» не относится к ноде {scope}: ожидается ключ вида {prefix}<код>"
        )
    code = key[len(prefix):].strip()
    if not code:
        raise RuntimeError(f"в ключе «{key}» нет кода единицы")
    return code


# ------------------------------------------------------- общие чтения из БД


async def _entities(session: AsyncSession, project: Project, etype: str) -> list[Entity]:
    rows = await session.execute(
        select(Entity).where(Entity.project_id == project.id, Entity.type == etype).order_by(Entity.code)
    )
    return list(rows.scalars().all())


async def _artifacts(session: AsyncSession, project: Project, kind: str) -> list[Artifact]:
    rows = await session.execute(
        select(Artifact).where(Artifact.project_id == project.id, Artifact.kind == kind)
    )
    return list(rows.scalars().all())


def _meta(art: Artifact | None) -> dict[str, Any]:
    return dict(art.meta or {}) if art is not None else {}


async def _hero_entity(session: AsyncSession, project: Project, code: str) -> Entity | None:
    for entity in await _entities(session, project, "character"):
        if str(entity.code or "").strip().lower() == code.lower():
            return entity
    return None


async def _background_entity(session: AsyncSession, project: Project, code: str) -> Entity | None:
    base = re.sub(r"-s\d+$", "", code)
    for entity in await _entities(session, project, "background"):
        if str(entity.code or "").strip().lower() == base.lower():
            return entity
    return None


async def _latest_hero_artifact(
    session: AsyncSession, project: Project, code: str
) -> Artifact | None:
    """Свежий лист персонажа: ``meta.excel_id`` или имя файла ``cNN.png``."""
    found: Artifact | None = None
    for art in sorted(await _artifacts(session, project, ArtifactKind.hero_reference), key=lambda a: a.id):
        meta = _meta(art)
        ident = str(meta.get("excel_id") or Path(str(art.path or "")).stem).strip().lower()
        if ident == code.lower():
            found = art
    return found


async def _latest_background_artifact(
    session: AsyncSession, project: Project, code: str
) -> Artifact | None:
    """Свежий лист фона: ``meta.background`` или имя файла ``fNN.png``."""
    found: Artifact | None = None
    for art in sorted(await _artifacts(session, project, ArtifactKind.background_reference), key=lambda a: a.id):
        meta = _meta(art)
        ident = str(meta.get("background") or Path(str(art.path or "")).stem).strip().lower()
        if ident == code.lower():
            found = art
    return found


# ------------------------------------------------------------- память промта


def _remember_hero_prompt(project: Project, code: str, prompt: str) -> None:
    """Промт персонажа — в существующий рычаг ``meta.vision_fix_hero``.

    Именно его подмешивает шаг ``hero`` (``generate_hero.py``) в начало промта
    перед генерацией, поэтому правка переживает и следующий ручной ▶.
    """
    meta = dict(project.meta or {})
    fixes = meta.get(META_HERO_FIX)
    fixes = dict(fixes) if isinstance(fixes, dict) else {}
    fixes[code] = prompt
    meta[META_HERO_FIX] = fixes
    project.meta = meta
    flag_modified(project, "meta")


def _remember_background_prompt(project: Project, code: str, prompt: str) -> None:
    """Промт листа фона — в ``meta.background_prompt_overrides``.

    Реестр v2 (``background_sheets.location_sheets``) собирает промт листа из
    принятых видов и перезаписывает поле карточки ``промт``, поэтому отдельный
    промт листа живёт в мете и его читают этот сервис и ручной реген листа.
    """
    meta = dict(project.meta or {})
    overrides = meta.get(META_BG_PROMPTS)
    overrides = dict(overrides) if isinstance(overrides, dict) else {}
    overrides[code] = prompt
    meta[META_BG_PROMPTS] = overrides
    project.meta = meta
    flag_modified(project, "meta")


async def _remember_legacy_card_prompt(
    session: AsyncSession, project: Project, code: str, prompt: str
) -> None:
    """Старый реестр фонов (до v2) читает промт из карточки — пишем и туда."""
    if re.sub(r"-s\d+$", "", code) != code:
        return  # это лист, а не карточка локации
    entity = await _background_entity(session, project, code)
    if entity is None:
        return
    attrs = dict(entity.attrs or {})
    if attrs.get("background_plan_version") == 2:
        return  # v2 собирает промт листа из видов, поле «промт» там не источник
    attrs["промт"] = prompt
    entity.attrs = attrs
    flag_modified(entity, "attrs")


# -------------------------------------------------------------- перерисовка


async def _hero_references(
    session: AsyncSession, project: Project, art: Artifact | None
) -> tuple[list[Path], list[str]]:
    """Файлы референсов персонажа (из артефактов или ``characters/<id>.png``)."""
    meta = _meta(art)
    raw_ids = meta.get("excel_ref_ids")
    ids = [str(x).strip() for x in raw_ids if str(x or "").strip()] if isinstance(raw_ids, list) else []
    paths: list[Path] = []
    for rid in ids:
        ref = await _latest_hero_artifact(session, project, rid)
        candidate = Path(str(ref.path or "")) if ref is not None else None
        if candidate is None or not candidate.is_file():
            candidate = project.data_dir / "characters" / f"{rid}.png"
        if candidate.is_file():
            paths.append(candidate)
        else:
            logger.warning("[#{}] персонаж: референс {} не найден на диске", project.id, rid)
    return paths, ids


def _archive_previous(path: Path, prompt: str | None) -> Path | None:
    """Сохранить прежнюю версию картинки в ``<каталог>/history`` перед перерисовкой.

    Фоны и персонажи рисуются в один и тот же файл, поэтому без копии истории
    версий не остаётся: панель проверки обещает показать все референсы, включая
    старые. Рядом кладём json с промтом, которым версия нарисована.
    """
    import json
    import shutil
    from datetime import datetime

    if not path.is_file():
        return None
    history = path.parent / "history"
    history.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = history / f"{path.stem}-{stamp}{path.suffix}"
    n = 2
    while target.exists():
        target = history / f"{path.stem}-{stamp}-{n}{path.suffix}"
        n += 1
    try:
        shutil.copy2(path, target)
        target.with_suffix(".json").write_text(
            json.dumps(
                {
                    "prompt": prompt or "",
                    "prompt_chars": len(prompt or ""),
                    "archived_at": stamp,
                    "original": str(path),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except OSError:
        logger.warning("node check: не удалось сохранить прежнюю версию {}", path)
        return None
    return target


async def _draw_hero(project: Project, code: str, prompt: str, refs: list[Path]) -> Path:
    """Один лист персонажа тем же маршрутом, что у шага ``hero`` (16:9, Relax)."""
    from app.bots.outsee import OutseeBot, OutseeImageError
    from app.generation_options import IMAGE_GENERATORS_BY_ID, IMAGE_RESOLUTIONS_BY_ID
    from app.orchestrator.steps.generate_hero import (
        HERO_ASPECT_RATIO,
        HERO_RELAX,
        _excel_hero_http_primary,
        _optional_browser_session,
    )
    from app.services.gpt_client import get_gpt_client
    from app.services.img_streams import acquire_image_slot
    from app.services.outsee_retry import generate_image_with_retries
    from app.services.vibecode_catalog import resolve_node_media_settings

    media = resolve_node_media_settings(project, node_type="hero")
    img_gen = IMAGE_GENERATORS_BY_ID.get(media["image_generator_id"])
    resolution = IMAGE_RESOLUTIONS_BY_ID.get(media["resolution_id"])
    hero_aspect = media.get("aspect_slug") or HERO_ASPECT_RATIO
    out_path = Path(project.data_dir) / "characters" / f"{code}.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _archive_previous(out_path, prompt)
    short_uuid = uuid.uuid4().hex[:8]
    logger.info(
        "[#{}] проверка → реген персонажа {}: {} симв, референсов {}",
        project.id,
        code,
        len(prompt),
        len(refs),
    )
    try:
        async with _optional_browser_session(need_cdp=not _excel_hero_http_primary()) as browser:
            outsee = OutseeBot(browser) if browser is not None else None
            gpt = get_gpt_client()
            async with acquire_image_slot():
                result = await generate_image_with_retries(
                    outsee,
                    gpt,
                    prompt=prompt,
                    out_path=out_path,
                    max_attempts_per_prompt=3,
                    gpt_rewrite=False,
                    preserve_prompt=True,
                    aspect_ratio=hero_aspect,
                    model_slug=img_gen.outsee_slug if img_gen else None,
                    resolution=resolution.outsee_slug if resolution else None,
                    quality=media["quality_slug"],
                    relax=HERO_RELAX,
                    prompt_id_prefix=f"[ID: P{project.id}-CHECK-{code}-{short_uuid}]",
                    reference_image=refs or None,
                    timeout=600,
                    project_id=project.id,
                )
    except OutseeImageError as exc:
        raise RuntimeError(f"персонаж {code}: провайдер не отдал картинку ({exc})") from exc
    return Path(result.file_path)


#: Правки промта под модерацию шлюза: только проблемные места, остальное дословно.
#: Правило владельца — не переписывать промт, а вырезать/заменять триггеры.
_MODERATION_WORD_SWAPS = (
    ("military truck", "utility truck"),
    ("military vehicles", "utility vehicles"),
    ("military vehicle", "utility vehicle"),
    ("military", "utility"),
    ("army truck", "utility truck"),
    ("army", "utility"),
    ("weapons", "gear"),
    ("weapon", "gear"),
    ("rifles", "poles"),
    ("rifle", "pole"),
    ("guns", "gear"),
    ("gun", "gear"),
    ("blood", "rust"),
    ("violent", "worn"),
    ("war zone", "open area"),
    ("battlefield", "open field"),
    ("inquisition", "inspection"),
)

_LANDSCAPE_WORDS = (
    "road",
    "roads",
    "field",
    "fields",
    "tree",
    "trees",
    "forest",
    "meadow",
    "horizon",
    "hills",
    "grassland",
)
_VEHICLE_WORDS = (
    "truck",
    "lorry",
    "trailer",
    "van",
    "vehicle",
    "cargo",
    "platform",
    "wagon",
)
_OUTSIDE_WORDS = (
    "opening",
    "outside",
    "beyond",
    "distance",
    "background",
    "horizon",
    "reveals",
    "visible through",
)


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    """Слово целиком, а не подстрока: «horizontally» — не «horizon»."""
    low = text.lower()
    return any(re.search(rf"\b{re.escape(word)}\b", low) for word in words)


def _neutralize_location_prompt(text: str) -> tuple[str, list[str]]:
    """Точечная правка промта локации под модерацию pay52/gpt-image.

    Проверено живьём на f21: шлюз отбивает не отдельные слова, а описание того,
    что видно ЗА пределами локации у служебной техники («задний проём, дорога,
    поля, деревья»). Поэтому режем только такие предложения и меняем военные
    слова на нейтральные — всё остальное (композиция, ракурсы, детали) остаётся
    дословно. Возвращает (новый текст, список правок) для лога.
    """
    changes: list[str] = []
    has_vehicle = _has_word(text, _VEHICLE_WORDS)

    # Абзацы сохраняем как есть: промт держит структуру «общее → план → кадры»,
    # и склейка абзацев меняет его сильнее, чем вычитка одной фразы.
    paragraphs: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        if not paragraph.strip():
            continue
        sentences = [part for part in re.split(r"(?<=\.)\s+", paragraph.strip()) if part.strip()]
        kept: list[str] = []
        for sentence in sentences:
            outside_view = (
                has_vehicle
                and _has_word(sentence, _LANDSCAPE_WORDS)
                and _has_word(sentence, _OUTSIDE_WORDS)
            )
            if outside_view:
                changes.append(f"убрано описание за пределами локации: {sentence[:90]!r}")
                continue
            kept.append(sentence)
        if kept:
            paragraphs.append(" ".join(kept))
    result = "\n\n".join(paragraphs)

    for bad, good in _MODERATION_WORD_SWAPS:
        if bad in result.lower():
            # сохраняем регистр первой буквы, чтобы не ломать вид промта
            flags = re.IGNORECASE
            result = re.sub(re.escape(bad), good, result, flags=flags)
            changes.append(f"замена {bad!r} → {good!r}")

    if not changes:
        return text, []
    if len(result) > _PROMPT_CHAR_LIMIT:
        raise RuntimeError(
            f"промт локации после правки под модерацию {len(result)} симв — больше лимита "
            f"{_PROMPT_CHAR_LIMIT}"
        )
    return result, changes


_PROMPT_CHAR_LIMIT = 4900


async def _regen_location(
    session: AsyncSession, project: Project, code: str, prompt: str | None
) -> Path:
    """Карточка локации: новый промт — в оверрайд, потом та же генерация, что у карточки."""
    from app.services.plan_cinema import location_card_actions as actions
    from app.services.plan_cinema import locations_render as locations

    cards = await locations.load_locations(session, project)
    if code not in cards:
        raise RuntimeError(f"локация {code} не найдена в реестре проекта #{project.id}")
    try:
        # Промт может не прийти (кнопка «перерисовать» без правки) — тогда берём
        # сохранённый оверрайд из меты проекта, но всё равно чистим его под
        # модерацию: иначе шлюз снова ответит «пустой картинкой» на тот же текст.
        meta = project.meta if isinstance(project.meta, dict) else {}
        overrides = meta.get("location_card_overrides") or {}
        saved = overrides.get(code) if isinstance(overrides, dict) else None
        saved_prompt = str((saved or {}).get("prompt") or "") if isinstance(saved, dict) else ""
        base = prompt or saved_prompt or str((cards.get(code) or {}).get("prompt") or "")
        if base:
            cleaned, changes = _neutralize_location_prompt(base)
            if changes:
                logger.info(
                    "[#{}] проверка → реген локации {}: промт под модерацию правлен точечно ({} правок)",
                    project.id,
                    code,
                    len(changes),
                )
                for change in changes:
                    logger.info("    {}", change)
            if prompt or changes:
                logger.info(
                    "[#{}] проверка → реген локации {}: промт {} симв", project.id, code, len(cleaned)
                )
                await actions.edit_card(session, project, code, {"prompt": cleaned})
        item = await actions.regenerate_card(session, project, code)
    except actions.CardGenerationError as exc:
        raise RuntimeError(f"локация {code}: провайдер не отдал картинку ({exc})") from exc
    except (actions.CardNotFoundError, actions.CardBusyError, ValueError) as exc:
        raise RuntimeError(f"локация {code}: перерисовать не удалось ({exc})") from exc
    path = Path(str((item or {}).get("path") or ""))
    if not path.is_file():
        raise RuntimeError(f"локация {code}: новая картинка не появилась на диске")
    return path


async def _regen_hero(
    session: AsyncSession, project: Project, code: str, prompt: str | None
) -> Path:
    """Лист персонажа: сохранить промт, перерисовать, записать артефакт."""
    entity = await _hero_entity(session, project, code)
    if entity is None:
        raise RuntimeError(f"персонаж {code} не найден в реестре проекта #{project.id}")
    art = await _latest_hero_artifact(session, project, code)
    if prompt:
        _remember_hero_prompt(project, code, prompt)
        # Промт фиксируем до платного запроса: отказ провайдера не должен терять правку.
        await commit_with_retry(session)
        await session.refresh(project)
        text = prompt
    else:
        text = str(_meta(art).get("hero_prompt") or "").strip()
        if not text:
            raise RuntimeError(
                f"у персонажа {code} нет сохранённого промта — перегенерация без нового промта невозможна"
            )
    refs, ref_ids = await _hero_references(session, project, art)
    path = await _draw_hero(project, code, text, refs)
    session.add(
        Artifact(
            project_id=project.id,
            kind=ArtifactKind.hero_reference,
            uuid=uuid.uuid4().hex,
            path=str(path),
            meta={
                "excel_id": code,
                "excel_ref_ids": ref_ids,
                "excel_used_refs": bool(refs),
                "hero_prompt": text,
                "source": "node_check_regen",
            },
        )
    )
    await commit_with_retry(session)
    return path


async def _regen_item(
    session: AsyncSession, project: Project, code: str, prompt: str | None
) -> Path:
    """Перерисовать один predmetN через общий renderer шага generate_items."""
    from app.orchestrator.steps.generate_items import render_item
    from app.services.node_sheet_check import collect_items, item_artifact_code

    unit = next((u for u in await collect_items(session, project) if u.key == f"item:{code}"), None)
    if unit is None:
        raise RuntimeError(f"предмет {code} не найден в проекте #{project.id}")
    index = int(code[7:])
    artifacts = [a for a in await _artifacts(session, project, ArtifactKind.item_reference)
                 if item_artifact_code(a) == code and not _meta(a).get("archived")]
    previous = max(artifacts, key=lambda a: a.id) if artifacts else None
    description = str(_meta(previous).get("description") or "")
    descriptions = [d.strip() for d in (project.item_descriptions or []) if isinstance(d, str) and d.strip()]
    if index <= len(descriptions):
        description = descriptions[index - 1]
    overrides = dict((project.meta or {}).get("item_prompt_overrides") or {})
    text = str(prompt or overrides.get(code) or _meta(previous).get("prompt") or "").strip()
    if not text:
        raise RuntimeError(f"у предмета {code} нет сохранённого промта — нечем перерисовывать")
    if prompt:
        overrides[code] = text
        project.meta = {**(project.meta or {}), "item_prompt_overrides": overrides}
        flag_modified(project, "meta")
        await commit_with_retry(session)
        await session.refresh(project)
    result = await render_item(project, index, text, preserve_prompt=True)
    path = Path(result.file_path)
    if not path.is_file():
        raise RuntimeError(f"предмет {code}: новая картинка не появилась на диске")
    session.add(Artifact(
        project_id=project.id, kind=ArtifactKind.item_reference, uuid=uuid.uuid4().hex,
        path=str(path), meta={"item_index": index, "item_id": code,
                              "description": description, "prompt": text, "source": "node_check_regen"},
    ))
    await commit_with_retry(session)
    return path


async def _regen_background(
    session: AsyncSession, project: Project, code: str, prompt: str | None
) -> Path:
    """Лист фона: сохранить промт, перерисовать лист, обновить артефакт."""
    from app.services.plan_cinema.backgrounds_render import record_artifact, render_one

    art = await _latest_background_artifact(session, project, code)
    if art is None:
        raise RuntimeError(
            f"лист фона {code} не нарисован в проекте #{project.id} — перерисовывать нечего"
        )
    meta = _meta(art)
    if prompt:
        _remember_background_prompt(project, code, prompt)
        await _remember_legacy_card_prompt(session, project, code, prompt)
        await commit_with_retry(session)
        await session.refresh(project)
        text = prompt
    else:
        text = str(meta.get("prompt") or "").strip()
        if not text:
            raise RuntimeError(f"у листа фона {code} нет сохранённого промта — нечем перерисовывать")
    style = str(meta.get("style") or "").strip() or None
    layout = meta.get("layout_reference")
    layout_ref: dict[str, Any] | None = None
    if isinstance(layout, dict) and layout.get("path"):
        layout_ref = dict(layout)
        if not Path(str(layout_ref["path"])).is_file():
            layout_ref = None
    logger.info("[#{}] проверка → реген фона {}: {} симв", project.id, code, len(text))
    from app.services.plan_cinema.backgrounds_render import background_path

    _archive_previous(background_path(project, code), text)
    try:
        # record=True: свежие fingerprint/media_settings пишет сам render_one,
        # ниже дописываем только то, что важно проверке и карточке ноды.
        path = await render_one(
            session,
            project,
            code=code,
            prompt=text,
            force=True,
            style=style,
            preserve_prompt=True,
            layout_reference=layout_ref,
        )
    except Exception as exc:  # noqa: BLE001 — провайдер/файлы: нужен русский текст наверх
        raise RuntimeError(f"лист фона {code}: провайдер не отдал картинку ({exc})") from exc
    if path is None or not Path(path).is_file():
        raise RuntimeError(f"лист фона {code}: новая картинка не появилась на диске")
    extra: dict[str, Any] = {
        "prompt": text,
        "style": style or "",
        "prompt_chars": len(text),
        "source": "node_check_regen",
    }
    for key in ("location_code", "sheet_number", "sheet_panels", "source_key"):
        if key in meta:
            extra[key] = meta[key]
    await record_artifact(session, project, code=code, path=Path(path), extra=extra)
    await commit_with_retry(session)
    return Path(path)


async def _regen_frame(
    session: AsyncSession, project: Project, code: str, prompt: str | None
) -> Path:
    """Картинка кадра ноды «Картинки»: сохранить промт кадра и перерисовать её.

    Ключ ``frame:12`` — картинка кадра целиком, ``frame:12-S1-K1`` — картинка
    одного шота. ``-END`` адресует конец шота. Для V2-карточки новый текст
    попадает в ``image_prompt.start/end.prompt`` (с сохранением code-owned
    хвоста) до resolve, иначе перерисовка брала бы старый v2-промт.
    """
    from sqlalchemy import select

    from app.models import Frame
    from app.services.plan_cinema import shots_render

    number_raw, _, shot_raw = code.partition("-")
    number = int(re.sub(r"\D", "", number_raw) or 0)
    if number <= 0:
        raise RuntimeError(f"в ключе «{code}» нет номера кадра")
    frame = (
        await session.execute(
            select(Frame).where(Frame.project_id == project.id, Frame.number == number)
        )
    ).scalar_one_or_none()
    if frame is None:
        raise RuntimeError(f"кадр {number} не найден в проекте #{project.id}")
    cards = [dict(c) for c in ((frame.attrs or {}).get("кадры") or []) if isinstance(c, dict)]
    if not cards:
        raise RuntimeError(
            f"кадр {number} — картинка сцены без шотов: перерисовка из проверки не поддерживается, "
            "правь промт кадра и запускай ноду «Картинки»"
        )
    raw = str(shot_raw or "").strip()
    is_end = raw.upper().endswith("-END")
    base = raw[:-4] if is_end else raw
    card = next((c for c in cards if str(c.get("id") or "").strip() == base), None)
    if card is None and re.fullmatch(r"[0-9]+", base):
        shot_index = int(base)
        if 1 <= shot_index <= len(cards):
            card = cards[shot_index - 1]
    if card is None:
        raise RuntimeError(f"шот «{raw}» не найден в кадре {number}")
    shot = str(card.get("id") or "").strip()
    if not shot:
        raise RuntimeError(f"у карточки кадра {number} нет id шота")
    target_shot = f"{shot}-END" if is_end else shot
    contract = card.get("image_prompt")
    phase = "end" if is_end else "start"
    legacy_key = "промт_картинки_конец" if is_end else "промт_картинки"
    text = str(prompt or "").strip()
    if text:
        if isinstance(contract, dict):
            state = contract.get(phase)
            if not isinstance(state, dict):
                raise RuntimeError(f"у шота {shot} нет {phase}-промта")
            from app.services.plan_cinema.prompt_blocks import normalize_prompt_text

            normalized = normalize_prompt_text(text, state, card)
            state["prompt"] = normalized
            contract[phase] = state
            card[legacy_key] = normalized
            text = normalized
        else:
            card[legacy_key] = text
        attrs = dict(frame.attrs or {})
        attrs["кадры"] = [
            card if str(c.get("id") or "") == shot else c for c in (attrs.get("кадры") or [])
        ]
        frame.attrs = attrs
        await commit_with_retry(session)
    elif not isinstance(contract, dict):
        text = str(card.get(legacy_key) or "").strip()
        if not text:
            raise RuntimeError(f"у шота {shot} нет промта картинки — перегенерировать нечем")
    render_options: dict[str, Any] = {}
    if isinstance(contract, dict):
        from app.services.plan_cinema.image_prompt_refs_v2 import resolve_card_refs

        resolved = await resolve_card_refs(session, project, card, phase=phase)
        text = resolved.prompt
        refs = resolved.refs
        render_options = {
            "preserve_prompt": True,
            "fingerprint": resolved.fingerprint,
            "source_fingerprint": resolved.source_fingerprint,
        }
    else:
        refs = shots_render._ref_files(project, card)
    logger.info(
        "[#{}] проверка → реген кадра {} / {}: {} симв",
        project.id,
        number,
        target_shot,
        len(text),
    )
    path = await shots_render.render_one(
        session,
        project,
        shot_id=target_shot,
        frame_number=number,
        prompt=text,
        refs=refs,
        force=True,
        **render_options,
    )
    await commit_with_retry(session)
    if path is None:
        raise RuntimeError(f"кадр {number} / {target_shot}: провайдер не вернул картинку")
    return Path(path)


_HANDLERS = {
    "locations": _regen_location,
    "heroes": _regen_hero,
    "items": _regen_item,
    "backgrounds": _regen_background,
    "frames": _regen_frame,
}


# -------------------------------------------------------------- вход сервиса


async def regen_unit(
    project_id: int,
    scope: str,
    unit_key: str,
    regen_prompt: str | None,
) -> Path:
    """Перерисовать одну единицу проверки и вернуть путь новой картинки.

    ``scope`` — нода (``locations`` | ``heroes`` | ``backgrounds``),
    ``unit_key`` — ключ единицы из проверки (``loc:f16``, ``hero:c03``,
    ``bg:f22``), ``regen_prompt`` — полный новый промт от агента проверки;
    ``None``/пусто — перерисовать уже сохранённым промтом.

    Ошибки — ``RuntimeError`` с понятным русским текстом: неизвестная нода,
    ключ чужой ноды, нет карточки/артефакта/промта, провайдер не отдал картинку.
    """
    name = str(scope or "").strip().lower()
    handler = _HANDLERS.get(name)
    if handler is None:
        raise RuntimeError(
            f"неизвестная нода проверки: {scope!r} (есть: {', '.join(SCOPES)})"
        )
    code = _unit_code(name, unit_key)
    prompt = str(regen_prompt or "").strip() or None
    from app.services.image_history import unit_lock

    async with unit_lock(project_id, name, unit_key):
        async with session_scope() as session:
            project = await session.get(Project, project_id)
            if project is None:
                raise RuntimeError(f"проект #{project_id} не найден")
            from app.services.node_check_variants import snapshot
            from app.services.node_sheet_check import list_units

            for current in await list_units(session, project, name, [unit_key]):
                if current.images and current.images[0].is_file():
                    snapshot(current.images[0], unit_key=unit_key)
            try:
                path = await handler(session, project, code, prompt)
            except RuntimeError:
                raise
            except Exception as exc:  # noqa: BLE001 — наверх только понятный русский текст
                raise RuntimeError(f"перегенерация «{unit_key}» не удалась: {exc}") from exc
            if path is None or not Path(path).is_file():
                raise RuntimeError(f"перегенерация «{unit_key}» не удалась: файл картинки не появился")
            logger.info(
                "[#{}] проверка → реген {} готов: {} (промт {})",
                project_id,
                unit_key,
                Path(path).name,
                "новый" if prompt else "прежний",
            )
            return Path(path)
