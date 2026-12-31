from __future__ import annotations

from types import SimpleNamespace

from app.services.plan_cinema import node_tasks


def _project(tmp_path):
    return SimpleNamespace(data_dir=tmp_path)


def test_compile_report_to_profile_node_tasks(tmp_path):
    project = _project(tmp_path)
    report = {
        "проблемы": [
            {
                "код": "I-01",
                "категория": "пропущенный_предмет",
                "важность": "высокая",
                "сцены": [2],
                "что_не_так": "В Консоли нет кода.",
                "что_должно_быть": "Зарегистрировать консоль в реестре предметов.",
                "доказательство": "S2-L4 ссылается на p25.",
                "нода_владелец": "Предметы",
            }
        ],
        "добавления": {
            "персонажи": [
                {
                    "имя": "Жители города",
                    "роль": "Гражданская сторона",
                    "внешность": "Группа людей.",
                    "одежда": "Гражданская одежда.",
                    "характер": "Не установлен.",
                    "правила": "",
                    "сцены": [7],
                    "обоснование": "Сцена называет жителей.",
                }
            ],
            "предметы": [],
            "сцены": [],
        },
    }

    tasks = node_tasks.compile_from_report(report)
    kinds = {task["kind"] for task in tasks}
    assert kinds == {"items", "cast"}
    assert any(task["kind"] == "cast" and "правила" in task["instruction"] for task in tasks)

    node_tasks.save(project, tasks)
    items_text = node_tasks.format_for_prompt(project, "items")
    assert "ЗАДАНИЯ ОТ НОДЫ ЦЕЛОСТНОСТИ" in items_text
    assert "консоль" in items_text.lower()
    assert "Жители города" not in items_text
    cast_text = node_tasks.format_for_prompt(project, "cast")
    assert "Жители города" in cast_text
    assert "консоль" not in cast_text.lower()


def test_prompt_addendum_can_be_cleared(tmp_path):
    project = _project(tmp_path)
    node_tasks.save(project, [{"kind": "logic", "instruction": "Проверь сцену 2."}])
    assert "Проверь сцену 2." in node_tasks.format_for_prompt(project, "logic")
    node_tasks.clear(project)
    assert node_tasks.format_for_prompt(project, "logic") == ""
