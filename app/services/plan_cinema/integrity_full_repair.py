"""Полное применение исправлений отчёта «Целостности».

Ремонт закрывает не только ``добавления``, но и смысловые пункты отчёта:
реплики, состав сцен, Логику, Пространство, appearance шотов и реестр.
Источник правок — только текущий отчёт; чужие сцены не переписываются.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models import Entity, Frame, Project


def _text(value: Any) -> str:
    return str(value or "").strip()


def _frame_map(frames: Sequence[Frame]) -> dict[int, Frame]:
    return {int(frame.number): frame for frame in frames}


def _units(frame: Frame, scene: int) -> list[dict[str, Any]]:
    attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
    logic = attrs.get("логика_сцены") if isinstance(attrs.get("логика_сцены"), Mapping) else {}
    records = logic.get("сцены") if isinstance(logic, Mapping) else None
    if isinstance(records, Mapping):
        records = list(records.values())
    for record in records or []:
        if isinstance(record, Mapping) and int(record.get("номер") or 0) == scene:
            raw = record.get("единицы") or []
            return [unit for unit in raw if isinstance(unit, dict)]
    return []


def _unit(frame: Frame, scene: int, order: int) -> dict[str, Any] | None:
    for unit in _units(frame, scene):
        if int(unit.get("порядок") or 0) == order:
            return unit
    return None


def _shot(frame: Frame, shot_id: str) -> dict[str, Any] | None:
    attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
    for shot in attrs.get("кадры") or []:
        if isinstance(shot, dict) and _text(shot.get("id")) == shot_id:
            return shot
    return None


def _shot_ids(frame: Frame) -> list[str]:
    attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
    return [
        _text(shot.get("id"))
        for shot in attrs.get("кадры") or []
        if isinstance(shot, dict) and _text(shot.get("id"))
    ]


def _append_text(unit: dict[str, Any], field: str, text: str) -> None:
    current = _text(unit.get(field))
    if text not in current:
        unit[field] = f"{current} {text}".strip() if current else text


def _add_item_unit(unit: dict[str, Any], code: str, name: str) -> bool:
    items = list(unit.get("предметы") or [])
    if any(
        isinstance(item, Mapping) and _text(item.get("код")) == code
        for item in items
    ):
        return False
    items.append({"название": name, "код": code})
    unit["предметы"] = items
    return True


def _add_item_shot(shot: dict[str, Any], code: str) -> bool:
    items = list(shot.get("предметы") or [])
    if code in items:
        return False
    items.append(code)
    shot["предметы"] = items
    return True


def _remove_item_value(value: Any, codes: set[str], names: set[str]) -> Any:
    if isinstance(value, Mapping):
        code = _text(value.get("код"))
        name = _text(value.get("название") or value.get("name"))
        if code in codes or name in names:
            return None
        return value
    text = _text(value)
    if text in codes or text in names:
        return None
    return value


def _scene_items(frame: Frame) -> list[Any]:
    attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
    return list(attrs.get("предметы") or [])


def _has_item(raw_items: Sequence[Any], code: str | None, name: str) -> bool:
    for item in raw_items:
        if isinstance(item, Mapping):
            if _text(item.get("код")) == code or _text(item.get("название")) == name:
                return True
        elif _text(item) == name or (code and _text(item) == code):
            return True
    return False


def _add_scene_item(frame: Frame, name: str) -> bool:
    attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
    items = list(attrs.get("предметы") or [])
    if _has_item(items, None, name):
        return False
    items.append(name)
    attrs["предметы"] = items
    frame.attrs = attrs
    return True


def _add_scene_char(frame: Frame, code: str) -> bool:
    attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
    cast = list(attrs.get("персонажи") or [])
    if code in cast:
        return False
    cast.append(code)
    attrs["персонажи"] = cast
    frame.attrs = attrs
    return True


def _space_cards(space: dict[str, Any], scene: int, orders: Sequence[int]) -> list[dict[str, Any]]:
    scenes = space.get("сцены") if isinstance(space, Mapping) else None
    if not isinstance(scenes, Mapping):
        return []
    entry = scenes.get(str(scene))
    if not isinstance(entry, Mapping):
        return []
    wanted = {f"S{scene}-L{int(order)}" for order in orders}
    return [
        card
        for card in entry.get("кадры") or []
        if isinstance(card, Mapping) and _text(card.get("id")) in wanted
    ]


def _space_side(card: dict[str, Any], side: str) -> dict[str, Any]:
    raw = card.get(side)
    return raw if isinstance(raw, dict) else {}


def _space_add_item(card: dict[str, Any], code: str, name: str) -> bool:
    changed = False
    for side in ("до", "после"):
        section = _space_side(card, side)
        items = list(section.get("предметы") or [])
        if any(
            isinstance(item, Mapping) and _text(item.get("код")) == code
            for item in items
        ):
            continue
        items.append(
            {
                "код": code,
                "название": name,
                "где": "В пространстве сцены.",
                "у_кого": None,
                "состояние": "Находится в сцене.",
                "виден": True,
            }
        )
        section["предметы"] = items
        card[side] = section
        changed = True
    return changed


def _space_add_char(card: dict[str, Any], code: str, name: str) -> bool:
    changed = False
    for side in ("до", "после"):
        section = _space_side(card, side)
        chars = list(section.get("персонажи") or [])
        if any(
            isinstance(person, Mapping) and _text(person.get("код")) == code
            for person in chars
        ):
            continue
        chars.append(
            {
                "код": code,
                "имя": name,
                "где": "Внутри сцены, вместе с группой.",
                "поза": "Участвует в действии.",
                "взгляд": "На участников сцены.",
                "держит": [],
                "виден": True,
                "занятие": "Участвует в сцене.",
                "корпус": "Обращён к действию.",
                "руки": "Свободны или заняты по обстановке.",
            }
        )
        section["персонажи"] = chars
        card[side] = section
        changed = True
    return changed


def _space_replace_char(card: dict[str, Any], old: str, new: str, new_name: str) -> bool:
    changed = False
    for side in ("до", "после"):
        section = _space_side(card, side)
        chars = []
        for person in section.get("персонажи") or []:
            if isinstance(person, Mapping) and _text(person.get("код")) == old:
                updated = dict(person)
                updated["код"] = new
                updated["имя"] = new_name
                chars.append(updated)
                changed = True
            else:
                chars.append(person)
        if changed:
            section["персонажи"] = chars
            card[side] = section
    return changed


def _space_remove_item(space: dict[str, Any], scene: int, code: str, name: str) -> bool:
    changed = False
    cards = []
    scenes = space.get("сцены") if isinstance(space, Mapping) else None
    entry = scenes.get(str(scene)) if isinstance(scenes, Mapping) else None
    if isinstance(entry, Mapping):
        cards = [card for card in (entry.get("кадры") or []) if isinstance(card, dict)]
    for card in cards:
        for side in ("до", "после"):
            section = _space_side(card, side)
            items = list(section.get("предметы") or [])
            kept = [
                item
                for item in items
                if not (
                    isinstance(item, Mapping)
                    and (
                        _text(item.get("код")) == code
                        or _text(item.get("название")) == name
                    )
                )
            ]
            if len(kept) != len(items):
                section["предметы"] = kept
                card[side] = section
                changed = True
    return changed


def _replace_code_in_camera(shot: dict[str, Any], old: str, new: str) -> None:
    camera = shot.get("съемка")
    if not isinstance(camera, dict):
        return
    for side in ("начало", "конец"):
        endpoint = camera.get(side)
        if not isinstance(endpoint, dict):
            continue
        for row in endpoint.get("видимые") or []:
            if isinstance(row, dict) and _text(row.get("код")) == old:
                row["код"] = new


def _replace_code_text(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return re.sub(rf"\b{re.escape(old)}\b", new, value)
    if isinstance(value, list):
        return [_replace_code_text(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _replace_code_text(item, old, new) for key, item in value.items()}
    return value


def _add_code_to_camera(shot: dict[str, Any], code: str) -> None:
    camera = shot.get("съемка")
    if not isinstance(camera, dict):
        return
    for side in ("начало", "конец"):
        endpoint = camera.get(side)
        if not isinstance(endpoint, dict):
            continue
        rows = list(endpoint.get("видимые") or [])
        if any(isinstance(row, Mapping) and _text(row.get("код")) == code for row in rows):
            continue
        rows.append(
            {
                "код": code,
                "часть_тела": "Фигура в пределах изображения.",
                "место_в_изображении": "В пределах изображения.",
            }
        )
        endpoint["видимые"] = rows


def _remove_code_from_shots(frame: Frame, shot_ids: Sequence[str], code: str) -> None:
    for shot_id in shot_ids:
        shot = _shot(frame, shot_id)
        if shot is None:
            continue
        for field in ("кто_где", "позы"):
            current = str(shot.get(field) or "")
            if current:
                shot[field] = re.sub(rf"\b{re.escape(code)}\b", "", current)
        camera = shot.get("съемка")
        if isinstance(camera, dict):
            for side in ("начало", "конец"):
                endpoint = camera.get(side)
                if isinstance(endpoint, dict):
                    endpoint["видимые"] = [
                        row
                        for row in (endpoint.get("видимые") or [])
                        if not (
                            isinstance(row, Mapping)
                            and _text(row.get("код")) == code
                        )
                    ]


def _archive_item(entity: Entity) -> bool:
    """Пометить предмет архивным так же, как это делает тех-сверка."""
    attrs = entity.attrs if isinstance(entity.attrs, Mapping) else {}
    if attrs.get("archived") is True and attrs.get("inactive") is True:
        return False
    updated = dict(attrs)
    updated["archived"] = True
    updated["inactive"] = True
    entity.attrs = updated
    return True


def _set_frames(entity: Entity, frames: Sequence[str]) -> bool:
    attrs = entity.attrs if isinstance(entity.attrs, Mapping) else {}
    clean = [_text(item) for item in frames if _text(item)]
    if list(attrs.get("кадры") or []) == clean:
        return False
    attrs["кадры"] = clean
    attrs["кадров"] = len(clean)
    entity.attrs = attrs
    return True


def _add_frames(entity: Entity, frames: Sequence[str]) -> bool:
    attrs = entity.attrs if isinstance(entity.attrs, Mapping) else {}
    current = [_text(item) for item in (attrs.get("кадры") or []) if _text(item)]
    for item in frames:
        label = _text(item)
        if label and label not in current:
            current.append(label)
    if current == list(attrs.get("кадры") or []):
        return False
    attrs["кадры"] = current
    attrs["кадров"] = len(current)
    entity.attrs = attrs
    return True


def _set_item_attr_text(entity: Entity, suffix: str) -> bool:
    attrs = entity.attrs if isinstance(entity.attrs, Mapping) else {}
    current = _text(attrs.get("description") or attrs.get("описание"))
    if suffix in current:
        return False
    updated = f"{current} {suffix}".strip()
    attrs["description"] = updated
    attrs["описание"] = updated
    entity.attrs = attrs
    return True


def _appearance(shot: dict[str, Any], base: str, variant: str, change_to: str | None = None) -> bool:
    space = shot.get("пространство")
    if not isinstance(space, dict):
        space = {}
    initial = space.get("initial")
    if not isinstance(initial, dict):
        initial = {}
    entry = initial.get(base)
    entry = dict(entry) if isinstance(entry, dict) else {}
    if entry.get("appearance") == variant and not change_to:
        return False
    entry["appearance"] = variant
    initial[base] = entry
    space["initial"] = initial
    changed = True
    if change_to:
        changes = list(space.get("changes") or [])
        exists = any(
            isinstance(row, Mapping)
            and _text(row.get("entity")) == base
            and _text(row.get("field")) == "appearance"
            and _text(row.get("to")) == change_to
            for row in changes
        )
        if not exists:
            changes.append(
                {
                    "entity": base,
                    "field": "appearance",
                    "from": variant,
                    "to": change_to,
                    "action": "Внешность меняется в этом шоте.",
                }
            )
            space["changes"] = changes
            changed = True
    shot["пространство"] = space
    return changed


def _set_shot_speech(shot: dict[str, Any], ids: Sequence[int], speech: Sequence[Mapping[str, Any]]) -> None:
    shot["реплики_ids"] = list(ids)
    shot["реплики"] = [dict(speech[index - 1]) for index in ids if 0 < index <= len(speech)]


def space_artifact_path(project: Project) -> Path:
    return (
        Path(project.data_dir)
        / "excel_gpt_uploads"
        / "n_excel_gpt_pk_space"
        / "space_frames.json"
    )


def write_space_artifact(
    project: Project, content: Mapping[str, Any], *, path: Path | None = None
) -> Path:
    path = Path(path) if path is not None else space_artifact_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_name(path.name + ".before_full_repair")
    if path.is_file():
        shutil.copy2(path, backup)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    return path


async def apply_full_semantics(
    session: AsyncSession,
    project: Project,
    report: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Вернуть статистику и новое содержимое ``space_frames.json``."""
    frames = _frame_map(
        (
            await session.execute(select(Frame).where(Frame.project_id == project.id))
        ).scalars().all()
    )
    entities = list(
        (await session.execute(select(Entity).where(Entity.project_id == project.id))).scalars().all()
    )
    by_code = {_text(entity.code): entity for entity in entities if _text(entity.code)}
    by_name = {_text(entity.name): entity for entity in entities if _text(entity.name)}
    additions = report.get("добавления") if isinstance(report.get("добавления"), Mapping) else {}

    def addition_name(kind: str, key: str) -> str:
        for row in additions.get(kind) or []:
            if isinstance(row, Mapping) and _text(row.get("временный_ключ")) == key:
                return _text(row.get("название") or row.get("имя"))
        return ""

    def addition_entity(kind: str, key: str) -> Entity | None:
        name = addition_name(kind, key)
        return by_name.get(name) if name else None

    new_items: dict[str, Entity] = {}
    for slot, key, code in (
        ("desk", "new_lorgar_desk", "p42"),
        ("chair", "new_lorgar_chair", "p43"),
        ("door", "new_lorgar_cabin_door", "p44"),
    ):
        entity = by_code.get(code) or addition_entity("предметы", key)
        if entity is not None:
            new_items[slot] = entity

    c51_entity = by_code.get("c51") or addition_entity(
        "персонажи", "new_loyalists_after_titan"
    )
    if c51_entity is None:
        raise RuntimeError("ремонт: вариант c51 сцены 28 не найден")
    c51 = _text(c51_entity.code)

    def item(slot: str) -> Entity | None:
        return new_items.get(slot)

    p17 = by_code.get("p17")
    p07 = by_code.get("p07")
    p25 = by_code.get("p25")
    p28 = by_code.get("p28")
    p30 = by_code.get("p30")
    p31 = by_code.get("p31")
    if not all((p17, p07, p25, p28, p30, p31)):
        raise RuntimeError("ремонт: не найден один из базовых предметов реестра")

    space_path = space_artifact_path(project)
    if not space_path.is_file():
        raise RuntimeError(f"ремонт: нет артефакта Пространства {space_path}")
    space = json.loads(space_path.read_text(encoding="utf-8"))
    stats = Counter()
    touched_frames: set[int] = set()
    touched_entities: set[str] = set()

    def touch_frame(scene: int) -> None:
        touched_frames.add(int(scene))

    def touch_entity(entity: Entity) -> None:
        touched_entities.add(_text(entity.code))

    def ensure_scene(scene: int) -> Frame:
        frame = frames.get(int(scene))
        if frame is None:
            raise RuntimeError(f"ремонт: сцена {scene} не найдена")
        return frame

    def add_item(
        code: str,
        name: str,
        targets: Sequence[tuple[int, Sequence[int], Sequence[str]]],
    ) -> None:
        for scene, orders, shot_ids in targets:
            frame = ensure_scene(scene)
            touch_frame(scene)
            if _add_scene_item(frame, name):
                stats["предмет_в_состав_сцен"] += 1
            for order in orders:
                unit = _unit(frame, scene, int(order))
                if unit is not None and _add_item_unit(unit, code, name):
                    stats["предмет_в_логику"] += 1
            for shot_id in shot_ids:
                shot = _shot(frame, shot_id)
                if shot is not None and _add_item_shot(shot, code):
                    stats["предмет_в_шоты"] += 1
            for card in _space_cards(space, scene, [int(order) for order in orders]):
                if _space_add_item(card, code, name):
                    stats["предмет_в_пространство"] += 1

    # Предметы сцен 2/4 из первого отчёта: они уже есть в реестре (p42–p44).
    # Отчёт текущей проверки может не перечислять их заново — берём по коду.
    for slot, targets in {
        "desk": [(2, [8, 9], ["S2-K8", "S2-K9"])],
        "chair": [
            (2, [3, 4, 5, 8, 9, 10], ["S2-K3", "S2-K4", "S2-K5", "S2-K6", "S2-K7", "S2-K8", "S2-K9", "S2-K10"]),
            (4, [1, 2, 4, 5], ["S4-K1", "S4-K2", "S4-K3"]),
        ],
        "door": [(2, [1, 2], ["S2-K1", "S2-K2"])],
    }.items():
        entity = item(slot)
        if entity is not None:
            add_item(_text(entity.code), _text(entity.name), targets)
    # Уже существующие предметы, которым нужны ссылки во всех слоях.
    p39 = by_code.get("p39")
    p40 = by_code.get("p40")
    p41 = by_code.get("p41")
    for code, targets in (
        ("p39", [(9, [1, 2], ["S9-K1", "S9-K2", "S9-K3"])]),
        ("p40", [(11, [10], ["S11-K9"])]),
        ("p41", [(11, [10], ["S11-K9"])]),
        ("p17", [(20, [5, 6], ["S20-K4", "S20-K5"])]),
    ):
        entity = by_code.get(code)
        if entity is not None:
            add_item(code, _text(entity.name), targets)

    # --- Реплики сцены 4 -------------------------------------------------
    frame4 = ensure_scene(4)
    units4 = _units(frame4, 4)
    speech4: list[dict[str, Any]] = []
    for order, emotion in ((3, "вкрадчиво"), (5, "холодно"), (7, "насмешливо"), (8, "властно")):
        unit = next((row for row in units4 if int(row.get("порядок") or 0) == order), None)
        words = unit.get("слова") if isinstance(unit, Mapping) else None
        if not isinstance(words, Mapping) or not _text(words.get("текст")):
            raise RuntimeError(f"ремонт: в сцене 4 нет слов в звене {order}")
        speech4.append(
            {
                "кто": _text(words.get("код")),
                "текст": _text(words.get("текст")),
                "эмоция": _text(words.get("эмоция")) if _text(words.get("эмоция")) not in ("", "не_задано") else emotion,
            }
        )
    attrs4 = frame4.attrs if isinstance(frame4.attrs, Mapping) else {}
    attrs4["речь"] = {"тип": "диалог", "реплики": speech4}
    frame4.attrs = attrs4
    touch_frame(4)
    stats["реплики_сцены_4"] = len(speech4)
    for shot_id, ids in (("S4-K2", [1]), ("S4-K3", [2]), ("S4-K4", [3, 4])):
        shot = _shot(frame4, shot_id)
        if shot is not None:
            _set_shot_speech(shot, ids, speech4)
    # Реплики сцены 9 (строки уже есть в речи); новый речевой участник — L3.
    frame9 = ensure_scene(9)
    speech9 = list(((frame9.attrs or {}).get("речь") or {}).get("реплики") or [])
    if len(speech9) < 2:
        raise RuntimeError("ремонт: в сцене 9 нет двух реплик для привязки")

    # --- Логика сцены 9: принятая версия столкновения --------------------
    logic9_changes = {
        2: {
            "тип": "действие",
            "кто": "повстанцы",
            "кто_код": "c08",
            "субъект": "толпа",
            "что_делает": "Один из повстанцев пытается обойти Хоруса слева; Хорус сбивает его ударом бронированного локтя. Остальные повстанцы отходят к северному перекрёстку; из-за горящего грузовика появляется лидер мятежников с заражённым клинком.",
            "зритель_понимает": "Попытка обхода не удалась, но на Хоруса выходит лидер мятежников.",
            "акцент": "Сбитый повстанец и появившийся лидер.",
        },
        3: {
            "тип": "реплика",
            "кто": "Хорус",
            "кто_код": "c07",
            "субъект": "персонаж",
            "что_делает": "Хорус с усмешкой обращается к появившемуся лидеру, показывая, что считает его очередной лёгкой жертвой.",
            "слова": {
                "код": "c07",
                "кто": "Хорус",
                "кому": "Лидер мятежников",
                "текст": "А ты, значит, решил попробовать? Подходи. Долго не задержу.",
            },
            "зритель_понимает": "Хорус пренебрежительно встречает противника.",
            "акцент": "Насмешливое обращение Хоруса.",
        },
        4: {
            "тип": "действие",
            "кто": "Лидер мятежников — с перевязанной рукой (вариация c05)",
            "кто_код": "c49",
            "субъект": "персонаж",
            "что_делает": "Хорус наносит удар; лидер уклоняется, падает, вскакивает и бросается под руку гиганта. Заражённый клинок входит Хорусу в правый бок между бронепластинами.",
            "зритель_понимает": "Лидер успешно проводит атаку и заражает Хоруса.",
            "акцент": "Уклонение, падение, рывок под руку и клинок в боку.",
        },
        5: {
            "тип": "действие",
            "кто": "Хорус — после ранения, в броне (вариация c07)",
            "кто_код": "c35",
            "субъект": "персонаж",
            "что_делает": "Хорус опускает взгляд на лезвие и кровь, после чего ударом швыряет противника к стене.",
            "зритель_понимает": "Хорус замечает рану и отвечает на нападение.",
            "акцент": "Взгляд на клинок и кровь, бросок противника.",
        },
        6: {
            "тип": "действие",
            "кто": "Хорус — после ранения, в броне (вариация c07)",
            "кто_код": "c35",
            "субъект": "персонаж",
            "что_делает": "Противник ударяется о стену и больше не поднимается. Хорус вырывает оружие из раны и отбрасывает его.",
            "зритель_понимает": "Лидер не поднимается, а Хорус извлекает клинок из раны.",
            "акцент": "Упавший лидер и вырванный из раны клинок.",
        },
    }
    units9 = _units(frame9, 9)
    for order, fields in logic9_changes.items():
        unit = next((row for row in units9 if int(row.get("порядок") or 0) == order), None)
        if unit is None:
            raise RuntimeError(f"ремонт: в сцене 9 нет звена {order}")
        unit.update(fields)
    touch_frame(9)
    stats["логика_9_переписана"] = len(logic9_changes)
    # В L3 слова уже заменены; реплика 1 теперь имеет речевое звено.
    shot_k4 = _shot(frame9, "S9-K4")
    if shot_k4 is not None:
        if "c07" not in _text(shot_k4.get("кто_где")) and "c07" not in _text(shot_k4.get("позы")):
            shot_k4["кто_где"] = f"{_text(shot_k4.get('кто_где'))} Хорус (c07).".strip()
        _add_code_to_camera(shot_k4, "c07")
        _set_shot_speech(shot_k4, [1], speech9)
    shot_k9 = _shot(frame9, "S9-K9")
    if shot_k9 is not None:
        _set_shot_speech(shot_k9, [2], speech9)

    # --- c17 в сцене 18 ---------------------------------------------------
    frame18 = ensure_scene(18)
    if _add_scene_char(frame18, "c17"):
        stats["персонаж_в_состав_сцен"] += 1
    unit1_18 = _unit(frame18, 18, 1)
    if unit1_18 is not None:
        unit1_18["кто"] = "Саул Тарвиц"
        unit1_18["кто_код"] = "c17"
        unit1_18["кто_база"] = "c17"
        unit1_18["что_делает"] = "Саул Тарвиц (c17) проходит из коленчатого тамбура во внутренний зал вместе с несколькими десятками c14. Тяжёлые подошвы гулко ударяют по рифлёным листам, поднимая у входа каменную пыль; хвост колонны проходит в зал."
    for order in (2, 4):
        unit = _unit(frame18, 18, order)
        if unit is not None:
            _append_text(unit, "что_делает", "Саул Тарвиц (c17) остаётся внутри зала до закрытия гермодвери.")
    for shot_id in _shot_ids(frame18):
        shot = _shot(frame18, shot_id)
        if shot is None:
            continue
        blob = f"{_text(shot.get('кто_где'))} {_text(shot.get('позы'))}"
        if "c17" not in blob:
            shot["кто_где"] = f"{_text(shot.get('кто_где'))} Саул Тарвиц (c17) проходит вместе с группой и остаётся внутри.".strip()
        _add_code_to_camera(shot, "c17")
    for card in _space_cards(space, 18, [1, 2, 4]):
        if _space_add_char(card, "c17", _text(by_code["c17"].name)):
            stats["c17_пространство"] += 1
    touch_frame(18)

    # --- c50 в сцене 6: переход после L12 --------------------------------
    frame6 = ensure_scene(6)
    c50 = _text(by_code["c50"].name)
    for shot_id in ("S6-K12", "S6-K13"):
        shot = _shot(frame6, shot_id)
        if shot is None:
            continue
        shot.update(_replace_code_text(shot, "c47", "c50"))
        _replace_code_in_camera(shot, "c47", "c50")
    unit12_6 = _unit(frame6, 6, 12)
    if unit12_6 is not None:
        _append_text(
            unit12_6,
            "что_делает",
            "После обстрела выжившие защитники переходят в вариант c50; их изменённое состояние сохраняется в дальнейших шотах.",
        )
    for card in _space_cards(space, 6, list(range(12, 17))):
        for side in ("до", "после"):
            section = _space_side(card, side)
            chars = []
            for person in section.get("персонажи") or []:
                if isinstance(person, Mapping) and _text(person.get("код")) == "c47":
                    updated = dict(person)
                    updated["код"] = "c50"
                    updated["имя"] = c50
                    chars.append(updated)
                else:
                    chars.append(person)
            if chars:
                section["персонажи"] = chars
                card[side] = section
    for card in _space_cards(space, 6, [12, 13]):
        if _space_add_char(card, "c50", c50):
            stats["c50_пространство"] += 1
    touch_frame(6)
    stats["c50_переход"] += 1

    # --- c51 в сцене 28: новый вариант после L14 -------------------------
    frame28 = ensure_scene(28)
    if _add_scene_char(frame28, c51):
        stats["персонаж_в_состав_сцен"] += 1
    for order in (14, 15):
        unit = _unit(frame28, 28, order)
        if unit is not None:
            unit["кто"] = _text(c51_entity.name)
            unit["кто_код"] = c51
            _append_text(unit, "что_делает", "Группа показана в новом варианте c51 после удара титана.")
    for shot_id in ("S28-K13", "S28-K14", "S28-K15"):
        shot = _shot(frame28, shot_id)
        if shot is None:
            continue
        shot.update(_replace_code_text(shot, "c41", c51))
        _replace_code_in_camera(shot, "c41", c51)
    for card in _space_cards(space, 28, [14, 15, 16]):
        if _space_replace_char(card, "c41", c51, _text(c51_entity.name)):
            stats["c51_пространство"] += 1
    for card in _space_cards(space, 28, [14, 15, 16]):
        if _space_add_char(card, c51, _text(c51_entity.name)):
            stats["c51_пространство"] += 1
    touch_frame(28)
    stats["c51_переход"] += 1

    # --- c23: остаётся в составе сцены, но вне видимых шотов 31 ----------
    frame31 = ensure_scene(31)
    for shot_id in ("S31-K3", "S31-K4"):
        shot = _shot(frame31, shot_id)
        if shot is None:
            continue
        for field in ("кто_где", "позы"):
            current = _text(shot.get(field))
            if current:
                shot[field] = re.sub(r"\bc23\b", "", current)
    unit2_31 = _unit(frame31, 31, 2)
    if unit2_31 is not None:
        _append_text(
            unit2_31,
            "что_делает",
            "Отведённые войска c23 находятся в транспортах вне кадра.",
        )
    touch_frame(31)

    # --- Чистка p10/p37/p38 из сцен 28 и 29 ------------------------------
    for scene, codes in ((28, {"p10"}), (29, {"p37", "p38"})):
        frame = ensure_scene(scene)
        names = {_text(by_code[code].name): code for code in codes if code in by_code}
        attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
        attrs["предметы"] = [
            value
            for value in (attrs.get("предметы") or [])
            if _remove_item_value(
                value,
                codes,
                {_text(by_code[code].name) for code in codes if code in by_code},
            )
            is not None
        ]
        frame.attrs = attrs
        for unit in _units(frame, scene):
            items = unit.get("предметы") or []
            kept = [
                item
                for item in items
                if not (
                    isinstance(item, Mapping) and _text(item.get("код")) in codes
                )
            ]
            if len(kept) != len(items):
                unit["предметы"] = kept
        for shot in (frame.attrs or {}).get("кадры") or []:
            if isinstance(shot, dict):
                shot["предметы"] = [
                    item
                    for item in (shot.get("предметы") or [])
                    if _text(item) not in codes
                ]
        for code in codes:
            _remove_code_from_shots(frame, _shot_ids(frame), code)
        for code in codes:
            entity = by_code.get(code)
            if entity is not None:
                if _space_remove_item(space, scene, code, _text(entity.name)):
                    stats["предметов_из_пространства"] += 1
        touch_frame(scene)
        for code in codes:
            if code in by_code and code in ("p37", "p38"):
                entity = by_code[code]
                if _set_frames(entity, []):
                    touch_entity(entity)
                if _archive_item(entity):
                    touch_entity(entity)
                    stats["архивировано_предметов"] += 1

    # --- p07: закрепить применение в сцене 29 -----------------------------
    if _add_frames(p07, ["сцена 29"]):
        touch_entity(p07)
        stats["предмет_кадры"] += 1
    for card in _space_cards(space, 29, [1, 2, 5, 6, 8]):
        if _space_add_item(card, "p07", _text(p07.name)):
            stats["p07_пространство"] += 1

    # --- p17: встроенный экран, сцена 20, L6 ------------------------------
    _set_item_attr_text(
        p17,
        "На корпусе установлен встроенный экран для служебного сообщения: он показывает надпись «Вирус завершил цикл и самоуничтожается», затем гаснет.",
    )
    touch_entity(p17)
    if _add_frames(p17, ["сцена 20"]):
        stats["предмет_кадры"] += 1
    unit6_20 = _unit(ensure_scene(20), 20, 6)
    if unit6_20 is not None:
        _add_item_unit(unit6_20, "p17", _text(p17.name))
        _append_text(
            unit6_20,
            "что_делает",
            "Экран погас; надпись больше не читается; итогом сцены остаётся сформировавшийся газовый слой.",
        )
    for card in _space_cards(space, 20, [5, 6]):
        if _space_add_item(card, "p17", _text(p17.name)):
            stats["p17_пространство"] += 1
    # Привязка p17 к шотам сцены 20 уже есть, но гарантируем её.
    frame20 = ensure_scene(20)
    for shot_id in ("S20-K4", "S20-K5"):
        shot = _shot(frame20, shot_id)
        if shot is not None and _add_item_shot(shot, "p17"):
            stats["предмет_в_шоты"] += 1
    touch_frame(20)

    # --- Карточки и кадры реестра предметов ------------------------------
    frames_by_code: dict[str, Sequence[str]] = {
        "p39": ["S9-K1", "S9-K2", "S9-K3"],
        "p40": ["S11-K9"],
        "p41": ["S11-K9"],
        "p31": ["S10-K1", "S10-K2", "S10-K3"],
        "p28": ["S11-K1", "S11-K13"],
    }
    for code, labels in frames_by_code.items():
        entity = by_code.get(code)
        if entity is not None and _set_frames(entity, labels):
            touch_entity(entity)
            stats["предмет_кадры"] += 1
    # p25/p30: разрешённая отчётом привязка к сценам вместо устаревших шотов.
    if _set_frames(p25, ["сцена 2", "сцена 4"]):
        touch_entity(p25)
        stats["предмет_кадры"] += 1
    if _set_frames(p30, ["сцена 6"]):
        touch_entity(p30)
        stats["предмет_кадры"] += 1
    for slot, labels in {
        "desk": ["S2-K8", "S2-K9"],
        "door": ["S2-K1", "S2-K2"],
        "chair": [f"S2-K{index}" for index in range(3, 11)] + [f"S4-K{index}" for index in (1, 2, 3)],
    }.items():
        entity = item(slot)
        if entity is not None and _set_frames(entity, labels):
            touch_entity(entity)
            stats["предмет_кадры"] += 1

    # --- Appearance: варианты внешности, которые ищет проверка -----------
    appearance_calls: list[tuple[int, list[str], str, str, str | None]] = []

    def shots_range(scene: int, numbers: Sequence[int]) -> list[str]:
        return [f"S{scene}-K{index}" for index in numbers]

    appearance_calls.extend(
        [
            (2, shots_range(2, range(1, 10)), "c01", "c31", None),
            (2, ["S2-K10"], "c01", "c31", "c32"),
            (4, shots_range(4, range(1, 5)), "c01", "c32", None),
            (6, shots_range(6, range(5, 12)), "c02", "c34", None),
            (6, ["S6-K12", "S6-K13"], "c47", "c50", None),
            (7, shots_range(7, range(1, 5)), "c02", "c34", None),
            (8, shots_range(8, range(1, 11)), "c05", "c49", None),
            (9, shots_range(9, range(1, 12)), "c05", "c49", None),
            (9, shots_range(9, range(5, 12)), "c07", "c35", None),
            (10, shots_range(10, range(1, 10)), "c07", "c36", None),
            (11, shots_range(11, range(1, 13)), "c07", "c36", None),
            (11, ["S11-K13"], "c07", "c36", "c37"),
            (26, shots_range(26, range(1, 11)), "c14", "c41", None),
            (28, shots_range(28, range(1, 13)), "c14", "c41", None),
            (28, shots_range(28, range(13, 16)), "c14", c51, None),
            (28, shots_range(28, range(1, 16)), "c17", "c42", None),
            (29, shots_range(29, range(1, 12)), "c14", "c41", None),
            (29, shots_range(29, range(1, 12)), "c17", "c42", None),
        ]
    )
    for scene, shot_ids, base, variant, change_to in appearance_calls:
        frame = ensure_scene(scene)
        changed = False
        for shot_id in shot_ids:
            shot = _shot(frame, shot_id)
            if shot is not None and _appearance(shot, base, variant, change_to):
                changed = True
        if changed:
            touch_frame(scene)
            stats["appearance"] += 1

    # --- речь сцены 4 и привязка шотов (после правок логики) --------------
    # Уже заполнена выше; повторная простановка не нужна.

    # --- Пометить изменённые объекты -------------------------------------
    for number in touched_frames:
        frame = frames.get(number)
        if frame is not None:
            flag_modified(frame, "attrs")
        stats["изменено_сцен"] += 1 if number in touched_frames else 0
    # стабильная статистика по числу сцен
    stats["изменено_сцен"] = len(touched_frames)
    for code in touched_entities:
        entity = by_code.get(code)
        if entity is not None:
            flag_modified(entity, "attrs")
    stats["изменено_карточек"] = len(touched_entities)

    return dict(stats), space


