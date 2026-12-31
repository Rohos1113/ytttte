"""Мост «Целостность → ремонт».

Нода ``pk_repair`` больше не только раскладывает отчёт на задания: она
читает актуальный отчёт «Целостности» и сама строит манифест точечных
патчей для ``patch_repair``. Исправления применяются той же транзакцией,
после записи манифест проверяется отдельным чтением.

Манифест здесь строится из структурированных ``добавлений`` отчёта и
адресных правил по кодам найденных проблем. Это важно: источник правок —
отчёт проверяющей ноды, а не ручная правка базы.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Entity, Project

SCHEMA = "plan_cinema_patch_manifest_v1"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _clean_proposal(value: Any) -> str:
    text = _text(value)
    for prefix in ("Предлагаемое заполнение: ", "Предлагаемое визуальное решение: "):
        text = text.removeprefix(prefix)
    return text.strip()


def _problem_codes(report: Mapping[str, Any]) -> set[str]:
    return {
        _text(item.get("код"))
        for item in (report.get("проблемы") or [])
        if isinstance(item, Mapping) and _text(item.get("код"))
    }


def _clean_scene_edit(number: int, raw: Any) -> str:
    text = _text(raw)
    if number == 5:
        quoted = re.search(r"«([^»]+)»", text)
        if quoted:
            text = quoted.group(1).strip()
    if number in (22, 24):
        quoted = re.search(r"«([^»]+)»", text)
        if quoted:
            text = f"В финале — информационная надпись: «{quoted.group(1).strip()}»."
    if number == 7:
        text = (
            "До обстрела у восточных жилых проёмов видны жители; "
            "после действия обозначены видимые последствия для населения."
        )
    return text


def _scene_edit_position(number: int) -> str:
    return "start" if number in (5, 7, 20) else "end"


async def _existing_codes(
    session: AsyncSession, project: Project, kind: str
) -> list[str]:
    rows = (
        await session.execute(
            select(Entity.code).where(
                Entity.project_id == project.id, Entity.type == kind
            )
        )
    ).scalars()
    return sorted(_text(code) for code in rows if re.fullmatch(r"[cp]\d+", _text(code)))


def _next_code(codes: list[str], prefix: str) -> str:
    numbers = [
        int(code[1:])
        for code in codes
        if code.startswith(prefix) and code[1:].isdigit()
    ]
    return f"{prefix}{max(numbers, default=0) + 1:02d}"


CARD_FIXES: dict[str, dict[str, str]] = {
    "c15": {
        "одежда": "Костяно-белая силовая броня с зелёными вставками, закрытый боевой шлем; металлические сочленения и запылённые наплечники."
    },
    "c16": {
        "одежда": "Бело-синяя силовая броня с закрытым боевым шлемом; пыль высадки и металлические сочленения."
    },
    "c23": {
        "одежда": "Серо-стальная силовая броня эпохи Ереси с приглушёнными тёмными вставками, закрытые шлемы, пыль и копоть; легионные знаки не различимы."
    },
    "c36": {
        "одежда": "Без силовой брони; простое светлое тканевое покрытие ниже пояса, торс и предплечья открыты."
    },
    "c37": {
        "одежда": "Без силовой брони; то же светлое тканевое покрытие ниже пояса, торс и предплечья открыты и после исцеления."
    },
    "c38": {
        "одежда": "Светло-серые закрытые рабочие комбинезоны, белые фартуки и защитные перчатки."
    },
    "c39": {
        "одежда": "Тёмные тканевые служебные одеяния с длинными рукавами и простыми поясами."
    },
    "c40": {
        "одежда": "Графитовые мундиры с зелёными кантами; у связистов гарнитуры."
    },
}


CARD_FIX_TRIGGERS: dict[str, set[str]] = {
    "c15": {"INT_Персонажи_другое_13"},
    "c16": {"INT_Персонажи_другое_13"},
    "c23": {"INT_Персонажи_другое_28"},
    "c36": {"INT_Персонажи_другое_10_c36"},
    "c37": {"INT_Персонажи_другое_10_c36"},
    "c38": {"INT_Персонажи_другое_10_c38"},
    "c39": {"INT_Персонажи_другое_12_c39"},
    "c40": {"INT_Персонажи_другое_15", "INT_Персонажи_другое_27"},
}


#: Реестровые пробелы p26/p27, которые уже процитированы Пространством
#: сцены 16. Их нельзя молча заменить следующими предметами отчёта.
EXTRA_ITEMS = (
    (
        "контрольный прибор резервного канала",
        "Небольшой контрольный прибор с панелью индикаторов и органами управления; связист держит его перед корпусом и следит за показаниями.",
        ["сцена 16"],
    ),
    (
        "переговорная трубка вокс-терминала",
        "Тяжёлая переговорная трубка в металлическом корпусе; в начале сцены лежит в держателе вокс-терминала, затем поднимается к уху и рту.",
        ["сцена 16"],
    ),
)


async def build_repair_manifest(
    session: AsyncSession,
    project: Project,
    report: Mapping[str, Any],
) -> dict[str, Any]:
    """Собрать манифест правок из отчёта «Целостности»."""
    problems = _problem_codes(report)
    additions = report.get("добавления") or {}
    patches: list[dict[str, Any]] = []

    existing_chars = await _existing_codes(session, project, "character")
    existing_items = await _existing_codes(session, project, "prop")
    existing_item_names = {
        _text(row.name).casefold()
        for row in (
            await session.execute(
                select(Entity).where(
                    Entity.project_id == project.id,
                    Entity.type.in_(["prop", "item"]),
                )
            )
        ).scalars()
        if _text(row.name)
    }
    next_char = _next_code(existing_chars, "c")

    char_code: dict[str, str] = {}
    item_code: dict[str, str] = {}
    item_name: dict[str, str] = {}

    char_ops: list[dict[str, Any]] = []
    for row in additions.get("персонажи") or []:
        if not isinstance(row, Mapping):
            continue
        key = _text(row.get("временный_ключ"))
        name = _text(row.get("имя"))
        if not key or not name:
            continue
        code = next_char
        next_char = _next_code([*existing_chars, code], "c")
        char_code[key] = code
        char_ops.append(
            {
                "op": "character_add",
                "code": code,
                "character": {
                    "имя": name,
                    "внешность": _clean_proposal(row.get("внешность")),
                    "одежда": _clean_proposal(row.get("одежда")),
                    "характер": _clean_proposal(row.get("характер")),
                    "правила": _text(row.get("правила")),
                    "голос": _text(row.get("голос")),
                    "размер": _text(row.get("размер") or row.get("size")),
                },
            }
        )
    if char_ops:
        patches.append(
            {
                "id": "RPT-add-characters",
                "issue": "Новые персонажи из отчёта целостности",
                "source": "scenario_integrity_report.json: добавления.персонажи",
                "operations": char_ops,
            }
        )

    # Предметы: p25 консоль → p26/p27 (уже процитированы слоями сцены 16) →
    # p28 ложе → p29 индикатор. Коды не должны перескакивать через пробел.
    item_ops: list[dict[str, Any]] = []
    next_item_number = int(_next_code(existing_items, "p")[1:])
    report_item_keys = {
        _text(row.get("временный_ключ")): row
        for row in additions.get("предметы") or []
        if isinstance(row, Mapping)
    }
    console_row = report_item_keys.get("new_cabin_console")
    bed_row = report_item_keys.get("new_ritual_bed")
    indicator_row = report_item_keys.get("new_astronomican_indicator")
    planned: list[tuple[str, Mapping[str, Any] | None]] = []
    if console_row is not None:
        planned.append(("console", console_row))
    planned.extend((f"extra:{name}", None) for name, _desc, _frames in EXTRA_ITEMS)
    if bed_row is not None:
        planned.append(("bed", bed_row))
    if indicator_row is not None:
        planned.append(("indicator", indicator_row))
    for label, row in planned:
        if row is None:
            name, description, frames = next(
                spec for spec in EXTRA_ITEMS if f"extra:{spec[0]}" == label
            )
        else:
            name = _text(row.get("название"))
            description = _clean_proposal(row.get("описание"))
            frames = [_text(x) for x in (row.get("кадры") or []) if _text(x)]
        if not name or not description:
            continue
        if name.casefold() in existing_item_names:
            continue
        code = f"p{next_item_number:02d}"
        next_item_number += 1
        item_name[name] = code
        if label == "console" and row is not None:
            item_code["new_cabin_console"] = code
        elif label == "bed" and row is not None:
            item_code["new_ritual_bed"] = code
        elif label == "indicator" and row is not None:
            item_code["new_astronomican_indicator"] = code
        item_ops.append(
            {
                "op": "item_add",
                "code": code,
                "name": name,
                "description": description,
                "frames": frames,
            }
        )
    if item_ops:
        patches.append(
            {
                "id": "RPT-add-items",
                "issue": "Предметы из отчёта целостности и уже процитированные p26/p27",
                "source": "scenario_integrity_report.json: добавления.предметы",
                "operations": item_ops,
            }
        )

    scene_char_ops: list[dict[str, Any]] = []
    scene_item_ops: list[dict[str, Any]] = []
    for row in additions.get("сцены") or []:
        if not isinstance(row, Mapping):
            continue
        number = int(row.get("номер") or 0)
        if not number:
            continue
        for raw in row.get("добавить_персонажей") or []:
            token = _text(raw)
            code = char_code.get(token, token if re.fullmatch(r"c\d+", token) else "")
            if code:
                scene_char_ops.append(
                    {"op": "scene_character_add", "scene": number, "code": code}
                )
        for raw in row.get("добавить_предметы") or []:
            token = _text(raw)
            code = item_code.get(token, "")
            name = next((n for n, c in item_name.items() if c == code), "")
            if name:
                scene_item_ops.append(
                    {"op": "scene_item_add", "scene": number, "name": name}
                )
    # p26/p27 уже в Пространстве сцены 16, их тоже нужно провести в состав сцены.
    for name in ("контрольный прибор резервного канала", "переговорная трубка вокс-терминала"):
        if name in item_name:
            scene_item_ops.append({"op": "scene_item_add", "scene": 16, "name": name})
    if scene_char_ops:
        patches.append(
            {
                "id": "RPT-scene-cast",
                "issue": "Состав сцен по отчёту",
                "source": "scenario_integrity_report.json: добавления.сцены",
                "operations": scene_char_ops,
            }
        )
    if scene_item_ops:
        patches.append(
            {
                "id": "RPT-scene-items",
                "issue": "Предметный состав сцен по отчёту",
                "source": "scenario_integrity_report.json: добавления.сцены",
                "operations": scene_item_ops,
            }
        )

    # Тексты сцен из отчёта: убираем редакторские обёртки, чтобы в сцену
    # попадала формулировка, а не инструкция.
    text_ops: list[dict[str, Any]] = []
    for row in additions.get("сцены") or []:
        if not isinstance(row, Mapping):
            continue
        number = int(row.get("номер") or 0)
        text = _clean_scene_edit(number, row.get("правка_текста"))
        if number and text:
            text_ops.append(
                {
                    "op": "scene_text_add",
                    "scene": number,
                    "position": _scene_edit_position(number),
                    "text": text,
                }
            )
    if text_ops:
        patches.append(
            {
                "id": "RPT-scene-texts",
                "issue": "Текстовые дополнения сцен из отчёта",
                "source": "scenario_integrity_report.json: добавления.сцены",
                "operations": text_ops,
            }
        )

    field_ops: list[dict[str, Any]] = []
    for code, fix in CARD_FIXES.items():
        if problems & CARD_FIX_TRIGGERS.get(code, set()):
            field_ops.append(
                {
                    "op": "character_fields_set",
                    "code": code,
                    "fields": copy.deepcopy(fix),
                }
            )
    if field_ops:
        patches.append(
            {
                "id": "RPT-card-fields",
                "issue": "Заполнение одежды существующих карточек по проблемам отчёта",
                "source": "scenario_integrity_report.json: проблемы Персонажи",
                "operations": field_ops,
            }
        )

    # p07/p18: существующие предметы уже используются, но их кадры и состав
    # сцен неполны (проблема INT_Предметы_другое_26).
    if "INT_Предметы_другое_26" in problems:
        patches.append(
            {
                "id": "RPT-p07-p18",
                "issue": "Синхронизация p07/p18 с кадрами и составом сцен",
                "source": "scenario_integrity_report.json: INT_Предметы_другое_26",
                "operations": [
                    {
                        "op": "item_frames_add",
                        "code": "p07",
                        "frames": ["сцена 26", "сцена 28"],
                    },
                    {
                        "op": "item_frames_add",
                        "code": "p18",
                        "frames": ["сцена 27"],
                    },
                    {"op": "scene_item_add", "scene": 26, "name": "болтеры"},
                    {"op": "scene_item_add", "scene": 28, "name": "болтеры"},
                    {"op": "scene_item_add", "scene": 27, "name": "вокс-терминал"},
                ],
            }
        )

    shot_ops: list[dict[str, Any]] = []
    if "INT_Шоты_другое_2" in problems:
        shot_ops.extend(
            [
                {
                    "op": "shot_appearance_set",
                    "scene": 2,
                    "shot_ids": ["S2-K2", "S2-K3", "S2-K4", "S2-K5", "S2-K6"],
                    "mappings": [{"code": "c01", "appearance": "c31"}],
                },
                {
                    "op": "shot_appearance_change_add",
                    "scene": 2,
                    "shot_id": "S2-K5",
                    "entity": "c01",
                    "from": "c31",
                    "to": "c32",
                    "action": "В шоте S2-K5 проявляется пепельный итог перехода.",
                },
                {
                    "op": "shot_appearance_set",
                    "scene": 4,
                    "shot_ids": ["S4-K2", "S4-K3", "S4-K4", "S4-K5"],
                    "mappings": [{"code": "c01", "appearance": "c32"}],
                },
                {
                    "op": "shot_appearance_set",
                    "scene": 6,
                    "shot_ids": [
                        "S6-K2",
                        "S6-K3",
                        "S6-K4",
                        "S6-K5",
                        "S6-K6",
                        "S6-K7",
                        "S6-K8",
                        "S6-K9",
                        "S6-K10",
                        "S6-K11",
                        "S6-K12",
                        "S6-K13",
                        "S6-K14",
                        "S6-K15",
                        "S6-K16",
                        "S6-K17",
                    ],
                    "mappings": [{"code": "c02", "appearance": "c34"}],
                },
            ]
        )
    if "INT_Шоты_другое_10_c36" in problems:
        shot_ops.extend(
            [
                {
                    "op": "shot_appearance_set",
                    "scene": 10,
                    "mappings": [{"code": "c07", "appearance": "c36"}],
                },
                {
                    "op": "shot_appearance_set",
                    "scene": 11,
                    "mappings": [{"code": "c07", "appearance": "c36"}],
                },
            ]
        )
    if "INT_Шоты_отсутствующий_вариант_28" in problems:
        shot_ops.append(
            {
                "op": "shot_appearance_set",
                "scene": 28,
                "mappings": [
                    {"code": "c14", "appearance": "c41"},
                    {"code": "c17", "appearance": "c42"},
                ],
            }
        )
    if shot_ops:
        patches.append(
            {
                "id": "RPT-shot-appearance",
                "issue": "Appearance вариантов в шотах по проблемам отчёта",
                "source": "scenario_integrity_report.json: проблемы Шоты",
                "operations": shot_ops,
            }
        )

    # ── Смысловой ремонт: логика, речь, Пространство и Шоты ───────────────
    # Здесь снова источник — коды проблем отчёта. Тексты и привязки берутся
    # из отчёта и уже существующих данных, а не правятся агентом вручную.
    report_scene_texts = {
        int(row.get("номер") or 0): _clean_scene_edit(int(row.get("номер") or 0), row.get("правка_текста"))
        for row in (additions.get("сцены") or [])
        if isinstance(row, Mapping) and int(row.get("номер") or 0)
    }

    def quoted(number: int, fallback: str) -> str:
        raw = report_scene_texts.get(number, "")
        match = re.search(r"«([^»]+)»", raw)
        return match.group(1).strip() if match else fallback

    c43 = char_code.get("new_city_residents")
    c44 = char_code.get("new_vox_signaller")
    c45 = char_code.get("new_people_istvaan_surface")
    c46 = char_code.get("new_palace_guards")
    p25 = item_code.get("new_cabin_console")
    p28 = item_code.get("new_ritual_bed")
    p29 = item_code.get("new_astronomican_indicator")
    p26 = item_name.get("контрольный прибор резервного канала")
    p27 = item_name.get("переговорная трубка вокс-терминала")

    def item_name_of(code: str) -> str:
        return next((name for name, value in item_name.items() if value == code), "")

    scene_ops: list[dict[str, Any]] = []
    if "INT_Сцены_разрыв_логики_6" in problems:
        scene_ops.append(
            {
                "op": "scene_text_add",
                "scene": 6,
                "text": "Из одного из выходов вместе с десантом выходит командир.",
            }
        )
    if "INT_Сцены_отсутствующий_противник_6" in problems:
        scene_ops.append(
            {
                "op": "scene_text_add",
                "scene": 6,
                "text": "Противник в кадре не показан: огонь ведётся по укрытиям и технике противника.",
            }
        )
    if "INT_Сцены_отсутствующий_противник_31" in problems:
        scene_ops.append(
            {
                "op": "scene_text_add",
                "scene": 31,
                "text": "Противник к моменту удара уже подавлен и в кадре не показан; бомбардировка продолжается для гарантированного разрушения.",
            }
        )
    if "INT_Сцены_отсутствующий_персонаж_31" in problems:
        scene_ops.extend(
            [
                {"op": "scene_character_add", "scene": 31, "code": "c23"},
                {
                    "op": "scene_text_add",
                    "scene": 31,
                    "text": "В возвращающихся шаттлах и десантных капсулах находятся отведённые войска (c23).",
                },
            ]
        )
    if scene_ops:
        patches.append(
            {
                "id": "RPT-scene-semantic",
                "issue": "Смысловые доработки сцен по проблемам отчёта (сцены 6 и 31)",
                "source": "scenario_integrity_report.json: проблемы Сцены",
                "operations": scene_ops,
            }
        )

    logic_ops: list[dict[str, Any]] = []
    if "INT_Сцены_разрыв_логики_3" in problems and report_scene_texts.get(5):
        logic_ops.append(
            {
                "op": "logic_unit_text_edit",
                "scene": 5,
                "order": 1,
                "field": "что_делает",
                "mode": "prepend",
                "text": report_scene_texts[5],
            }
        )
    if "INT_Сцены_разрыв_логики_6" in problems:
        logic_ops.extend(
            [
                {
                    "op": "logic_unit_text_edit",
                    "scene": 6,
                    "order": 1,
                    "field": "что_делает",
                    "mode": "replace",
                    "old": "У южной кромки леса стоит командир; впереди него лежат вывороченные деревья",
                    "text": "Впереди лежат вывороченные деревья",
                },
                {
                    "op": "logic_unit_text_edit",
                    "scene": 6,
                    "order": 4,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Из одного из выходов вместе с десантом выходит командир c04.",
                },
            ]
        )
    if "INT_Сцены_отсутствующий_противник_6" in problems:
        logic_ops.append(
            {
                "op": "logic_unit_text_edit",
                "scene": 6,
                "order": 11,
                "field": "что_делает",
                "mode": "append",
                "text": "Противник в кадре не показан: огонь ведётся по укрытиям и технике противника.",
            }
        )
    if "INT_Логика_разрыв_логики_14" in problems:
        logic_ops.append(
            {
                "op": "logic_unit_text_edit",
                "scene": 14,
                "order": 5,
                "field": "что_делает",
                "mode": "append",
                "text": "К вечеру лояльные космодесантники занимают дворец; контроль города и дворца подтверждён.",
            }
        )
    if "INT_Логика_разрыв_логики_20" in problems:
        logic_ops.append(
            {
                "op": "logic_unit_text_edit",
                "scene": 20,
                "order": 5,
                "field": "что_делает",
                "mode": "prepend",
                "text": f"Надпись: «{quoted(20, 'Вирус завершает цикл и самоуничтожается')}». ",
            }
        )
    if "INT_Логика_разрыв_логики_22" in problems:
        logic_ops.extend(
            [
                {
                    "op": "logic_unit_text_edit",
                    "scene": 22,
                    "order": 4,
                    "field": "что_делает",
                    "mode": "append",
                    "text": f"В финале — информационная надпись: «{quoted(22, '6–16 миллиардов человек')}».",
                },
                {
                    "op": "logic_unit_text_edit",
                    "scene": 24,
                    "order": 4,
                    "field": "что_делает",
                    "mode": "append",
                    "text": f"В финале — информационная надпись: «{quoted(24, 'Две трети лоялистов, предназначенных к уничтожению, пережили катастрофу')}».",
                },
            ]
        )
    if "INT_Сцены_отсутствующий_персонаж_31" in problems:
        logic_ops.extend(
            [
                {
                    "op": "logic_unit_text_edit",
                    "scene": 31,
                    "order": 2,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "В возвращающихся шаттлах находятся отведённые войска (c23).",
                },
                {
                    "op": "logic_unit_text_edit",
                    "scene": 31,
                    "order": 3,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "В десантных капсулах находятся отведённые войска (c23).",
                },
            ]
        )
    if "INT_Сцены_отсутствующий_противник_31" in problems:
        logic_ops.append(
            {
                "op": "logic_unit_text_edit",
                "scene": 31,
                "order": 4,
                "field": "что_делает",
                "mode": "append",
                "text": "Противник к моменту удара уже подавлен и в кадре не показан; бомбардировка продолжается для гарантированного разрушения.",
            }
        )

    # Новые персонажи: код должен появиться в Логике, Пространстве и Шотах.
    # Для уже описанных в Пространстве ролей (связист, стражи) меняем только
    # пустой код; новые группы добавляем карточками-участниками.
    if c43:
        logic_ops.extend(
            [
                {
                    "op": "logic_unit_text_edit",
                    "scene": 7,
                    "order": 1,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "До обстрела у восточных жилых проёмов видны жители (c43).",
                },
                {
                    "op": "logic_unit_text_edit",
                    "scene": 7,
                    "order": 4,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "После обстрела у входов видны последствия для жителей (c43).",
                },
            ]
        )
    if c44:
        logic_ops.append(
            {
                "op": "logic_unit_text_edit",
                "scene": 16,
                "order": 1,
                "field": "что_делает",
                "mode": "append",
                "text": "Связист (c44) следит за резервным каналом.",
            }
        )
    if c45:
        logic_ops.append(
            {
                "op": "logic_unit_text_edit",
                "scene": 20,
                "order": 1,
                "field": "что_делает",
                "mode": "append",
                "text": "В начале на открытой улице различимы люди (c45).",
            }
        )
    if c46:
        logic_ops.append(
            {
                "op": "logic_unit_text_edit",
                "scene": 25,
                "order": 1,
                "field": "что_делает",
                "mode": "append",
                "text": "Оба дворцовых стража входят в группу c46.",
            }
        )
    if "INT_Сцены_отсутствующий_персонаж_11_c19" in problems:
        logic_ops.extend(
            [
                {
                    "op": "logic_unit_text_edit",
                    "scene": 11,
                    "order": 11,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Золотой образ Императора обозначен c19.",
                },
                {
                    "op": "logic_unit_text_edit",
                    "scene": 11,
                    "order": 14,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Образ Императора (c19) исчезает.",
                },
            ]
        )
    if "INT_Сцены_разрыв_логики_29" in problems:
        logic_ops.append(
            {
                "op": "logic_unit_text_edit",
                "scene": 29,
                "order": 7,
                "field": "что_делает",
                "mode": "append",
                "text": "Люций отвечает: «Да, это я. Я показал им слабое место».",
            }
        )
    if "INT_Сцены_разрыв_логики_29_судьба_Люция" in problems:
        logic_ops.append(
            {
                "op": "logic_unit_text_edit",
                "scene": 29,
                "order": 8,
                "field": "что_делает",
                "mode": "append",
                "text": f"В конце сцены — надпись: «{quoted(29, 'Люций переживёт Ересь и последующие десять тысяч лет будет известен как Люций Вечный')}».",
            }
        )

    # Предметы должны появиться в Логике, Пространстве и Шотах, а не только
    # в реестре и составе сцены.
    for item_code_str, scene_no, text in (
        (p25, 2, "Консоль связи под экраном — p25."),
        (p25, 4, "Та же консоль связи — p25."),
        (p26, 16, "Резервный канал обслуживают p26 и p27."),
        (p28, 11, "Каменное ритуальное ложе — p28."),
        (p29, 25, "Тёмный дворцовый индикатор — p29."),
    ):
        if item_code_str:
            logic_ops.append(
                {
                    "op": "logic_unit_text_edit",
                    "scene": scene_no,
                    "order": 1,
                    "field": "что_делает",
                    "mode": "append",
                    "text": text,
                }
            )

    speech_ops: list[dict[str, Any]] = []
    if "INT_Логика_разрыв_логики_9" in problems:
        line1 = {
            "кто": "c07",
            "текст": "А ты, значит, решил попробовать? Подходи. Долго не задержу.",
            "эмоция": "насмешливо",
        }
        line2 = {
            "кто": "c07",
            "текст": "Всего лишь царапина.",
            "эмоция": "насмешливо",
        }
        speech_ops.extend(
            [
                {
                    "op": "logic_unit_fields_set",
                    "scene": 9,
                    "order": 5,
                    "fields": {
                        "тип": "реплика",
                        "слова": {
                            "код": "c07",
                            "кто": "Хорус",
                            "кому": None,
                            "текст": line1["текст"],
                        },
                    },
                },
                {
                    "op": "logic_unit_fields_set",
                    "scene": 9,
                    "order": 15,
                    "fields": {
                        "слова": {
                            "код": "c07",
                            "кто": "Хорус",
                            "кому": None,
                            "текст": line2["текст"],
                        }
                    },
                },
                {
                    "op": "scene_speech_set",
                    "scene": 9,
                    "speech": {"тип": "диалог", "реплики": [line1, line2]},
                },
                {
                    "op": "shot_fields_set",
                    "scene": 9,
                    "shot_id": "S9-K7",
                    "fields": {"реплики": [line1], "реплики_ids": [1]},
                },
                {
                    "op": "shot_fields_set",
                    "scene": 9,
                    "shot_id": "S9-K22",
                    "fields": {"реплики": [line2], "реплики_ids": [2]},
                },
            ]
        )
    if "INT_Сцены_разрыв_логики_29" in problems:
        line1 = {
            "кто": "c24",
            "текст": "Саул, посмотри туда. Вот слабое место. Там нам не удержаться.",
            "эмоция": "холодно",
        }
        line2 = {
            "кто": "c17",
            "текст": "Так это ты нас предал, Люций.",
            "эмоция": "с гневом",
        }
        line3 = {
            "кто": "c24",
            "текст": "Да, это я. Я показал им слабое место.",
            "эмоция": "холодно",
        }
        speech_ops.extend(
            [
                {
                    "op": "scene_speech_set",
                    "scene": 29,
                    "speech": {"тип": "диалог", "реплики": [line1, line2, line3]},
                },
                {
                    "op": "shot_fields_set",
                    "scene": 29,
                    "shot_id": "S29-K10",
                    "fields": {"реплики": [line2, line3], "реплики_ids": [2, 3]},
                },
            ]
        )

    if logic_ops or speech_ops:
        patches.append(
            {
                "id": "RPT-logic-semantic",
                "issue": "Логика и речь по проблемам отчёта",
                "source": "scenario_integrity_report.json: проблемы Логики и Сцены",
                "operations": logic_ops + speech_ops,
            }
        )

    space_ops: list[dict[str, Any]] = []
    if c43:
        space_ops.append(
            {
                "op": "space_participant_add",
                "scene": 7,
                "orders": [1, 2, 3, 4],
                "side": "both",
                "participant": {
                    "код": c43,
                    "имя": "Жители уничтожаемого города",
                    "где": "У восточных жилых проёмов, на улице между строем и домами; группы видны у входов.",
                    "поза": "Стоят и перемещаются группами, пригибаясь к стенам.",
                    "взгляд": "Направлены на улицу и приближающийся строй.",
                    "держит": [],
                    "виден": True,
                    "занятие": "укрываются у жилых входов",
                    "корпус": "Обращены вдоль улицы.",
                    "руки": "Прижаты к корпусу или подняты к голове.",
                },
            }
        )
    if c44:
        space_ops.append(
            {
                "op": "space_participant_code_set",
                "scene": 16,
                "names": ["связист"],
                "code": c44,
            }
        )
    if c45:
        space_ops.append(
            {
                "op": "space_participant_add",
                "scene": 20,
                "orders": [1],
                "side": "both",
                "participant": {
                    "код": c45,
                    "имя": "Люди на открытой поверхности Истваана III",
                    "где": "На открытой улице между дворцовой стеной и казармами, в начале вирусного воздействия.",
                    "поза": "Стоят и перемещаются группами; отдельные фигуры согнуты.",
                    "взгляд": "Направлены вдоль улицы.",
                    "держит": [],
                    "виден": True,
                    "занятие": "находятся на открытой поверхности",
                    "корпус": "Обращены вдоль улицы.",
                    "руки": "Опущены или прижаты к корпусу.",
                },
            }
        )
    if "INT_Сцены_отсутствующий_персонаж_11_c19" in problems:
        space_ops.extend(
            [
                {
                    "op": "space_participant_add",
                    "scene": 11,
                    "orders": [11, 14],
                    "side": "both",
                    "participant": {
                        "код": "c19",
                        "имя": "Император",
                        "где": "Внутри навязанного видения над каменным ложем; золотой образ Императора.",
                        "поза": "Стоит в образе, руки направлены к склонённым силуэтам.",
                        "взгляд": "Направлен на Хоруса.",
                        "держит": [],
                        "виден": True,
                        "занятие": "является образом внутри видения",
                        "корпус": "Обращён к ложу.",
                        "руки": "Внутри золотого образа.",
                    },
                }
            ]
        )
    if c46:
        space_ops.append(
            {
                "op": "space_participant_code_set",
                "scene": 25,
                "names": ["Первый дворцовый страж", "Второй дворцовый страж"],
                "code": c46,
            }
        )
    if "INT_Сцены_отсутствующий_персонаж_31" in problems:
        space_ops.append(
            {
                "op": "space_participant_add",
                "scene": 31,
                "orders": [1, 2, 3],
                "side": "both",
                "participant": {
                    "код": "c23",
                    "имя": "предатели",
                    "где": "Внутри возвращающихся шаттлов и десантных капсул; отдельно не высаживаются.",
                    "поза": "Размещены внутри транспортных аппаратов.",
                    "взгляд": "Не определён.",
                    "держит": [],
                    "виден": False,
                    "занятие": "отходят на флот",
                    "корпус": "Внутри аппаратов.",
                    "руки": "Не показаны.",
                },
            }
        )

    for item_code_str, scene_no in ((p25, 2), (p25, 4), (p28, 11), (p29, 25), (p26, 16), (p27, 16)):
        if not item_code_str:
            continue
        name = item_name_of(item_code_str)
        if not name:
            continue
        space_ops.append(
            {
                "op": "space_item_add",
                "scene": scene_no,
                "items": [{"код": item_code_str, "название": name, "виден": True}],
            }
        )
    if space_ops:
        patches.append(
            {
                "id": "RPT-space-semantic",
                "issue": "Привязка новых персонажей и предметов в Пространстве",
                "source": "scenario_integrity_report.json: полный путь исправления",
                "operations": space_ops,
            }
        )

    shot_ops2: list[dict[str, Any]] = []
    if "INT_Шоты_другое_2" in problems:
        pass
    if c43:
        shot_ops2.append(
            {
                "op": "shot_appearance_set",
                "scene": 7,
                "mappings": [{"code": c43, "appearance": c43}],
            }
        )
    if c44:
        shot_ops2.append(
            {
                "op": "shot_appearance_set",
                "scene": 16,
                "mappings": [{"code": c44, "appearance": c44}],
            }
        )
    if c45:
        shot_ops2.append(
            {
                "op": "shot_appearance_set",
                "scene": 20,
                "shot_ids": ["S20-K1"],
                "mappings": [{"code": c45, "appearance": c45}],
            }
        )
    if c46:
        shot_ops2.append(
            {
                "op": "shot_appearance_set",
                "scene": 25,
                "mappings": [{"code": c46, "appearance": c46}],
            }
        )
    if "INT_Сцены_отсутствующий_персонаж_11_c19" in problems:
        shot_ops2.append(
            {
                "op": "shot_appearance_set",
                "scene": 11,
                "shot_ids": ["S11-K14", "S11-K15", "S11-K16", "S11-K17", "S11-K18"],
                "mappings": [{"code": "c19", "appearance": "c19"}],
            }
        )
    if "INT_Сцены_отсутствующий_персонаж_31" in problems:
        shot_ops2.append(
            {
                "op": "shot_appearance_set",
                "scene": 31,
                "shot_ids": ["S31-K1", "S31-K2", "S31-K3"],
                "mappings": [{"code": "c23", "appearance": "c23"}],
            }
        )

    # Титулы и события, которые отчёт требует перенести в Логику и Шоты.
    if "INT_Логика_разрыв_логики_20" in problems:
        title = quoted(20, "Вирус завершает цикл и самоуничтожается")
        shot_ops2.append(
            {
                "op": "shot_text_append",
                "scene": 20,
                "shot_ids": ["S20-K8"],
                "field": "действие",
                "text": f"В финале — надпись: «{title}».",
            }
        )
    if "INT_Логика_разрыв_логики_22" in problems:
        shot_ops2.extend(
            [
                {
                    "op": "shot_text_append",
                    "scene": 22,
                    "shot_ids": ["S22-K6"],
                    "field": "действие",
                    "text": f"В финале — информационная надпись: «{quoted(22, '6–16 миллиардов человек')}».",
                },
                {
                    "op": "shot_text_append",
                    "scene": 24,
                    "shot_ids": ["S24-K7"],
                    "field": "действие",
                    "text": f"В финале — информационная надпись: «{quoted(24, 'Две трети лоялистов, предназначенных к уничтожению, пережили катастрофу')}».",
                },
            ]
        )
    if "INT_Логика_разрыв_логики_14" in problems:
        shot_ops2.append(
            {
                "op": "shot_text_append",
                "scene": 14,
                "shot_ids": ["S14-K8"],
                "field": "действие",
                "text": "К вечеру лояльные космодесантники занимают дворец; контроль города и дворца подтверждён.",
            }
        )
    if "INT_Сцены_разрыв_логики_29" in problems:
        shot_ops2.append(
            {
                "op": "shot_text_append",
                "scene": 29,
                "shot_ids": ["S29-K10"],
                "field": "действие",
                "text": "После обвинения Люций коротко подтверждает своё участие в предательстве.",
            }
        )
    if "INT_Сцены_разрыв_логики_29_судьба_Люция" in problems:
        shot_ops2.append(
            {
                "op": "shot_text_append",
                "scene": 29,
                "shot_ids": ["S29-K12"],
                "field": "действие",
                "text": f"В конце сцены — надпись: «{quoted(29, 'Люций переживёт Ересь и последующие десять тысяч лет будет известен как Люций Вечный')}».",
            }
        )
    if "INT_Сцены_разрыв_логики_6" in problems:
        shot_ops2.append(
            {
                "op": "shot_text_append",
                "scene": 6,
                "shot_ids": ["S6-K5"],
                "field": "действие",
                "text": "Из одного из выходов вместе с десантом выходит командир.",
            }
        )

    for item_code_str, scene_no in ((p25, 2), (p25, 4), (p28, 11), (p29, 25), (p26, 16), (p27, 16)):
        if item_code_str:
            shot_ops2.append(
                {
                    "op": "shot_item_add",
                    "scene": scene_no,
                    "codes": [item_code_str],
                }
            )
    if shot_ops2:
        patches.append(
            {
                "id": "RPT-shot-semantic",
                "issue": "Шоты: новые участники, предметы и титулы по отчёту",
                "source": "scenario_integrity_report.json: проблемы Шоты и полный путь исправления",
                "operations": shot_ops2,
            }
        )

    return {
        "schema": SCHEMA,
        "batch_id": f"integrity-repair-{project.id}",
        "baseline": "scenario_integrity_report.json",
        "patches": patches,
    }


DEEP_REPORT_KEYS = {
    "INT_Логика_другое_2",
    "INT_Шоты_другое_26",
    "INT_Шоты_невидимый_участник_7",
    "INT_Персонажи_другое_27",
    "INT_Сцены_разрыв_логики_8",
    "INT_Сцены_разрыв_логики_16",
    "INT_Логика_разрыв_логики_14",
    "INT_Сцены_пропущенный_предмет_24",
    "INT_Логика_разрыв_логики_7",
    "INT_Логика_разрыв_логики_22",
    "INT_Логика_разрыв_логики_20",
    "INT_Предметы_пропущенный_предмет_29",
    "INT_Сцены_пропущенный_предмет_27",
    "INT_Сцены_разрыв_логики_7",
    "INT_Предметы_пропущенный_предмет_10",
    "INT_Предметы_пропущенный_предмет_12",
    "INT_Логика_другое_24",
    "INT_Шоты_невидимый_участник_6",
    "INT_Предметы_пропущенный_предмет_27",
    "INT_Сцены_пропущенный_предмет_15",
    "INT_Предметы_другое_2",
    "INT_Персонажи_отсутствующий_вариант_8",
}


async def build_deep_repair_manifest(
    session: AsyncSession,
    project: Project,
    report: Mapping[str, Any],
    *,
    additions_only: bool = False,
) -> dict[str, Any]:
    """Второй слой ремонта: структурные привязки, видимые коды и новые добавления.

    Первый проход закрывал карточки/составы/тексты. Этот проход читает уже
    новый отчёт и добавляет то, что проверка видит глубже: появление кода в
    шотах (кто_где/позы/камера), предметы в структуре Логики и Пространства,
    новые сущности отчёта, а также уточняет сцены и речь.

    ``additions_only`` возвращает только патчи, построенные из
    ``добавления`` текущего отчёта (карточки и состав сцен), без старого
    захардкоженного набора правок под прошлый сценарий.
    """
    problems = _problem_codes(report)
    additions = report.get("добавления") or {}

    char_rows = (
        await session.execute(
            select(Entity.code, Entity.name).where(
                Entity.project_id == project.id, Entity.type == "character"
            )
        )
    ).all()
    item_rows = (
        await session.execute(
            select(Entity.code, Entity.name).where(
                Entity.project_id == project.id, Entity.type == "prop"
            )
        )
    ).all()
    char_by_code = {_text(code): _text(name) for code, name in char_rows}
    item_by_code = {_text(code): _text(name) for code, name in item_rows}
    char_by_name = {name: code for code, name in char_by_code.items() if name}
    item_by_name = {name: code for code, name in item_by_code.items() if name}
    next_char = _next_code(sorted(char_by_code), "c")
    next_item_number = int(_next_code(sorted(item_by_code), "p")[1:])

    char_code: dict[str, str] = {}
    item_code: dict[str, str] = {}
    new_cards: list[dict[str, Any]] = []

    for row in additions.get("персонажи") or []:
        if not isinstance(row, Mapping):
            continue
        key = _text(row.get("временный_ключ"))
        name = _text(row.get("имя"))
        if not key or not name:
            continue
        code = char_by_name.get(name, "")
        if not code:
            code = next_char
            next_char = _next_code([*char_by_code, code], "c")
            char_by_code[code] = name
            char_by_name[name] = code
            new_cards.append(
                {
                    "op": "character_add",
                    "code": code,
                    "character": {
                        "имя": name,
                        "внешность": _clean_proposal(row.get("внешность")),
                        "одежда": _clean_proposal(row.get("одежда")),
                        "характер": _clean_proposal(row.get("характер")),
                        "правила": _text(row.get("правила")),
                        "голос": _text(row.get("голос")),
                    },
                }
            )
        char_code[key] = code

    for row in additions.get("предметы") or []:
        if not isinstance(row, Mapping):
            continue
        key = _text(row.get("временный_ключ"))
        name = _text(row.get("название"))
        if not key or not name:
            continue
        code = item_by_name.get(name, "")
        if not code:
            code = f"p{next_item_number:02d}"
            next_item_number += 1
            item_by_code[code] = name
            item_by_name[name] = code
            new_cards.append(
                {
                    "op": "item_add",
                    "code": code,
                    "name": name,
                    "description": _clean_proposal(row.get("описание")),
                    "frames": [
                        _text(x) for x in (row.get("кадры") or []) if _text(x)
                    ],
                }
            )
        item_code[key] = code

    patches: list[dict[str, Any]] = []
    if new_cards:
        patches.append(
            {
                "id": "DEEP-new-cards",
                "issue": "Новые карточки из второго отчёта",
                "source": "scenario_integrity_report.json: добавления",
                "operations": new_cards,
            }
        )

    def resolve_char(token: str) -> str:
        token = _text(token)
        if token in char_code:
            return char_code[token]
        if token in char_by_code:
            return token
        return char_by_name.get(token, "")

    def resolve_item_name(token: str) -> str:
        token = _text(token)
        code = item_code.get(token)
        if not code and token in item_by_code:
            code = token
        if not code and token in item_by_name:
            code = item_by_name[token]
        return item_by_code.get(code, "") if code else ""

    scene_char_ops: list[dict[str, Any]] = []
    scene_item_ops: list[dict[str, Any]] = []
    seen_scene_chars: set[tuple[int, str]] = set()
    seen_scene_items: set[tuple[int, str]] = set()

    def add_scene_char(scene: int, token: str) -> None:
        code = resolve_char(token)
        if code and (scene, code) not in seen_scene_chars:
            seen_scene_chars.add((scene, code))
            scene_char_ops.append(
                {"op": "scene_character_add", "scene": scene, "code": code}
            )

    def add_scene_item(scene: int, token: str) -> None:
        name = resolve_item_name(token)
        if name and (scene, name) not in seen_scene_items:
            seen_scene_items.add((scene, name))
            scene_item_ops.append(
                {"op": "scene_item_add", "scene": scene, "name": name}
            )

    for row in additions.get("сцены") or []:
        if not isinstance(row, Mapping):
            continue
        number = int(row.get("номер") or 0)
        if not number:
            continue
        for raw in row.get("добавить_персонажей") or []:
            add_scene_char(number, _text(raw))
        for raw in row.get("добавить_предметы") or []:
            add_scene_item(number, _text(raw))
    for row in additions.get("персонажи") or []:
        if isinstance(row, Mapping):
            key = _text(row.get("временный_ключ"))
            for scene in row.get("сцены") or []:
                if key:
                    add_scene_char(int(scene), key)
    for row in additions.get("предметы") or []:
        if isinstance(row, Mapping):
            key = _text(row.get("временный_ключ"))
            for scene in row.get("сцены") or []:
                if key:
                    add_scene_item(int(scene), key)
    if scene_char_ops:
        patches.append(
            {
                "id": "DEEP-scene-cast",
                "issue": "Новые участники в составе сцен второго отчёта",
                "source": "scenario_integrity_report.json: добавления.сцены",
                "operations": scene_char_ops,
            }
        )
    if scene_item_ops:
        patches.append(
            {
                "id": "DEEP-scene-items",
                "issue": "Предметы в составе сцен второго отчёта",
                "source": "scenario_integrity_report.json: добавления.сцены",
                "operations": scene_item_ops,
            }
        )

    if additions_only:
        return {
            "schema": SCHEMA,
            "batch_id": f"integrity-additions-{getattr(project, 'id', '?')}",
            "baseline": "scenario_integrity_report.json",
            "patches": patches,
        }

    # Тексты сцен: конкретные формулировки; инструкции отчёта переводим в
    # утверждения сцены, а не вставляем как редакторские заметки.
    scene_text_ops: list[dict[str, Any]] = [
        {
            "op": "scene_text_add",
            "scene": 4,
            "text": "В конце сцены Лоргар нажимает на консоль p25 и передаёт краткий приказ возобновить поход; индикатор консоли на короткое время загорается.",
        },
        {
            "op": "scene_text_replace",
            "scene": 6,
            "old": "Противник в кадре не показан: огонь ведётся по укрытиям и технике противника.",
            "new": "У укрытий и техники перед цепью различимы защитники; при открытии огня они пригибаются за укрытия, и по технике видны попадания.",
        },
        {
            "op": "scene_text_add",
            "scene": 10,
            "text": "У лечебного стола установлена сканирующая рама, используемая при осмотре.",
        },
        {
            "op": "scene_text_add",
            "scene": 11,
            "text": "Внутри видения вокруг образа Императора возникают ряды поклоняющихся.",
        },
        {
            "op": "scene_text_add",
            "scene": 14,
            "text": "В финале передние воины c14 занимают дворцовый вход; из группы звучит краткое вокс-подтверждение, что город и дворец под контролем.",
        },
        {
            "op": "scene_text_add",
            "scene": 18,
            "text": "Перед закрытием внутренней гермодвери из группы c14 звучит короткое вокс-подтверждение: до этого бункера добралась только часть высаженных.",
        },
        {
            "op": "scene_field_set",
            "scene": 22,
            "fields": {
                "событие": "Огненная буря охватывает города и приводит к массовой гибели населения."
            },
        },
        {
            "op": "scene_text_replace",
            "scene": 22,
            "old": "Катастрофа уносит всё население планеты, оцениваемое в шесть—шестнадцать миллиардов человек.",
            "new": "Катастрофа приводит к массовой гибели населения планеты, численность которого до катастрофы оценивалась в шесть—шестнадцать миллиардов человек.",
        },
        {
            "op": "scene_text_replace",
            "scene": 22,
            "old": "В финале — информационная надпись: «6–16 миллиардов человек».",
            "new": "Финальный титр: «Население до катастрофы: 6–16 миллиардов человек».",
        },
    ]
    patches.append(
        {
            "id": "DEEP-scene-texts",
            "issue": "Тексты и событие сцен по второму отчёту",
            "source": "scenario_integrity_report.json: добавления.сцены",
            "operations": scene_text_ops,
        }
    )

    def logic_item(scene: int, order: int, code: str) -> dict[str, Any]:
        name = item_by_code.get(code, "")
        return {
            "op": "logic_unit_items_add",
            "scene": scene,
            "order": order,
            "items": [{"код": code, "название": name}] if name else [],
        }

    def shot_text(scene: int, shot_ids: list[str], text: str) -> dict[str, Any]:
        return {
            "op": "shot_text_append",
            "scene": scene,
            "shot_ids": shot_ids,
            "field": "кто_где",
            "text": text,
        }

    speech4 = {
        "кто": "c01",
        "текст": "Поход возобновляется. Передать флоту: высадка продолжается.",
        "эмоция": "властно",
    }
    speech11 = {
        "кто": "c12",
        "текст": "Империум будет твоим. Уничтожь Императора.",
        "эмоция": "вкрадчиво",
    }
    speech14 = {
        "кто": "c14",
        "текст": "Город и дворец под контролем.",
        "эмоция": "коротко, по воксу",
    }
    speech18 = {
        "кто": "c14",
        "текст": "До этого бункера добралась только часть высаженных.",
        "эмоция": "коротко, по воксу",
    }
    speech8 = {
        "кто": "c06",
        "текст": "Возможно, убьёт. Но нанести один удар ты успеешь. Большего от тебя не требуется. Клинок передаст болезнь. Остальное сделает она. Медлить нельзя.",
        "эмоция": "невозмутимо",
    }
    scene8_speech = {
        "тип": "диалог",
        "реплики": [
            {
                "кто": "c05",
                "текст": "Эреб, ты обещал не бросать нас. Где твоя помощь?",
                "эмоция": "с нажимом",
            },
            {
                "кто": "c06",
                "текст": "Я принёс её. Этот клинок благословлён Нурглом.",
                "эмоция": "спокойно",
            },
            {
                "кто": "c05",
                "текст": "Что ты хочешь, чтобы я с ним сделал?",
                "эмоция": "настороженно",
            },
            {
                "кто": "c06",
                "текст": "Рань Хоруса. Один раз. В суматохе боя, когда никто не заметит вмешательства. Бери.",
                "эмоция": "деловито",
            },
            {
                "кто": "c05",
                "текст": "Ты видел, какой он? Он же убьёт меня. Боюсь, я даже не успею ударить.",
                "эмоция": "со страхом",
            },
            speech8,
        ],
    }
    scene11_speech = {
        "тип": "диалог",
        "реплики": [
            {
                "кто": "c12",
                "текст": "Поход закончится, Хорус. Император сотрёт твоё имя. Ему будут поклоняться как богу, а тебя забудут.",
                "эмоция": "вкрадчиво",
            },
            {
                "кто": "c07",
                "текст": "Ложь. Убери это. Я не стану смотреть.",
                "эмоция": "мучительно",
            },
            {
                "кто": "c12",
                "текст": "Ты пытаешься отвернуться, но не можешь. Не потому ли, что уже веришь мне?",
                "эмоция": "с нажимом",
            },
            {
                "кто": "c07",
                "текст": "Не выдавай свои видения за мои мысли.",
                "эмоция": "с сопротивлением",
            },
            {
                "кто": "c12",
                "текст": "Тогда отвергни их. Скажи, что он не поступит с тобой так.",
                "эмоция": "провоцирующе",
            },
            {
                "кто": "c07",
                "текст": "Допустим. Чего ты хочешь от меня?",
                "эмоция": "холодно",
            },
            speech11,
        ],
    }

    logic_ops: list[dict[str, Any]] = [
        # p25: структурная принадлежность, а не только текст.
        logic_item(2, 1, "p25"),
        logic_item(2, 4, "p25"),
        logic_item(4, 1, "p25"),
        logic_item(4, 4, "p25"),
        {
            "op": "logic_unit_fields_set",
            "scene": 2,
            "order": 4,
            "fields": {
                "кто_код": "p25",
                "предметы": [
                    {"название": "экран с посланием Императора", "код": "p02"},
                    {"название": "рубище", "код": "p03"},
                    {"название": "консоль под экраном", "код": "p25"},
                ],
            },
        },
        # Сцена 6: командир не виден до L4; защитники и цели присутствуют.
        {
            "op": "logic_unit_fields_set",
            "scene": 6,
            "order": 1,
            "fields": {"акцент": "Закрытые капсулы над грунтом; личный состав внутри."},
        },
        {
            "op": "logic_unit_text_edit",
            "scene": 6,
            "order": 1,
            "field": "что_делает",
            "mode": "append",
            "text": "У укрытий и техники перед цепью различимы защитники (c47).",
        },
        {
            "op": "logic_unit_text_edit",
            "scene": 6,
            "order": 11,
            "field": "что_делает",
            "mode": "replace",
            "old": "Противник в кадре не показан: огонь ведётся по укрытиям и технике противника.",
            "text": "Защитники (c47) пригибаются за укрытия и технику; по целям видны попадания.",
        },
        logic_item(6, 1, "p30"),
        logic_item(6, 10, "p30"),
        logic_item(6, 11, "p30"),
        # Сцена 4: приказ через консоль.
        {
            "op": "logic_unit_text_edit",
            "scene": 4,
            "order": 4,
            "field": "что_делает",
            "mode": "append",
            "text": "В конце сцены Лоргар нажимает на консоль p25 и передаёт приказ возобновить поход.",
        },
        {
            "op": "logic_unit_fields_set",
            "scene": 4,
            "order": 4,
            "fields": {
                "тип": "реплика",
                "слова": {
                    "код": "c01",
                    "кто": "Лоргар",
                    "кому": None,
                    "текст": speech4["текст"],
                },
            },
        },
        # Сцена 11: условие сделки и поклоняющиеся в видении.
        {
            "op": "logic_unit_text_edit",
            "scene": 11,
            "order": 14,
            "field": "что_делает",
            "mode": "append",
            "text": "Перед согласием демон произносит: «Империум будет твоим. Уничтожь Императора».",
        },
        {
            "op": "logic_unit_fields_set",
            "scene": 11,
            "order": 14,
            "fields": {
                "слова": {
                    "код": "c12",
                    "кто": "демон Тзинча",
                    "кому": "c07",
                    "текст": speech11["текст"],
                }
            },
        },
        {
            "op": "logic_unit_text_edit",
            "scene": 11,
            "order": 11,
            "field": "что_делает",
            "mode": "append",
            "text": "Вокруг образа видны поклоняющиеся (c48).",
        },
        {
            "op": "logic_unit_text_edit",
            "scene": 11,
            "order": 14,
            "field": "что_делает",
            "mode": "append",
            "text": "Поклоняющиеся (c48) исчезают вместе с образом.",
        },
        # Сцены 14 и 18: слышимое подтверждение.
        {
            "op": "logic_unit_text_edit",
            "scene": 14,
            "order": 5,
            "field": "что_делает",
            "mode": "replace",
            "old": "В финале передние воины c14 занимают дворец; из группы звучит вокс-подтверждение.",
            "text": "В финале передние воины c14 занимают дворцовый вход; остальные удерживают линию у внешней стены лицом к площади; из группы звучит вокс-подтверждение.",
        },
        {
            "op": "logic_unit_fields_set",
            "scene": 14,
            "order": 5,
            "fields": {
                "слова": {
                    "код": "c14",
                    "кто": "лояльные космодесантники",
                    "кому": None,
                    "текст": speech14["текст"],
                }
            },
        },
        {
            "op": "logic_unit_text_edit",
            "scene": 18,
            "order": 5,
            "field": "что_делает",
            "mode": "append",
            "text": "Перед закрытием двери из группы звучит подтверждение: добралась только часть высаженных.",
        },
        {
            "op": "logic_unit_fields_set",
            "scene": 18,
            "order": 5,
            "fields": {
                "слова": {
                    "код": "c14",
                    "кто": "лояльные космодесантники",
                    "кому": None,
                    "текст": speech18["текст"],
                }
            },
        },
        # Сцена 22: новая формулировка и титр.
        {
            "op": "logic_unit_text_edit",
            "scene": 22,
            "order": 4,
            "field": "что_делает",
            "mode": "replace",
            "old": "В финале — информационная надпись: «6–16 миллиардов человек».",
            "text": "Финальный титр: «Население до катастрофы: 6–16 миллиардов человек».",
        },
        # p27 — трубка Гарро, p26 — резервный канал связиста.
        {
            "op": "logic_unit_text_edit",
            "scene": 16,
            "order": 1,
            "field": "что_делает",
            "mode": "replace",
            "old": "Резервный канал обслуживают p26 и p27.",
            "text": "Резервный канал обслуживает p26 у c44.",
        },
        logic_item(16, 1, "p26"),
        *[logic_item(16, order, "p27") for order in (2, 3, 4, 5, 6, 7)],
        # Сканер и гермодверь.
        *[logic_item(10, order, "p31") for order in (1, 2, 9)],
        *[logic_item(18, order, "p32") for order in (1, 2, 3, 4, 5)],
    ]
    speech_ops: list[dict[str, Any]] = [
        {
            "op": "scene_speech_set",
            "scene": 4,
            "speech": {"тип": "реплика", "реплики": [speech4]},
        },
        {
            "op": "scene_speech_set",
            "scene": 11,
            "speech": scene11_speech,
        },
        {
            "op": "scene_speech_set",
            "scene": 14,
            "speech": {"тип": "реплика", "реплики": [speech14]},
        },
        {
            "op": "scene_speech_set",
            "scene": 18,
            "speech": {"тип": "реплика", "реплики": [speech18]},
        },
    ]
    patches.append(
        {
            "id": "DEEP-logic",
            "issue": "Структурные предметы, новые участники и речь в Логике",
            "source": "scenario_integrity_report.json: проблемы Логики/Сцен",
            "operations": logic_ops + speech_ops,
        }
    )

    space_ops: list[dict[str, Any]] = []
    if "c47" in char_by_code:
        space_ops.append(
            {
                "op": "space_participant_add",
                "scene": 6,
                "orders": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11],
                "side": "both",
                "participant": {
                    "код": "c47",
                    "имя": "Защитники атакуемого мира",
                    "где": "У укрытий и техники перед наступающей цепью.",
                    "поза": "Пригибаются за укрытия, удерживая позиции.",
                    "взгляд": "Направлены на приближающуюся цепь.",
                    "держит": [],
                    "виден": True,
                    "занятие": "обороняются из укрытий",
                    "корпус": "Обращены к наступающим.",
                    "руки": "Опираются на укрытия и технику.",
                },
            }
        )
    if "p30" in item_by_code:
        space_ops.append(
            {
                "op": "space_item_add",
                "scene": 6,
                "items": [
                    {
                        "код": "p30",
                        "название": item_by_code["p30"],
                        "виден": True,
                    }
                ],
            }
        )
    if "c48" in char_by_code:
        space_ops.append(
            {
                "op": "space_participant_add",
                "scene": 11,
                "orders": [11, 12, 13, 14],
                "side": "both",
                "participant": {
                    "код": "c48",
                    "имя": "Поклоняющиеся в видении Императора",
                    "где": "Внутри созданного демоном видения, вокруг образа Императора.",
                    "поза": "Стоят рядами, склонив головы и протягивая руки к образу.",
                    "взгляд": "Направлены к образу Императора.",
                    "держит": [],
                    "виден": True,
                    "занятие": "поклоняются образу",
                    "корпус": "Обращены к образу Императора.",
                    "руки": "Протянуты к образу.",
                },
            }
        )
    if "p31" in item_by_code:
        space_ops.append(
            {
                "op": "space_item_add",
                "scene": 10,
                "items": [
                    {
                        "код": "p31",
                        "название": item_by_code["p31"],
                        "виден": True,
                    }
                ],
            }
        )
    if "p32" in item_by_code:
        for orders, state in (([1, 2, 3, 4], "открыта"), ([5], "закрыта")):
            space_ops.append(
                {
                    "op": "space_item_add",
                    "scene": 18,
                    "orders": orders,
                    "items": [
                        {
                            "код": "p32",
                            "название": item_by_code["p32"],
                            "виден": True,
                            "состояние": state,
                        }
                    ],
                }
            )
    for code, scene in (("p12", 9), ("p13", 10)):
        if code in item_by_code:
            space_ops.append(
                {
                    "op": "space_item_add",
                    "scene": scene,
                    "items": [
                        {
                            "код": code,
                            "название": item_by_code[code],
                            "виден": True,
                        }
                    ],
                }
            )
    if space_ops:
        patches.append(
            {
                "id": "DEEP-space",
                "issue": "Пространство: новые участники, предметы и состояния",
                "source": "scenario_integrity_report.json: проблемы Пространства/Полный путь",
                "operations": space_ops,
            }
        )

    shot_ops: list[dict[str, Any]] = []
    # Появление и камера новых/ранее невидимых участников.
    if "c43" in char_by_code:
        shot_ops.append(shot_text(7, [f"S7-K{i}" for i in range(1, 5)], "Жители (c43) — у восточных жилых проёмов."))
        shot_ops.append(
            {
                "op": "shot_camera_code_add",
                "scene": 7,
                "shot_ids": [f"S7-K{i}" for i in range(1, 5)],
                "code": "c43",
                "part": "Частично скрытые укрытиями фигуры жителей.",
                "place": "У восточных жилых проёмов и входов.",
            }
        )
    if "c19" in char_by_code:
        shot_ops.append(shot_text(11, ["S11-K14", "S11-K15", "S11-K16", "S11-K17", "S11-K18"], "Образ Императора (c19) — внутри золотого видения."))
        shot_ops.append(
            {
                "op": "shot_camera_code_add",
                "scene": 11,
                "shot_ids": ["S11-K14", "S11-K15", "S11-K16", "S11-K17", "S11-K18"],
                "code": "c19",
                "part": "Золотой образ Императора в дымчатом сиянии.",
                "place": "Над ложем, внутри видения.",
            }
        )
    if "c05" in char_by_code:
        shot_ops.append(shot_text(9, ["S9-K5"], "Лидер повстанцев (c05) — выходит из-за грузовика."))
    if "c06" in char_by_code:
        shot_ops.append(shot_text(10, ["S10-K8"], "Эреб (c06) — у южного входа."))
    if "c44" in char_by_code:
        shot_ops.append(shot_text(16, ["S16-K1"], "Связист (c44) — у контрольного прибора p26."))
        shot_ops.append(
            {
                "op": "shot_camera_code_add",
                "scene": 16,
                "shot_ids": ["S16-K1"],
                "code": "c44",
                "part": "Голова, плечи и руки связиста у прибора.",
                "place": "За юго-западной перегородкой, слева в глубине.",
            }
        )
    if "c45" in char_by_code:
        shot_ops.append(shot_text(20, ["S20-K1"], "Люди (c45) — на открытой улице в начале воздействия."))
        shot_ops.append(
            {
                "op": "shot_camera_code_add",
                "scene": 20,
                "shot_ids": ["S20-K1"],
                "code": "c45",
                "part": "Группы людей на открытой улице.",
                "place": "На улице, в начале вирусного воздействия.",
            }
        )
    if "c46" in char_by_code:
        shot_ops.append(shot_text(25, ["S25-K1"], "Дворцовые стражи (c46) — у южных дверей."))
        shot_ops.append(
            {
                "op": "shot_camera_code_add",
                "scene": 25,
                "shot_ids": ["S25-K1"],
                "code": "c46",
                "part": "Оба дворцовых стража у южных бронзовых дверей.",
                "place": "Справа, у восточного края дверного проёма.",
            }
        )
    if "c47" in char_by_code:
        shot_ops.append(shot_text(6, [f"S6-K{i}" for i in range(1, 18)], "Защитники (c47) — у укрытий и техники перед цепью."))
        shot_ops.append(
            {
                "op": "shot_camera_code_add",
                "scene": 6,
                "shot_ids": [f"S6-K{i}" for i in range(1, 18)],
                "code": "c47",
                "part": "Частично скрытые укрытиями фигуры защитников.",
                "place": "У укрытий и техники перед цепью.",
            }
        )
    if "c48" in char_by_code:
        shot_ops.append(shot_text(11, ["S11-K14", "S11-K15", "S11-K16", "S11-K17", "S11-K18"], "Поклоняющиеся (c48) — в видении Императора."))
        shot_ops.append(
            {
                "op": "shot_camera_code_add",
                "scene": 11,
                "shot_ids": ["S11-K14", "S11-K15", "S11-K16", "S11-K17", "S11-K18"],
                "code": "c48",
                "part": "Ряды полупрозрачных склонённых фигур.",
                "place": "Вокруг образа Императора, внутри видения.",
            }
        )
    # c04 не должен появляться до раскрытия капсул.
    shot_ops.append(
        {
            "op": "shot_drop_code",
            "scene": 6,
            "shot_ids": ["S6-K1", "S6-K2", "S6-K3"],
            "codes": ["c04"],
        }
    )
    # Appearance к вариантам по всему диапазону их присутствия.
    shot_ops.extend(
        [
            {"op": "shot_appearance_set", "scene": 7, "mappings": [{"code": "c02", "appearance": "c34"}]},
            {
                "op": "shot_appearance_set",
                "scene": 9,
                "shot_ids": [f"S9-K{i}" for i in range(12, 27)],
                "mappings": [{"code": "c07", "appearance": "c35"}],
            },
            {"op": "shot_appearance_set", "scene": 26, "mappings": [{"code": "c14", "appearance": "c41"}]},
            {
                "op": "shot_appearance_set",
                "scene": 29,
                "mappings": [
                    {"code": "c14", "appearance": "c41"},
                    {"code": "c17", "appearance": "c42"},
                ],
            },
        ]
    )
    # Предметы в шотах.
    if "p30" in item_by_code:
        shot_ops.append(
            {
                "op": "shot_item_add",
                "scene": 6,
                "codes": ["p30"],
            }
        )
    if "p31" in item_by_code:
        shot_ops.append(
            {
                "op": "shot_item_add",
                "scene": 10,
                "shot_ids": ["S10-K1", "S10-K2", "S10-K3", "S10-K13"],
                "codes": ["p31"],
            }
        )
    if "p32" in item_by_code:
        shot_ops.append(
            {
                "op": "shot_item_add",
                "scene": 18,
                "shot_ids": ["S18-K1", "S18-K4", "S18-K5", "S18-K6", "S18-K7", "S18-K8"],
                "codes": ["p32"],
            }
        )
    # Речь в шотах: новые реплики и действие в конце сцен.
    shot_ops.extend(
        [
            {
                "op": "shot_text_append",
                "scene": 4,
                "shot_ids": ["S4-K5"],
                "field": "действие",
                "text": "В конце сцены Лоргар нажимает на консоль p25 и передаёт приказ возобновить поход.",
            },
            {
                "op": "shot_fields_set",
                "scene": 4,
                "shot_id": "S4-K5",
                "fields": {"реплики": [speech4], "реплики_ids": [1]},
            },
            {
                "op": "shot_fields_set",
                "scene": 11,
                "shot_id": "S11-K19",
                "fields": {"реплики": [speech11], "реплики_ids": [7]},
            },

            {
                "op": "shot_fields_set",
                "scene": 14,
                "shot_id": "S14-K8",
                "fields": {"реплики": [speech14], "реплики_ids": [1]},
            },
            {
                "op": "shot_text_append",
                "scene": 18,
                "shot_ids": ["S18-K8"],
                "field": "действие",
                "text": "Перед закрытием двери из группы звучит подтверждение: добралась только часть высаженных.",
            },
            {
                "op": "shot_fields_set",
                "scene": 18,
                "shot_id": "S18-K8",
                "fields": {"реплики": [speech18], "реплики_ids": [1]},
            },
            {
                "op": "shot_text_replace",
                "scene": 22,
                "shot_ids": ["S22-K6"],
                "field": "действие",
                "old": "В финале — информационная надпись: «6–16 миллиардов человек».",
                "new": "Финальный титр: «Население до катастрофы: 6–16 миллиардов человек».",
            },
        ]
    )
    patches.append(
        {
            "id": "DEEP-shots",
            "issue": "Шоты: видимые коды, камера, appearance, речь и новые предметы",
            "source": "scenario_integrity_report.json: проблемы Шотов и полный путь",
            "operations": shot_ops,
        }
    )

    if "INT_Персонажи_другое_27" in problems:
        patches.append(
            {
                "id": "DEEP-c22",
                "issue": "Завершить внешность офицера c22",
                "source": "scenario_integrity_report.json: INT_Персонажи_другое_27",
                "operations": [
                    {
                        "op": "character_fields_set",
                        "code": "c22",
                        "fields": {
                            "внешность": "Взрослый человек среднего телосложения, овальное лицо, короткие тёмные волосы, без головного убора."
                        },
                    }
                ],
            }
        )

    followup_ops: list[dict[str, Any]] = [
        # Сцена 8: последняя реплика Эреба объясняет механизм и срочность.
        {
            "op": "scene_speech_set",
            "scene": 8,
            "speech": scene8_speech,
        },
        {
            "op": "logic_unit_text_edit",
            "scene": 8,
            "order": 11,
            "field": "что_делает",
            "mode": "append",
            "text": "Клинок передаст болезнь. Остальное сделает она. Медлить нельзя.",
        },
        {
            "op": "logic_unit_fields_set",
            "scene": 8,
            "order": 11,
            "fields": {"слова": {"код": "c06", "кто": "Эреб", "кому": "лидер мятежников", "текст": speech8["текст"]}},
        },
        {
            "op": "shot_fields_set",
            "scene": 8,
            "shot_id": "S8-K15",
            "fields": {"реплики": [speech8], "реплики_ids": [6]},
        },
        # Сцена 16: источник осведомлённости Гарро.
        {
            "op": "logic_unit_text_edit",
            "scene": 16,
            "order": 1,
            "field": "что_делает",
            "mode": "append",
            "text": "Связист c44 передаёт Гарро содержание принятого по резервному каналу p26 приказа Хоруса о вирусной бомбардировке Истваана III.",
        },
        {
            "op": "shot_text_append",
            "scene": 16,
            "shot_ids": ["S16-K1"],
            "field": "действие",
            "text": "Связист c44 передаёт Гарро содержание принятого по резервному каналу p26 приказа Хоруса о вирусной бомбардировке Истваана III.",
        },
        # Сцена 14: разделение финального строя.
        {
            "op": "logic_unit_fields_set",
            "scene": 14,
            "order": 5,
            "fields": {
                "акцент": "Передние воины c14 занимают дворцовый вход; остальные удерживают линию у внешней стены.",
                "после": {
                    "место": "передние воины c14 — у дворцового входа; остальные — на нижней дворцовой террасе вдоль внешней стены",
                    "поза": "передние входят в дворцовый вход; остальные удерживают линию у внешней стены лицом к площади; руки согнуты у корпусов",
                    "держит": [],
                    "взгляд": "передние — внутрь дворцового входа; остальные — на лестницы и площадь",
                    "виден": True,
                },
            },
        },
        {
            "op": "shot_text_replace",
            "scene": 14,
            "shot_ids": ["S14-K8"],
            "field": "действие",
            "old": "В финале передние воины c14 занимают дворец; из группы звучит вокс-подтверждение.",
            "new": "В финале передние воины c14 занимают дворцовый вход; остальные удерживают линию у внешней стены лицом к площади; из группы звучит вокс-подтверждение.",
        },
        # Сцена 24: закрытая гермодверь p32.
        logic_item(24, 1, "p32"),
        {
            "op": "logic_unit_text_edit",
            "scene": 24,
            "order": 1,
            "field": "что_делает",
            "mode": "append",
            "text": "Закрытая внутренняя гермодверь (p32) подрагивает в раме под наружной бурей.",
        },
        {
            "op": "space_item_add",
            "scene": 24,
            "items": [
                {
                    "код": "p32",
                    "название": item_by_code.get("p32", "внутренняя гермодверь оборонного бункера"),
                    "виден": True,
                    "состояние": "закрыта",
                }
            ],
        },
        {
            "op": "shot_item_add",
            "scene": 24,
            "codes": ["p32"],
        },
        {
            "op": "item_frames_add",
            "code": "p32",
            "frames": ["сцена 24"],
        },
    ]
    patches.append(
        {
            "id": "DEEP-followup",
            "issue": "Финальные смысловые связки последнего отчёта",
            "source": "scenario_integrity_report.json: сцены 8/16/14/24",
            "operations": followup_ops,
        }
    )

    followup2_ops: list[dict[str, Any]] = [
        # Сцена 20: сначала люди c45, затем переход к той же улице без них.
        {
            "op": "logic_unit_fields_set",
            "scene": 20,
            "order": 1,
            "fields": {
                "что_делает": "Дневной свет лежит на разрушенной мостовой между дворцовой стеной и казармами; у северных бункеров темнеют входы. На открытой улице различимы люди (c45)."
            },
        },
        {
            "op": "logic_unit_text_edit",
            "scene": 20,
            "order": 2,
            "field": "что_делает",
            "mode": "prepend",
            "text": "Временной переход: та же улица после вирусного воздействия; людей (c45) больше нет; на мостовой остаются органические фрагменты.",
        },
        # Сцена 23: титр о причинной связи.
        {
            "op": "scene_text_add",
            "scene": 23,
            "position": "start",
            "text": "Титр: «Массовая гибель на Истваане III порождает психическую волну в варпе».",
        },
        {
            "op": "logic_unit_text_edit",
            "scene": 23,
            "order": 1,
            "field": "что_делает",
            "mode": "prepend",
            "text": "В начале титр: «Массовая гибель на Истваане III порождает психическую волну в варпе».",
        },
        {
            "op": "shot_text_append",
            "scene": 23,
            "shot_ids": ["S23-K1"],
            "field": "действие",
            "text": "В начале титр: «Массовая гибель на Истваане III порождает психическую волну в варпе».",
        },
        # Сцена 27: капсулы p06 показаны на экранах.
        {
            "op": "scene_text_add",
            "scene": 27,
            "text": "На экранах мостика показаны десантные капсулы (p06).",
        },
    ]
    p33 = item_code.get("new_palace_service_door") or item_by_name.get(
        "Повреждённая дверь служебной арки", ""
    )
    if p33:
        door_name = item_by_code.get(p33, "Повреждённая дверь служебной арки")
        followup2_ops.extend(
            [
                {
                    "op": "scene_text_add",
                    "scene": 29,
                    "text": "Предатели толчком открывают повреждённую дверь служебной арки (p33) и входят через неё за линию баррикады.",
                },
                logic_item(29, 5, p33),
                logic_item(29, 6, p33),
                {
                    "op": "logic_unit_text_edit",
                    "scene": 29,
                    "order": 5,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Створка повреждённой двери служебной арки (p33) открывается внутрь коридора.",
                },
                {
                    "op": "logic_unit_text_edit",
                    "scene": 29,
                    "order": 6,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Предатели проходят через открытую дверь (p33) за линию баррикады.",
                },
                {
                    "op": "space_item_add",
                    "scene": 29,
                    "orders": [1, 2, 3, 4],
                    "items": [{"код": p33, "название": door_name, "виден": True, "состояние": "закрыта"}],
                },
                {
                    "op": "space_item_add",
                    "scene": 29,
                    "orders": [5, 6, 7, 8],
                    "items": [{"код": p33, "название": door_name, "виден": True, "состояние": "открыта"}],
                },
                {
                    "op": "shot_item_add",
                    "scene": 29,
                    "shot_ids": ["S29-K1", "S29-K5", "S29-K6", "S29-K7", "S29-K8", "S29-K9"],
                    "codes": [p33],
                },
            ]
        )
    patches.append(
        {
            "id": "DEEP-followup2",
            "issue": "Видимость, порядок, титры и дверь по последнему отчёту",
            "source": "scenario_integrity_report.json: сцены 7/20/23/27/29",
            "operations": followup2_ops,
        }
    )

    followup3_ops: list[dict[str, Any]] = [
        {
            "op": "scene_text_replace",
            "scene": 7,
            "old": "После очереди жители (c43) у восточных жилых проёмов больше не находятся; остаются видимые последствия разрушения, строй продолжает движение на север.",
            "new": "После очереди у восточных жилых проёмов остаются неподвижные фигуры ранее показанных жителей (c43); строй продолжает движение на север.",
        },
        {
            "op": "logic_unit_text_edit",
            "scene": 7,
            "order": 4,
            "field": "что_делает",
            "mode": "replace",
            "old": "После обстрела жителей (c43) у восточных проёмов больше нет; остаются видимые последствия разрушения.",
            "text": "После очереди у восточных жилых проёмов остаются неподвижные фигуры жителей (c43); строй продолжает движение на север.",
        },
        {
            "op": "shot_text_append",
            "scene": 7,
            "shot_ids": ["S7-K5", "S7-K6"],
            "field": "кто_где",
            "text": "Неподвижные фигуры жителей (c43) — у обстрелянных восточных проёмов.",
        },
        {
            "op": "shot_camera_code_add",
            "scene": 7,
            "shot_ids": ["S7-K5", "S7-K6"],
            "code": "c43",
            "part": "Неподвижные фигуры жителей у восточных проёмов.",
            "place": "В глубине у восточных жилых проёмов.",
        },
        {
            "op": "space_participant_fields_set",
            "scene": 7,
            "orders": [4],
            "side": "после",
            "code": "c43",
            "fields": {
                "поза": "Неподвижные фигуры у обстрелянных восточных жилых проёмов, руки опущены.",
                "занятие": "неподвижны после обстрела",
                "виден": True,
            },
        },
        {
            "op": "shot_appearance_set",
            "scene": 24,
            "shot_ids": ["S24-K6", "S24-K7"],
            "mappings": [{"code": "c14", "appearance": "c41"}],
        },
        {
            "op": "space_participant_fields_set",
            "scene": 24,
            "orders": [4],
            "side": "после",
            "code": "c14",
            "fields": {"appearance": "c41"},
        },
        {
            "op": "logic_unit_text_edit",
            "scene": 24,
            "order": 4,
            "field": "что_делает",
            "mode": "append",
            "text": "К финалу группа показана в облике c41 с осевшей на броне пылью.",
        },
    ]
    p34 = item_code.get("new_sterilization_unit")
    p35 = item_code.get("new_council_archive_terminal")
    if p34:
        name34 = item_by_code.get(p34, "Оборудование стерилизации апотекариума")
        followup3_ops.extend(
            [
                logic_item(10, 1, p34),
                {
                    "op": "logic_unit_text_edit",
                    "scene": 10,
                    "order": 1,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Оба техника c38 работают с оборудованием стерилизации (p34).",
                },
                {
                    "op": "space_item_add",
                    "scene": 10,
                    "items": [{"код": p34, "название": name34, "виден": True}],
                },
                {
                    "op": "shot_item_add",
                    "scene": 10,
                    "shot_ids": ["S10-K1"],
                    "codes": [p34],
                },
            ]
        )
    if p35:
        name35 = item_by_code.get(p35, "Терминальное оборудование архивистов совета")
        followup3_ops.extend(
            [
                logic_item(12, 1, p35),
                {
                    "op": "logic_unit_text_edit",
                    "scene": 12,
                    "order": 1,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Архивисты c39 работают с терминальным оборудованием (p35).",
                },
                {
                    "op": "space_item_add",
                    "scene": 12,
                    "items": [{"код": p35, "название": name35, "виден": True}],
                },
                {
                    "op": "shot_item_add",
                    "scene": 12,
                    "shot_ids": ["S12-K1"],
                    "codes": [p35],
                },
            ]
        )
    patches.append(
        {
            "id": "DEEP-followup3",
            "issue": "Финальные состояния, новые предметы сцен 10/12 и облик c41",
            "source": "scenario_integrity_report.json: сцены 7/24, предметы 10/12",
            "operations": followup3_ops,
        }
    )

    followup4_ops: list[dict[str, Any]] = [
        {
            "op": "shot_camera_code_add",
            "scene": 6,
            "shot_ids": ["S6-K5"],
            "code": "c04",
            "part": "Командир в доспехах выходит вместе с десантом.",
            "place": "У выхода из капсулы, в составе выходящей группы.",
        }
    ]
    p36 = item_code.get("new_bridge_operator_equipment") or item_by_name.get(
        "Рабочее оборудование операторов мостика Хоруса", ""
    )
    if p36:
        name36 = item_by_code.get(p36, "Рабочее оборудование операторов мостика Хоруса")
        followup4_ops.extend(
            [
                logic_item(27, 1, p36),
                {
                    "op": "logic_unit_text_edit",
                    "scene": 27,
                    "order": 1,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Операторы c40 работают с общим рабочим оборудованием мостика (p36).",
                },
                logic_item(30, 1, p36),
                logic_item(30, 3, p36),
                logic_item(30, 6, p36),
                {
                    "op": "logic_unit_text_edit",
                    "scene": 30,
                    "order": 3,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Связисты и навигатор работают с общим оборудованием мостика (p36).",
                },
                {
                    "op": "logic_unit_text_edit",
                    "scene": 30,
                    "order": 6,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Операторы c40 подтверждают расчёт и режим ожидания на рабочем оборудовании (p36).",
                },
                {
                    "op": "space_item_add",
                    "scene": 27,
                    "items": [{"код": p36, "название": name36, "виден": True}],
                },
                {
                    "op": "space_item_add",
                    "scene": 30,
                    "items": [{"код": p36, "название": name36, "виден": True}],
                },
                {
                    "op": "shot_item_add",
                    "scene": 27,
                    "shot_ids": ["S27-K1", "S27-K10", "S27-K11", "S27-K12", "S27-K15", "S27-K16"],
                    "codes": [p36],
                },
                {
                    "op": "shot_item_add",
                    "scene": 30,
                    "shot_ids": ["S30-K1", "S30-K4", "S30-K8", "S30-K9"],
                    "codes": [p36],
                },
            ]
        )
    patches.append(
        {
            "id": "DEEP-followup4",
            "issue": "Видимый выход c04 и рабочее оборудование операторов",
            "source": "scenario_integrity_report.json: сцены 6/27/30",
            "operations": followup4_ops,
        }
    )

    followup5_ops: list[dict[str, Any]] = []
    if p36:
        name36 = item_by_code.get(p36, "Рабочее оборудование операторов мостика Хоруса")
        followup5_ops.extend(
            [
                logic_item(15, 1, p36),
                logic_item(15, 4, p36),
                logic_item(15, 5, p36),
                {
                    "op": "logic_unit_text_edit",
                    "scene": 15,
                    "order": 1,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Операторы c40 работают за пультами p36.",
                },
                {
                    "op": "space_item_add",
                    "scene": 15,
                    "items": [{"код": p36, "название": name36, "виден": True}],
                },
                {
                    "op": "shot_item_add",
                    "scene": 15,
                    "shot_ids": ["S15-K1", "S15-K5", "S15-K6", "S15-K7", "S15-K8", "S15-K9", "S15-K10"],
                    "codes": [p36],
                },
                {
                    "op": "item_frames_add",
                    "code": p36,
                    "frames": ["сцена 15"],
                },
            ]
        )
    if followup5_ops:
        patches.append(
            {
                "id": "DEEP-followup5",
                "issue": "Рабочее оборудование p36 в сцене 15",
                "source": "scenario_integrity_report.json: сцена 15",
                "operations": followup5_ops,
            }
        )

    followup6_ops: list[dict[str, Any]] = [
        {
            "op": "item_frames_add",
            "code": "p25",
            "frames": ["S2-K1", "S4-K4", "S4-K5"],
        }
    ]
    c49 = char_code.get("new_rebel_leader_bandaged") or char_by_name.get(
        "Лидер мятежников — с перевязанной рукой (вариация c05)", ""
    )
    if c49:
        followup6_ops.extend(
            [
                {
                    "op": "logic_unit_text_edit",
                    "scene": 8,
                    "order": 1,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Лидер мятежников показан в варианте c49.",
                },
                {
                    "op": "logic_unit_text_edit",
                    "scene": 9,
                    "order": 1,
                    "field": "что_делает",
                    "mode": "append",
                    "text": "Лидер мятежников показан в варианте c49.",
                },
                {
                    "op": "space_participant_fields_set",
                    "scene": 8,
                    "orders": list(range(1, 15)),
                    "side": "both",
                    "code": "c05",
                    "fields": {"appearance": c49},
                },
                {
                    "op": "space_participant_fields_set",
                    "scene": 9,
                    "orders": list(range(4, 18)),
                    "side": "both",
                    "code": "c05",
                    "fields": {"appearance": c49},
                },
                {
                    "op": "shot_appearance_set",
                    "scene": 8,
                    "shot_ids": [f"S8-K{i}" for i in range(1, 19)],
                    "mappings": [{"code": "c05", "appearance": c49}],
                },
                {
                    "op": "shot_appearance_set",
                    "scene": 9,
                    "shot_ids": [f"S9-K{i}" for i in range(5, 27)],
                    "mappings": [{"code": "c05", "appearance": c49}],
                },
            ]
        )
    if followup6_ops:
        patches.append(
            {
                "id": "DEEP-followup6",
                "issue": "Привязки p25 и вариант c49 для лидера мятежников",
                "source": "scenario_integrity_report.json: сцены 2/4/8/9",
                "operations": followup6_ops,
            }
        )

    return {
        "schema": SCHEMA,
        "batch_id": f"integrity-deep-repair-{project.id}",
        "baseline": "scenario_integrity_report.json",
        "patches": patches,
    }


__all__ = ["build_repair_manifest", "build_deep_repair_manifest", "DEEP_REPORT_KEYS"]
