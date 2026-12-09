"""Правка промта локации под модерацию: точечно, без переписывания."""

from __future__ import annotations

from app.services.node_check_regen import _neutralize_location_prompt

PROMPT = (
    "Create one photorealistic location continuity card containing EXACTLY TWO landscape 16:9 frames.\n\n"
    "LOCATION: One and the same rectangular OPEN-TOP cargo bed of a heavy military truck in daylight. "
    "Open daylight sky is visible above the low sideboards.\n\n"
    "REAR END: The tailgate is lowered. The rear opening reveals a daylight rural road, fields and distant trees.\n\n"
    "Both frames depict the identical truck at the same moment, not two trucks and not two views."
)


def test_landscape_outside_vehicle_removed_rest_kept() -> None:
    cleaned, changes = _neutralize_location_prompt(PROMPT)
    assert "rural road" not in cleaned
    assert "fields and distant trees" not in cleaned
    # всё остальное на месте: ракурсы, детали, числа
    assert "EXACTLY TWO landscape 16:9 frames" in cleaned
    assert "tailgate is lowered" in cleaned
    assert "Both frames depict the identical truck" in cleaned
    # меняется ровно одно предложение: остальной текст не переписан
    assert len(PROMPT) - len(cleaned) < 0.4 * len(PROMPT)
    assert cleaned.count("\n\n") == PROMPT.count("\n\n")
    assert any("убрано описание за пределами локации" in change for change in changes)


def test_military_word_swapped_minimally() -> None:
    cleaned, changes = _neutralize_location_prompt(PROMPT)
    assert "military" not in cleaned.lower()
    assert "heavy utility truck" in cleaned
    assert any("military" in change for change in changes)


def test_prompt_without_triggers_untouched() -> None:
    safe = (
        "Create one photorealistic location continuity card with two frames.\n\n"
        "LOCATION: A bright office with oak desks, glass partitions and warm lamps.\n\n"
        "UPPER FRAME: Camera at the door, looking toward the window wall."
    )
    cleaned, changes = _neutralize_location_prompt(safe)
    assert cleaned == safe
    assert changes == []


def test_horizontally_is_not_horizon() -> None:
    prompt = (
        "A rolled tarpaulin is attached horizontally to the solid front bulkhead.\n\n"
        "A heavy utility truck bed with two benches."
    )
    cleaned, _ = _neutralize_location_prompt(prompt)
    assert "attached horizontally" in cleaned
