"""Задания от ноды целостности профильным нодам.

Цикл: «Целостность» находит ошибки, «Задания» превращают их в адресные
задачи профильным нодам, профильные ноды читают только свои задачи и
исправляют изолированные части, после чего «Целостность» перепроверяет.

Задания не меняют данные проекта сами. Они лежат в ``integrity-tasks.json``
в каталоге проекта и добавляются к промту только той ноде, чей это ``kind``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

TASK_FILE = "integrity-tasks.json"
SCHEMA = "plan_cinema_integrity_tasks_v1"

OWNER_KIND = {
    "Сцены": "scenes",
    "Персонажи": "cast",
    "Предметы": "items",
    "Диалоги": "dialogues",
    "Локации": "locations",
    "Логика": "logic",
    "Пространство": "space",
    "Шоты": "shots",
    "Проверка Шотов": "audit",
    "Камера": "camera",
}

#: Если модель не указала владельца или указала «Сцены» для участника,
#: задачу всё равно можно адресовать конкретной профильной ноде.
CATEGORY_KIND = {
    "отсутствующий_персонаж": "cast",
    "отсутствующая_сущность": "cast",
    "отсутствующий_противник": "cast",
    "отсутствующий_вариант": "cast",
    "неверная_база_варианта": "cast",
    "невидимый_участник": "cast",
    "пропущенный_предмет": "items",
    "разрыв_логики": "logic",
    "другое": "logic",
}


def task_path(project: Any) -> Path:
    data_dir = getattr(project, "data_dir", None)
    if not data_dir:
        raise RuntimeError("У проекта нет каталога данных для заданий целостности")
    return Path(data_dir) / TASK_FILE


def load(project: Any) -> dict[str, Any]:
    path = task_path(project)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"schema": SCHEMA, "tasks": []}
    except (OSError, ValueError):
        return {"schema": SCHEMA, "tasks": []}
    if not isinstance(payload, dict):
        return {"schema": SCHEMA, "tasks": []}
    tasks = payload.get("tasks")
    payload["tasks"] = [task for task in tasks if isinstance(task, dict)] if isinstance(tasks, list) else []
    payload.setdefault("schema", SCHEMA)
    return payload


def save(project: Any, tasks: Iterable[Mapping[str, Any]]) -> Path:
    path = task_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema": SCHEMA, "tasks": [dict(task) for task in tasks]}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def clear(project: Any) -> None:
    save(project, [])


def _task_id(*parts: Any) -> str:
    return "|".join(str(part) for part in parts if part not in (None, "", []))


def _scenes(problem: Mapping[str, Any]) -> list[int]:
    result: list[int] = []
    for value in problem.get("сцены") or []:
        if isinstance(value, int) and not isinstance(value, bool):
            result.append(value)
        elif isinstance(value, str) and value.strip().isdigit():
            result.append(int(value.strip()))
    return sorted(dict.fromkeys(result))


FOCUS_KINDS = frozenset({"cast", "items", "logic", "space", "shots", "audit"})


def _owner_kind(problem: Mapping[str, Any]) -> str:
    """Владелец только из профильной цепочки.

    «Сцены» не входит в цепочку исправления данных, поэтому задачи с таким
    владельцем маршрутизируются по смыслу: участники → «Персонажи», предметы
    → «Предметы», разрывы → «Логика». Явно назначенные Шоты/Персонажи/Предметы
    сохраняют свой адрес.
    """
    owner = str(problem.get("нода_владелец") or "").strip()
    kind = OWNER_KIND.get(owner)
    if kind in FOCUS_KINDS:
        return kind
    category = str(problem.get("категория") or "").strip()
    fallback = CATEGORY_KIND.get(category, "logic")
    return fallback if fallback in FOCUS_KINDS else "logic"


def _problem_instruction(problem: Mapping[str, Any]) -> str:
    what = str(problem.get("что_должно_быть") or "").strip()
    wrong = str(problem.get("что_не_так") or "").strip()
    evidence = str(problem.get("доказательство") or "").strip()
    lines: list[str] = []
    if what:
        lines.append(f"Что сделать: {what}")
    elif wrong:
        lines.append(f"Что исправить: {wrong}")
    if evidence:
        lines.append(f"Основание: {evidence[:900]}")
    lines.append(
        "Исправь только перечисленные сцены/сущности. Остальные данные сохрани без изменений."
    )
    return "\n".join(lines)


def _character_instruction(person: Mapping[str, Any]) -> str:
    fields = (
        ("имя", person.get("имя")),
        ("роль", person.get("роль")),
        ("внешность", person.get("внешность")),
        ("одежда", person.get("одежда")),
        ("характер", person.get("характер")),
        ("правила", person.get("правила")),
        ("размер", person.get("размер")),
        ("сцены", person.get("сцены")),
    )
    lines = [
        "Добавь в реестр персонажей/групп запись (дочерняя карточка: "
        "`правила` = id основы; у самостоятельной карточки `правила` пустое):"
    ]
    for name, value in fields:
        if value in (None, "", []):
            continue
        shown = json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else str(value)
        lines.append(f"- {name}: {shown}")
    if person.get("обоснование"):
        lines.append(f"Основание: {person['обоснование']}")
    lines.append(
        "Верни полный реестр; добавь эту запись и привязку к указанным сценам, "
        "не удаляя и не переименовывая уже существующие карточки без причины."
    )
    return "\n".join(lines)


def _item_instruction(item: Mapping[str, Any]) -> str:
    lines = ["Добавь в реестр предметов запись:"]
    for name, key in (
        ("название", "название"),
        ("описание", "описание"),
        ("кадры", "кадры"),
        ("сцены", "сцены"),
    ):
        value = item.get(key)
        if value in (None, "", []):
            continue
        shown = json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else str(value)
        lines.append(f"- {name}: {shown}")
    if item.get("обоснование"):
        lines.append(f"Основание: {item['обоснование']}")
    lines.append(
        "Верни полный реестр предметов; сохрани существующие коды, если задача "
        "не требует иного, и добавь этот предмет."
    )
    return "\n".join(lines)


def _scene_instruction(edit: Mapping[str, Any]) -> str:
    lines = [f"Исправь сцену {edit.get('номер')}:"]
    if edit.get("правка_текста"):
        lines.append(f"- текст: {edit['правка_текста']}")
    if edit.get("добавить_персонажей"):
        lines.append(
            "- добавить в состав сцены код(ы): "
            + ", ".join(str(value) for value in edit["добавить_персонажей"])
        )
    if edit.get("добавить_предметы"):
        lines.append(
            "- добавить в состав сцены предмет(ы): "
            + ", ".join(str(value) for value in edit["добавить_предметы"])
        )
    if edit.get("обоснование"):
        lines.append(f"Основание: {edit['обоснование']}")
    lines.append("Не переписывай остальные сцены.")
    return "\n".join(lines)


def compile_from_report(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Собрать адресные задания из отчёта ``scenario_integrity_report.json``."""
    tasks: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    for problem in report.get("проблемы") or []:
        if not isinstance(problem, Mapping):
            continue
        kind = _owner_kind(problem)
        if kind not in FOCUS_KINDS:
            continue
        scenes = _scenes(problem)
        key: tuple[Any, ...] = (kind, str(problem.get("код") or ""), tuple(scenes), _problem_instruction(problem))
        if key in seen:
            continue
        seen.add(key)
        tasks.append(
            {
                "id": _task_id("problem", problem.get("код"), kind, scenes),
                "source": "integrity_problem",
                "kind": kind,
                "scenes": scenes,
                "problems": [str(problem.get("код") or "")],
                "importance": str(problem.get("важность") or ""),
                "instruction": _problem_instruction(problem),
            }
        )

    additions = report.get("добавления")
    additions = additions if isinstance(additions, Mapping) else {}
    for person in additions.get("персонажи") or []:
        if not isinstance(person, Mapping):
            continue
        instruction = _character_instruction(person)
        key = ("cast", tuple(person.get("сцены") or []), instruction)
        if key in seen:
            continue
        seen.add(key)
        tasks.append(
            {
                "id": _task_id("add_character", person.get("временный_ключ"), person.get("имя")),
                "source": "integrity_addition",
                "kind": "cast",
                "scenes": _scenes({"сцены": person.get("сцены") or []}),
                "character": dict(person),
                "instruction": instruction,
            }
        )
    for item in additions.get("предметы") or []:
        if not isinstance(item, Mapping):
            continue
        instruction = _item_instruction(item)
        key = ("items", tuple(item.get("сцены") or []), instruction)
        if key in seen:
            continue
        seen.add(key)
        tasks.append(
            {
                "id": _task_id("add_item", item.get("временный_ключ"), item.get("название")),
                "source": "integrity_addition",
                "kind": "items",
                "scenes": _scenes({"сцены": item.get("сцены") or []}),
                "item": dict(item),
                "instruction": instruction,
            }
        )
    for edit in additions.get("сцены") or []:
        if not isinstance(edit, Mapping):
            continue
        number = edit.get("номер")
        scenes = [number] if isinstance(number, int) else []
        # Участники и предметы из правки сцены остаются делом профильных нод:
        # «Персонажи» включают существующие коды в состав сцены, «Предметы» —
        # предметы. Новые временные ключи уже пришли отдельными задачами выше.
        chars = [
            str(code)
            for code in (edit.get("добавить_персонажей") or [])
            if str(code).strip() and not str(code).startswith("new_")
        ]
        items = [
            str(code)
            for code in (edit.get("добавить_предметы") or [])
            if str(code).strip() and not str(code).startswith("new_")
        ]
        if chars:
            instruction = (
                f"Включи в состав сцены {number} код(ы) персонажей: "
                + ", ".join(chars)
                + ". Сохрани существующие карточки и остальные сцены; это задача "
                "на привязку к сцене через профильную ноду «Персонажи»."
            )
            key = ("cast", number, instruction)
            if key not in seen:
                seen.add(key)
                tasks.append(
                    {
                        "id": _task_id("scene_cast_map", number, *chars),
                        "source": "integrity_addition",
                        "kind": "cast",
                        "scenes": scenes,
                        "scene": number,
                        "map_characters": chars,
                        "instruction": instruction,
                    }
                )
        if items:
            instruction = (
                f"Включи в состав сцены {number} предмет(ы): "
                + ", ".join(items)
                + ". Сохрани остальные предметы и сцены; привязка идёт через "
                "профильную ноду «Предметы»."
            )
            key = ("items", number, instruction)
            if key not in seen:
                seen.add(key)
                tasks.append(
                    {
                        "id": _task_id("scene_item_map", number, *items),
                        "source": "integrity_addition",
                        "kind": "items",
                        "scenes": scenes,
                        "scene": number,
                        "map_items": items,
                        "instruction": instruction,
                    }
                )
    return tasks


