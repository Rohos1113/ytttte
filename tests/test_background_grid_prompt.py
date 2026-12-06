"""Production 2x2 sheet prompt contract: no source/DB mutation or fake views."""
from __future__ import annotations

import copy
import re

import pytest

from app.services.plan_cinema.background_sheets import (
    _AUDITED_LANDMARK_AXES,
    POSITIONS,
    expand_sheets,
    landmark_relative_prompt,
    location_sheets,
)

_CARDINAL = re.compile(
    r"\b(?:north|south|east|west|northern|southern|eastern|western|"
    r"northeast|northwest|southeast|southwest|north-northeast|north-northwest|"
    r"south-southeast|south-southwest|east-northeast|east-southeast|"
    r"west-northwest|west-southwest)\b",
    re.IGNORECASE,
)


def _attrs(location_id: str = "adelfus_house", source_key: str | None = None, n: int = 7) -> dict:
    source_key = source_key or _AUDITED_LANDMARK_AXES[location_id][0]
    return {
        "background_plan_version": 2,
        "location_id": location_id,
        "source_key": source_key,
        "место": "Test location",
        "виды": [
            {
                "id": f"accepted-{i:03d}",
                "промт": (
                    f"Empty fixed camera view {i}; camera at the north end, facing west-northwest; "
                    "keep the southern entrance and eastern window."
                ),
            }
            for i in range(n)
        ],
    }


def _panel_bodies(prompt: str) -> list[str]:
    # Лист 2x2 печатает одну строку на панель: заголовок + реальные ракурсы камеры.
    return [part.split("\n", 1)[0] for part in prompt.split("PANEL ")[1:]]


def test_sheet_has_exact_four_panels_and_shared_retention_rules() -> None:
    attrs = _attrs(n=5)
    before = copy.deepcopy(attrs)
    rows = location_sheets("f16", attrs)
    assert [row["code"] for row in rows] == ["f16", "f16-s02"]
    assert attrs == before
    for row in rows:
        sheet = row["attrs"]
        assert sheet["render_contract"] == "views_2x2"
        assert len(sheet["sheet_panels"]) == 4
        assert [p["position"] for p in sheet["sheet_panels"]] == list(POSITIONS)
        assert len(re.findall(r"(?m)^PANEL \d+ \(", sheet["промт"])) == 4
        assert "2x2 grid of four equal panels" in sheet["промт"]
        assert "Objects must NOT move" in sheet["промт"]
        assert "reference image is the basis for all four angles" in sheet["промт"]
        assert all(not _CARDINAL.search(body) for body in _panel_bodies(sheet["промт"]))
    assert rows[0]["attrs"]["source_view_ids"] == [f"accepted-{i:03d}" for i in range(4)]
    assert rows[1]["attrs"]["source_view_ids"] == ["accepted-004"]
    assert rows[1]["attrs"]["sheet_panels"][-1]["repeated_padding"] is True
    assert "repeat PANEL 1 exactly" in rows[1]["attrs"]["промт"]


def test_all_accepted_ids_stay_ordered_across_31_sheets() -> None:
    # This is the current production shape: 107 accepted views across 12
    # locations, yielding 31 virtual sheets. IDs are synthetic but cardinality
    # and ordering match the registry contract; no four-view test fixture leaks.
    counts = [14, 11, 2, 11, 3, 7, 9, 11, 12, 6, 7, 14]
    locations = list(_AUDITED_LANDMARK_AXES)
    assert len(locations) == len(counts)
    all_rows: list[dict] = []
    expected_ids: list[str] = []
    for location_id, count in zip(locations, counts, strict=True):
        attrs = _attrs(location_id, n=count)
        rows = location_sheets(f"f{locations.index(location_id) + 1:02d}", attrs)
        all_rows.extend(rows)
        expected_ids.extend([f"accepted-{i:03d}" for i in range(count)])
        assert all(not _CARDINAL.search(body) for row in rows for body in _panel_bodies(row["attrs"]["промт"]))
    assert len(all_rows) == 31
    actual_ids = [view_id for row in all_rows for view_id in row["attrs"]["source_view_ids"]]
    assert len(actual_ids) == 107
    assert actual_ids == expected_ids
    assert all(len(row["attrs"]["sheet_panels"]) == 4 for row in all_rows)


def test_unknown_source_revision_keeps_prompt_unchanged() -> None:
    prompt = "Camera at the north wall."
    rewritten, audit = landmark_relative_prompt(
        prompt, {"location_id": "adelfus_house", "source_key": "wrong"}
    )
    assert rewritten == prompt
    assert audit == []
    rows = location_sheets("f99", _attrs("unknown", "unknown-source", n=1))
    assert rows
    # Без поля «камера» панель печатает нейтральную строку, а не выдуманный ракурс.
    assert "camera angle as specified for this panel." in rows[0]["attrs"]["промт"]


def test_non_directional_prompt_is_preserved_exactly() -> None:
    prompt = "Empty fixed camera view; the table is beside the door."
    rewritten, audit = landmark_relative_prompt(
        prompt,
        {"location_id": "not-in-table", "source_key": "not-needed"},
    )
    assert rewritten == prompt
    assert audit == []


def test_rewrite_is_deterministic_and_records_every_replacement() -> None:
    attrs = {"location_id": "store", "source_key": _AUDITED_LANDMARK_AXES["store"][0]}
    prompt = "northwest camera; east doorway; west wall; south-facing window"
    first = landmark_relative_prompt(prompt, attrs)
    second = landmark_relative_prompt(prompt, attrs)
    assert first == second
    assert len(first[1]) == 4
    assert not _CARDINAL.search(first[0])
    assert all(set(item) == {"start", "end", "source", "replacement"} for item in first[1])


@pytest.mark.parametrize(
    ("location_id", "expected"),
    [
        ("adelfus_house", (
            "bedroom end", "front-entrance end", "kitchen-fixture side", "dining-table and sideboard side",
        )),
        ("recruitment_exit", (
            "recruitment-building boundary", "road boundary opposite recruitment building",
            "perimeter opposite drainage-gutter and bench side", "drainage-gutter and bench side",
        )),
        ("spaceport_platform", (
            "closed-hangar boundary", "fence boundary opposite closed hangar",
            "spacecraft side", "sliding-gate and truck-cab side",
        )),
        ("ship_dining_room", (
            "serving-counter end", "main-entrance end",
            "floor-plan right-table-column side", "floor-plan left-table-column side",
        )),
    ],
)
def test_audited_landmarks_use_actual_plan_boundaries(location_id: str, expected: tuple[str, ...]) -> None:
    attrs = _attrs(location_id, n=1)
    rewritten, audit = landmark_relative_prompt("north; south; east; west", attrs)
    assert _AUDITED_LANDMARK_AXES[location_id][1] == expected
    assert rewritten == "; ".join(f"[{label}]" for label in expected)
    assert len(audit) == 4
    assert not _CARDINAL.search(rewritten)
    for ambiguous in ("road-gate", "gate-side", "service-lane", "service-door", "bedroom-window"):
        assert ambiguous not in rewritten
    # Table columns are tied to the immutable floor plan, never screen-left/right.
    assert "screen-left" not in rewritten and "screen-right" not in rewritten


def test_legacy_plan_is_passed_through_unchanged() -> None:
    attrs = {"промт": "north-facing legacy view"}
    assert expand_sheets({"f01": attrs}) == {"f01": attrs}
