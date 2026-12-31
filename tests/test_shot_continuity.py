"""Регрессии проверки непрерывности персонажей по шотам."""

from __future__ import annotations

from app.services.plan_cinema.shot_continuity import (
    shot_continuity_problems,
    shot_continuity_repair_manifest_from_findings,
)


def _shot(
    shot_id: str,
    visible: list[str],
    who: str,
    action: str,
    *,
    changes: list[dict] | None = None,
) -> dict:
    return {
        "id": shot_id,
        "кто_где": who,
        "позы": "",
        "действие": action,
        "съемка": {
            "точность": "одна картинка",
            "начало": {"видимые": [{"код": code} for code in visible]},
        },
        "пространство": {"initial": {}, "changes": changes or []},
    }


def test_person_lost_from_frame() -> None:
    shots = [
        _shot(
            "S1-K1",
            ["c01", "c02"],
            "Лоргар (c01) — на помосте. Несущие Слово (c02) — в трёх шеренгах.",
            "c01 идёт к краю помоста.",
        ),
        _shot(
            "S1-K2",
            ["c01"],
            "Лоргар (c01) — в одном шаге от края. Несущие Слово (c02) — в трёх шеренгах.",
            "c01 делает завершающий шаг.",
        ),
    ]
    found = shot_continuity_problems(shots, scene_number=1)
    loss = [row for row in found if row["kind"] == "person_lost"]
    assert [(row["character"], row["shot"]) for row in loss] == [
        ("c02", "S1-K1→S1-K2")
    ]


def test_person_lost_is_not_flagged_when_exit_is_described() -> None:
    shots = [
        _shot(
            "S1-K1",
            ["c01", "c02"],
            "Лоргар (c01) — на помосте. Несущие Слово (c02) — в трёх шеренгах.",
            "c01 идёт к краю помоста.",
        ),
        _shot(
            "S1-K2",
            ["c01"],
            "Лоргар (c01) — в одном шаге от края. Несущие Слово (c02) — в трёх шеренгах.",
            "Несущие Слово (c02) уходят из кадра.",
        ),
    ]
    found = shot_continuity_problems(shots, scene_number=1)
    assert not [row for row in found if row["kind"] == "person_lost"]


def test_person_moved_without_action() -> None:
    shots = [
        _shot(
            "S2-K1",
            ["c31"],
            "Лоргар (c31) — у южной двери.",
            "Лоргар стоит у двери.",
        ),
        _shot(
            "S2-K2",
            ["c31"],
            "Лоргар (c31) — у северного стола.",
            "Лоргар смотрит на экран.",
            changes=[
                {
                    "entity": "c31",
                    "field": "zone",
                    "from": "У южной двери.",
                    "to": "У северного стола.",
                    "action": "",
                }
            ],
        ),
    ]
    found = shot_continuity_problems(shots, scene_number=2)
    moved = [row for row in found if row["kind"] == "person_moved"]
    assert [(row["character"], row["shot"]) for row in moved] == [
        ("c31", "S2-K1→S2-K2")
    ]


def test_person_moved_is_not_flagged_when_action_describes_move() -> None:
    shots = [
        _shot(
            "S2-K1",
            ["c31"],
            "Лоргар (c31) — у южной двери.",
            "Лоргар стоит у двери.",
        ),
        _shot(
            "S2-K2",
            ["c31"],
            "Лоргар (c31) — у северного стола.",
            "Лоргар проходит от двери к северному столу.",
            changes=[
                {
                    "entity": "c31",
                    "field": "zone",
                    "from": "У южной двери.",
                    "to": "У северного стола.",
                    "action": "",
                }
            ],
        ),
    ]
    found = shot_continuity_problems(shots, scene_number=2)
    assert not [row for row in found if row["kind"] == "person_moved"]


def test_repair_manifest_targets_the_next_shot() -> None:
    shots = [
        _shot(
            "S1-K1",
            ["c01", "c02"],
            "Лоргар (c01) — на помосте. Несущие Слово (c02) — в трёх шеренгах.",
            "c01 идёт к краю помоста.",
        ),
        _shot(
            "S1-K2",
            ["c01"],
            "Лоргар (c01) — в одном шаге от края. Несущие Слово (c02) — в трёх шеренгах.",
            "c01 делает завершающий шаг.",
        ),
    ]
    findings = shot_continuity_problems(shots, scene_number=1)
    manifest = shot_continuity_repair_manifest_from_findings(findings)
    patches = manifest["patches"]
    assert len(patches) == 1
    op = patches[0]["operations"][0]
    assert op["op"] == "shot_text_append"
    assert op["scene"] == 1
    assert op["shot_ids"] == ["S1-K2"]
    assert op["field"] == "действие"
    assert "c02" in op["text"] and "уходит" in op["text"]