def preservation_tasks(
    characters: Iterable[Mapping[str, Any]], items: Iterable[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Задачи «сохранить существующий реестр» для полных профильных прогонов.

    Профильные ноды «Персонажи» и «Предметы» пока пишут реестр целиком. Чтобы
    задание не превратилось в wipe, перед задачами на изменения кладём
    снимок текущего реестра и прямо требуем его сохранить.
    """
    tasks: list[dict[str, Any]] = []
    char_rows = [
        {
            key: row.get(key)
            for key in ("id", "имя", "внешность", "одежда", "характер", "правила", "voice_prompt", "размер")
            if row.get(key) not in (None, "")
        }
        for row in characters
        if isinstance(row, Mapping)
    ]
    if char_rows:
        tasks.append(
            {
                "id": "preserve_characters",
                "source": "preserve",
                "kind": "cast",
                "scenes": [],
                "instruction": (
                    "Сохрани существующий реестр персонажей без удалений и "
                    "переименований; новые/изменённые карточки из следующих "
                    "заданий добавь к нему. Дочерние варианты с `правила` == id "
                    "основы сохраняй как отдельные карточки.\nТекущий реестр:\n"
                    + json.dumps(char_rows, ensure_ascii=False)
                ),
            }
        )
    item_rows = [
        {
            key: row.get(key)
            for key in ("название", "описание", "кадры")
            if row.get(key) not in (None, "")
        }
        for row in items
        if isinstance(row, Mapping)
    ]
    if item_rows:
        tasks.append(
            {
                "id": "preserve_items",
                "source": "preserve",
                "kind": "items",
                "scenes": [],
                "instruction": (
                    "Сохрани существующий реестр предметов без удалений; "
                    "новые предметы из следующих заданий добавь к нему.\n"
                    "Текущий реестр:\n" + json.dumps(item_rows, ensure_ascii=False)
                ),
            }
        )
    return tasks


def format_for_prompt(project: Any, kind: str, node_key: str | None = None) -> str:
    tasks = [task for task in load(project)["tasks"] if str(task.get("kind") or "") == kind]
    if not tasks:
        return ""
    selected: list[int] | None = None
    if node_key:
        try:
            from app.services.plan_cinema.scene_scope import selected_scene_numbers

            selected = selected_scene_numbers(project, node_key)
        except Exception:  # noqa: BLE001 — отсутствие области не должно ломать промт
            selected = None
    if selected is not None:
        selected_set = set(selected)
        tasks = [
            task
            for task in tasks
            if not (task.get("scenes") or [])
            or any(scene in selected_set for scene in task.get("scenes") or [])
        ]
    if not tasks:
        return ""
    lines = [
        "",
        "## ЗАДАНИЯ ОТ НОДЫ ЦЕЛОСТНОСТИ",
        "Это отдельные задачи именно для твоей профильной ноды. Выполни их в рамках "
        "своего обычного контракта; данные, которых задачи не касаются, сохрани без "
        "изменений. Если общее правило промта конфликтует с конкретным заданием, "
        "конкретное задание важнее.",
    ]
    for index, task in enumerate(tasks, 1):
        scenes = task.get("scenes") or []
        where = f" [сцены: {', '.join(str(s) for s in scenes)}]" if scenes else ""
        lines.append(f"\n### Задание {index}{where}\n{str(task.get('instruction') or '').strip()}")
    lines.append("")
    return "\n".join(lines)


def pending(project: Any, kind: str | None = None) -> list[dict[str, Any]]:
    tasks = load(project)["tasks"]
    return [task for task in tasks if kind is None or str(task.get("kind") or "") == kind]
