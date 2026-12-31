"""Canonical shot speech has references and one plural materialized dialogue only."""
from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema import nodes, report
from app.services.plan_cinema.shot_dialogue import insert_source_dialogue

SPEECH = {"реплики": [{"кто": "c01", "текст": "Точно.", "адресат": "c02"}, {"кто": "c02", "текст": "Да.", "эмоция": "ровно"}]}


@pytest.mark.parametrize("references", [[], [1], [1, 2]])
def test_publication_removes_stale_singleton_aliases_preserves_exact_plural(references):
    row = {"id": "S1-K1", "реплики_ids": references, "говорит": "WRONG", "реплика": "STALE", "реплика_id": 99}
    before = copy.deepcopy(row)
    result = insert_source_dialogue(row, SPEECH)
    assert "говорит" not in result and "реплика" not in result and "реплика_id" not in result
    assert result["реплики_ids"] == references
    assert result["реплики"] == [SPEECH["реплики"][i - 1] for i in references]
    assert row == before
    if references:
        result["реплики"][0]["текст"] = "changed copy"
        assert SPEECH["реплики"][0]["текст"] == "Точно."


def test_legacy_single_reference_is_normalized_to_plural_without_republishing_alias():
    result = insert_source_dialogue({"id": "S1-K1", "реплика_id": 2}, SPEECH)
    assert result["реплики_ids"] == [2]
    assert result["реплики"] == [SPEECH["реплики"][1]]
    assert "реплика_id" not in result and "говорит" not in result and "реплика" not in result


def test_plural_only_dialogue_report_keeps_exact_text_and_recipient_once():
    card = insert_source_dialogue({"id": "S1-K1", "реплики_ids": [1, 2]}, SPEECH)
    html = report._shots_table([card])
    assert html.count("Точно.") == 1 and html.count("Да.") == 1
    assert "c01 → c02" in html


def test_plural_dialogue_pairs_get_qc_exception_without_legacy_aliases():
    rows = [insert_source_dialogue({"id": f"S1-K{i}", "реплики_ids": [i]}, SPEECH) for i in (1, 2)]
    assert nodes._reply_pair_shot_ids(rows) == {"S1-K1", "S1-K2"}
    rows[1]["реплики"][0]["кто"] = "c01"
    assert nodes._reply_pair_shot_ids(rows) == set()


def test_plural_empty_wins_over_stale_singleton_in_qc_pair_detection():
    rows = [{"id": "S1-K1", "реплики": [], "говорит": "c01", "реплика": "STALE"},
            {"id": "S1-K2", "реплики": [{"кто": "c02", "текст": "Да."}]}]
    assert nodes._reply_pair_shot_ids(rows) == set()


def test_exact_replica_validator_reads_all_plural_lines_and_ignores_stale_aliases():
    from app.services.plan_cinema.shot_semantics import shot_replica_problems

    row = {"id": "S1-K1", "реплики": copy.deepcopy(SPEECH["реплики"]), "говорит": "WRONG", "реплика": "STALE"}
    assert shot_replica_problems([row], SPEECH) == []
    row["реплики"][1]["текст"] = "changed"
    assert any("R-DLG-EXACT" in problem for problem in shot_replica_problems([row], SPEECH))