# --- Дубли предметов, уже описанные в карточках локаций/персонажей -------

_DUPLICATE_MARKERS = (
    "дубл",
    "стационарн",
    "повторно завед",
    "части локац",
    "части персонаж",
)
_ITEM_REF_LIST_KEYS = frozenset({"предметы", "items", "держит", "holding"})


def duplicate_item_codes(report: Mapping[str, Any]) -> list[str]:
    """p-коды, которые Integrity назвал дублями элементов карточек.

    Берём только проблемы с владельцем «Предметы» и явным признаком дубля;
    коды читаем из ``что_не_так`` и ``доказательство``. Это защищает от
    случайного удаления предметов из других пунктов отчёта.
    """
    codes: set[str] = set()
    problems = report.get("проблемы") if isinstance(report, Mapping) else None
    for problem in problems or []:
        if not isinstance(problem, Mapping):
            continue
        if _text(problem.get("нода_владелец")) != "Предметы":
            continue
        text = " ".join(
            _text(problem.get(field)) for field in ("что_не_так", "доказательство")
        )
        lowered = text.casefold()
        if not any(marker in lowered for marker in _DUPLICATE_MARKERS):
            continue
        codes.update(
            code.lower()
            for code in re.findall(r"\bp\d{2,}\b", text, flags=re.IGNORECASE)
        )
    return sorted(codes)


