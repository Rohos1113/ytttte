"""Explicit event coverage permits editing, not omission of nonverbal beats."""
import copy

import pytest

from app.services.plan_cinema import shot_inputs
from app.services.plan_cinema.shot_logic_coverage import logic_coverage_problems


def logic(*ids):
    return {"таймлайн": [{"порядок": ident, "что_делает": f"Событие {ident}"} for ident in ids]}


def shots(*refs):
    return [{"id": f"K{index}", "логика_ids": value} for index, value in enumerate(refs, 1)]


def test_nine_shots_can_cover_eleven_logic_beats():
    source = logic(*range(1, 12))
    rows = shots([1], [2, 3], [4], [5], [6, 7], [8], [9], [10], [11])
    assert len(rows) == 9 < len(source["таймлайн"])
    assert logic_coverage_problems(rows, source) == []


def test_one_shot_can_merge_all_adjacent_beats():
    assert logic_coverage_problems(shots([1, 2, 3]), logic(1, 2, 3)) == []


def test_split_beat_with_contiguous_reaction_and_result_is_allowed():
    rows = shots([1], [1], [1, 2], [2], [3])
    rows[1]["роль"] = "реакция"
    rows[3]["роль"] = "последствие"
    assert logic_coverage_problems(rows, logic(1, 2, 3)) == []


def test_consecutive_duplicates_use_the_same_compression_rule_inside_a_shot():
    assert logic_coverage_problems(shots([1, 1, 2], [2, 3]), logic(1, 2, 3)) == []


def test_coverage_uses_actual_timeline_ids_not_invented_positions():
    assert logic_coverage_problems(shots([2, 4], [7]), logic(2, 4, 7)) == []


@pytest.mark.parametrize("refs", [
    ([1], [3]),  # Nonverbal middle event omitted, even if speech is intact.
    ([1], [1], [3]),  # Adequate number of shots is still no proof.
    ([1], [2]),  # Final consequence omitted.
    ([2], [3]),  # Opening event omitted.
    ([1], [2], [99], [3]),  # Unknown reference among otherwise complete coverage.
    ([1], [2], [1], [3]),  # Returning to a beat after progressing is forbidden.
    ([2], [1], [3]),
    ([1, 3, 2],),
    ([1], [], [2, 3]),
    (),
])
def test_missing_unknown_reordered_backward_and_empty_references_fail(refs):
    assert logic_coverage_problems(shots(*refs), logic(1, 2, 3))


@pytest.mark.parametrize("bad_ref", [0, -1, True, False, "1", 1.0, None, {}, []])
def test_refs_must_be_positive_integers_not_bool_or_coercible_values(bad_ref):
    assert logic_coverage_problems(shots([1, bad_ref, 2]), logic(1, 2))


@pytest.mark.parametrize("row", [{}, {"логика_ids": None}, {"логика_ids": 1},
                                  {"логика_ids": "1"}, {"логика_ids": (1,)}, None])
def test_malformed_or_missing_ref_lists_fail(row):
    assert logic_coverage_problems([row], logic(1))


@pytest.mark.parametrize("bad_shots", [None, {}, "shots", ()])
def test_shot_collection_must_be_a_list(bad_shots):
    assert logic_coverage_problems(bad_shots, logic(1))


@pytest.mark.parametrize("bad_logic", [[], "logic", {"таймлайн": None}, {"таймлайн": {}},
                                       {"таймлайн": [None]}, {"таймлайн": [{}]},
                                       {"таймлайн": [{"порядок": True}]},
                                       {"таймлайн": [{"порядок": "1"}]},
                                       {"таймлайн": [{"порядок": 0}]},
                                       {"таймлайн": [{"порядок": 1}, {"порядок": 1}]}])
def test_invalid_source_timeline_is_not_silently_accepted(bad_logic):
    assert logic_coverage_problems(shots([1]), bad_logic)


@pytest.mark.parametrize("source", [None, {}, {"таймлайн": []}])
def test_empty_timeline_allows_explicit_empty_refs(source):
    assert logic_coverage_problems(shots([], []), source) == []
    assert logic_coverage_problems([], source) == []
    assert logic_coverage_problems(shots([1]), source)


def test_inputs_are_not_mutated_on_success_or_failure():
    source = logic(1, 2, 3)
    for rows in (shots([1, 2], [2, 3]), shots([1], [3])):
        before = copy.deepcopy((rows, source))
        logic_coverage_problems(rows, source)
        assert (rows, source) == before

def test_single_scene_units_logic_coverage():
    """attrs[логика_сцены] ноды-приёма: единицы верхним уровнем, без списка сцен."""
    logic = {
        "номер": 3,
        "единицы": [
            {"порядок": 1, "тип": "реплика", "реплика": 1},
            {"порядок": 2, "тип": "действие"},
            {"порядок": 3, "тип": "реплика", "реплика": 2},
        ],
    }
    shots = [
        {"порядок": 1, "логика_ids": [1]},
        {"порядок": 2, "логика_ids": [2, 3]},
    ]
    assert logic_coverage_problems(shots, logic) == []
    bad = " ".join(logic_coverage_problems([{"порядок": 1, "логика_ids": [9]}], logic))
    assert "неизвестный порядок Логики 9" in bad
    dup = " ".join(
        logic_coverage_problems(shots, {"единицы": [{"порядок": 1}, {"порядок": 1}]})
    )
    assert "повтор порядка" in dup


def test_batch_logic_filters_single_scene_units():
    logic = {
        "номер": 3,
        "единицы": [{"порядок": 1, "бит": 1}, {"порядок": 2, "бит": 1}, {"порядок": 3, "бит": 2}],
        "биты": [{"бит": 1}, {"бит": 2}],
    }
    sub = shot_inputs.batch_logic(logic, [{"порядок": 1}, {"порядок": 2}])
    assert [unit["порядок"] for unit in sub["единицы"]] == [1, 2]
    assert [bit["бит"] for bit in sub["биты"]] == [1]
    assert [unit["порядок"] for unit in logic["единицы"]] == [1, 2, 3]
