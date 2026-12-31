"""Проверки жёсткой фиксации мизансцены (ноды «Шоты» и «Камера»)."""

from __future__ import annotations

from app.services.plan_cinema.staging_lock import (
    check_camera_staging,
    check_staging_lock,
    present_codes,
)

REGISTRY = [
    {"id": "c01", "имя": "Отец"},
    {"id": "c02", "имя": "Мать"},
    {"id": "c03", "имя": "Аделфус"},
]


def card(shot_id: str, who_where: str, poses: str, changes: list[dict] | None = None) -> dict:
    return {
        "id": shot_id,
        "кто_где": who_where,
        "позы": poses,
        "пространство": {"changes": list(changes or [])},
    }


def change(entity: str, field: str, before: str, after: str) -> dict:
    return {"entity": entity, "field": field, "from": before, "to": after, "action": "шаг"}


WHO = (
    "Мать (c02) стоит у южного края стола, рядом с отцом. "
    "Отец (c01) стоит у восточного края стола. "
    "Аделфус (c03) стоит в проходе перед отцом."
)
POSES = (
    "Мать стоит с соединёнными перед передником руками. "
    "Отец стоит, опустив пустые руки вдоль тела. "
    "Аделфус стоит лицом к отцу, руки свободно опущены."
)


def test_repeated_staging_passes() -> None:
    shots = [card("S1-K1", WHO, POSES), card("S1-K2", WHO, POSES)]
    assert check_staging_lock(shots, REGISTRY) == []


def test_moved_place_without_declaration_fails() -> None:
    shots = [
        card("S1-K1", WHO, POSES),
        card(
            "S1-K2",
            "Мать (c02) стоит у северного края стола, рядом с буфетом. "
            "Отец (c01) стоит у восточного края стола. "
            "Аделфус (c03) стоит в проходе перед отцом.",
            POSES,
        ),
    ]
    problems = check_staging_lock(shots, REGISTRY)
    assert any("c02" in item and "положение" in item for item in problems)


def test_declared_zone_change_passes_and_sticks() -> None:
    moved = (
        "Мать (c02) стоит у северного края стола, рядом с буфетом. "
        "Отец (c01) стоит у восточного края стола. "
        "Аделфус (c03) стоит в проходе перед отцом."
    )
    shots = [
        card("S1-K1", WHO, POSES),
        card("S1-K2", moved, POSES, [change("c02", "zone", "у южного края стола", "у северного края стола")]),
        card("S1-K3", moved, POSES),
    ]
    assert check_staging_lock(shots, REGISTRY) == []


def test_pose_change_without_declaration_fails() -> None:
    new_poses = (
        "Мать стоит с соединёнными перед передником руками. "
        "Отец стоит, опустив пустые руки вдоль тела. "
        "Аделфус повернулся к двери, руки свободно опущены."
    )
    shots = [card("S1-K1", WHO, POSES), card("S1-K2", WHO, new_poses)]
    problems = check_staging_lock(shots, REGISTRY)
    assert any("c03" in item and "поза" in item for item in problems)


def test_pose_change_reflected_in_next_shot() -> None:
    new_poses = (
        "Мать стоит с соединёнными перед передником руками. "
        "Отец стоит, опустив пустые руки вдоль тела. "
        "Аделфус повернулся к двери, руки свободно опущены."
    )
    shots = [
        card("S1-K1", WHO, POSES),
        card("S1-K2", WHO, new_poses, [change("c03", "pose", "стоит лицом к отцу", "повернулся к двери")]),
        card("S1-K3", WHO, new_poses),
    ]
    assert check_staging_lock(shots, REGISTRY) == []


def test_present_codes_reads_who_and_poses() -> None:
    text = "Отец (c01) стоит у стола. Аделфус (c03) стоит в проходе."
    assert present_codes({"кто_где": text, "позы": ""}, REGISTRY) == {"c01", "c03"}


def test_camera_adds_unknown_character_fails() -> None:
    shots = [card("S1-K1", WHO, POSES)]
    rows = [
        {
            "shot_id": "S1-K1",
            "камера_начало": {
                "видимые_персонажи": [
                    {"код": "c01", "видимость": "в полный рост", "положение": "слева"},
                    {"код": "c04", "видимость": "в полный рост", "положение": "справа"},
                ]
            },
            "камера_конец": {"видимые_персонажи": []},
        }
    ]
    problems = check_camera_staging(rows, shots, REGISTRY)
    assert any("c04" in item for item in problems)


def test_camera_shows_person_outside_shot_fails() -> None:
    shots = [card("S1-K1", "Отец (c01) стоит у стола.", "Отец стоит прямо.")]
    rows = [
        {
            "shot_id": "S1-K1",
            "камера_начало": {
                "видимые_персонажи": [{"код": "c02", "видимость": "в полный рост", "положение": "справа"}]
            },
            "камера_конец": {"видимые_персонажи": []},
        }
    ]
    problems = check_camera_staging(rows, shots, REGISTRY)
    assert any("c02" in item for item in problems)