def _entity_is_archived(entity: Entity) -> bool:
    attrs = entity.attrs if isinstance(entity.attrs, Mapping) else {}
    return bool(attrs.get("archived") or attrs.get("inactive"))


def _clean_item_list(value: Any, codes: set[str], names: Mapping[str, str]) -> Any:
    if isinstance(value, list):
        out: list[Any] = []
        for item in value:
            if isinstance(item, Mapping):
                if (
                    _text(item.get("код")).lower() in codes
                    or _text(item.get("название") or item.get("name")) in names
                ):
                    continue
                out.append(_clean_item_refs(item, codes, names))
            elif isinstance(item, str):
                clean = _text(item)
                if clean.lower() in codes or clean in names:
                    continue
                out.append(_clean_item_refs(item, codes, names))
            else:
                out.append(_clean_item_refs(item, codes, names))
        return out
    if isinstance(value, str):
        clean = _text(value)
        if clean.lower() in codes or clean in names:
            return ""
        return _clean_item_refs(value, codes, names)
    return _clean_item_refs(value, codes, names)


def _clean_item_refs(value: Any, codes: set[str], names: Mapping[str, str]) -> Any:
    """Убрать p-ссылки на удаляемые предметы, сохранив текст сцены."""
    if isinstance(value, Mapping):
        result: dict[Any, Any] = {}
        for key, item in value.items():
            clean_key = _text(key)
            if clean_key.lower() in codes:
                continue
            if clean_key in {"кто_код", "код", "entity"} and isinstance(item, str):
                if _text(item).lower() in codes:
                    continue
            if clean_key == "changes" and isinstance(item, list):
                result[key] = [
                    _clean_item_refs(change, codes, names)
                    for change in item
                    if not (
                        isinstance(change, Mapping)
                        and (
                            _text(change.get("entity")).lower() in codes
                            or _text(change.get("код")).lower() in codes
                        )
                    )
                ]
                continue
            if clean_key in _ITEM_REF_LIST_KEYS:
                result[key] = _clean_item_list(item, codes, names)
                continue
            result[key] = _clean_item_refs(item, codes, names)
        return result
    if isinstance(value, list):
        out: list[Any] = []
        for item in value:
            if isinstance(item, Mapping) and _text(item.get("код")).lower() in codes:
                continue
            if isinstance(item, str) and _text(item).lower() in codes:
                continue
            out.append(_clean_item_refs(item, codes, names))
        return out
    if isinstance(value, str):
        clean = _text(value)
        if clean.lower() in codes:
            return ""
        return re.sub(
            r"\bp\d{2,}\b",
            lambda match: names.get(match.group(0).lower(), match.group(0)),
            value,
            flags=re.IGNORECASE,
        )
    return value


def _active_item_descriptions(
    entities: Sequence[Entity], old_entries: Sequence[Any]
) -> list[str]:
    old_by_name: dict[str, str] = {}
    for raw in old_entries:
        entry = _text(raw)
        if not entry:
            continue
        name = entry.split(" — ", 1)[0].strip()
        old_by_name.setdefault(name, entry)
    items = sorted(
        (
            entity
            for entity in entities
            if _text(entity.type) in {"prop", "item"}
            and _text(entity.code)
            and not _entity_is_archived(entity)
        ),
        key=lambda entity: int(_text(entity.code)[1:])
        if _text(entity.code)[1:].isdigit()
        else 999999,
    )
    out: list[str] = []
    for entity in items:
        name = _text(entity.name)
        if name in old_by_name:
            out.append(old_by_name[name])
            continue
        attrs = entity.attrs if isinstance(entity.attrs, Mapping) else {}
        description = _text(
            attrs.get("описание")
            or attrs.get("description")
            or attrs.get("описание_предмета")
        )
        out.append(f"{name} — {description}" if description else name)
    return out


async def apply_duplicate_item_cleanup(
    session: AsyncSession,
    project: Project,
    report: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Убрать дубли-предметы из реестра, сцен, Логики, Шотов и Пространства."""
    frames = _frame_map(
        (
            await session.execute(select(Frame).where(Frame.project_id == project.id))
        ).scalars().all()
    )
    entities = list(
        (
            await session.execute(select(Entity).where(Entity.project_id == project.id))
        ).scalars().all()
    )
    by_code = {_text(entity.code).lower(): entity for entity in entities if _text(entity.code)}
    requested = set(duplicate_item_codes(report))
    item_codes = {
        code
        for code in requested
        if code in by_code
        and _text(by_code[code].type) in {"prop", "item"}
        and not _entity_is_archived(by_code[code])
    }
    names = {code: _text(by_code[code].name) for code in item_codes}
    stats = {
        "режим": "удаление дублей предметов, описанных в карточках",
        "запрошенные_коды": sorted(requested),
        "удаленные_коды": sorted(item_codes),
        "не_найдены_в_реестре": sorted(requested - item_codes),
        "изменено_сцен": 0,
        "архивировано_предметов": 0,
    }
    space_path = space_artifact_path(project)
    if not space_path.is_file():
        raise RuntimeError(f"ремонт дублей: нет артефакта Пространства {space_path}")
    space = json.loads(space_path.read_text(encoding="utf-8"))
    if not item_codes:
        return stats, space

    for frame in frames.values():
        attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
        cleaned = _clean_item_refs(attrs, item_codes, names)
        if cleaned != attrs:
            frame.attrs = cleaned
            flag_modified(frame, "attrs")
            stats["изменено_сцен"] += 1

    for code in sorted(item_codes):
        entity = by_code[code]
        if _set_frames(entity, []):
            flag_modified(entity, "attrs")
        if _archive_item(entity):
            flag_modified(entity, "attrs")
            stats["архивировано_предметов"] += 1

    old_entries = project.item_descriptions
    if not isinstance(old_entries, list):
        old_entries = []
    old_count = len(old_entries)
    project.item_descriptions = _active_item_descriptions(entities, old_entries)
    flag_modified(project, "item_descriptions")
    stats["описаний_до"] = old_count
    stats["описаний_после"] = len(project.item_descriptions)

    meta = dict(project.meta or {}) if isinstance(project.meta, Mapping) else {}
    item_attrs = meta.get("item_attrs")
    if isinstance(item_attrs, dict):
        item_attrs = dict(item_attrs)
        for code in item_codes:
            item_attrs.pop(str(int(code[1:])), None)
            item_attrs.pop(code, None)
        meta["item_attrs"] = item_attrs
        project.meta = meta
        flag_modified(project, "meta")

    cleaned_space = _clean_item_refs(space, item_codes, names)
    return dict(stats), cleaned_space if isinstance(cleaned_space, dict) else {}

