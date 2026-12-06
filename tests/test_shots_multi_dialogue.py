import copy

import pytest

from app.services.plan_cinema.shot_dialogue import insert_source_dialogue


@pytest.fixture
def speech():
    return {"тип": "диалог", "реплики": [
        {"кто": "c01", "текст": "  «Да!»\nНет. ", "эмоция": "тихо", "extra": {"exact": [1]}},
        {"кто": "c02", "текст": "Да?", "эмоция": ""},
        {"кто": "c01", "текст": "  «Да!»\nНет. ", "эмоция": "тихо"},
    ]}


def test_multiple_exact_source_copies_no_flatten_or_input_mutation(speech):
    row = {"реплики_ids": [1, 2, 3], "говорит": "invented", "реплика": "rewritten", "действие": "Без изменений"}
    before = copy.deepcopy((row, speech))
    result = insert_source_dialogue(row, speech)
    assert result["реплики"] == speech["реплики"]
    assert not {"говорит", "реплика", "реплика_id"} & result.keys()
    assert result["действие"] == row["действие"]
    assert (row, speech) == before
    result["реплики"][0]["extra"]["exact"].append(2)
    assert speech["реплики"][0]["extra"]["exact"] == [1]
    result["реплики_ids"].append(4)
    assert row["реплики_ids"] == [1, 2, 3]


@pytest.mark.parametrize("reference", [{"реплика_id": 2}, {"реплики_ids": [2]}])
def test_single_reference_preserves_exact_plural_fields_and_emotion(speech, reference):
    result = insert_source_dialogue(reference, speech)
    assert result["реплики"] == [speech["реплики"][1]]
    assert result["реплики_ids"] == [2]
    assert not {"говорит", "реплика", "реплика_id"} & result.keys()


@pytest.mark.parametrize("reference", [{}, {"реплика_id": None}, {"реплики_ids": []}])
def test_empty_references_clear_model_speech(speech, reference):
    result = insert_source_dialogue({"говорит": "c99", "реплика": "invented", **reference}, speech)
    assert result["реплики"] == []
    assert not {"говорит", "реплика", "реплика_id"} & result.keys()


@pytest.mark.parametrize("reference", [
    {"реплики_ids": None}, {"реплики_ids": "1"}, {"реплики_ids": [True]},
    {"реплики_ids": [0]}, {"реплики_ids": [4]}, {"реплики_ids": [1, 1]},
    {"реплики_ids": [2, 1]}, {"реплики_ids": [1.0]}, {"реплика_id": False},
    {"реплика_id": "1"}, {"реплика_id": []},
])
def test_malformed_references_raise(speech, reference):
    with pytest.raises(RuntimeError):
        insert_source_dialogue(reference, speech)


def test_plural_references_override_legacy_reference(speech):
    result = insert_source_dialogue({"реплики_ids": [1, 2], "реплика_id": 3}, speech)
    assert result["реплики"] == speech["реплики"][:2]


def test_partial_scene_coverage_is_not_a_gate(speech):
    assert insert_source_dialogue({"реплики_ids": [3]}, speech)["реплики"] == [speech["реплики"][2]]


@pytest.mark.parametrize("source", [{"реплики": "bad"}, {"реплики": [None]}, {"реплики": [{"кто": "c01"}]}])
def test_malformed_source_reference_fails(source):
    with pytest.raises(RuntimeError):
        insert_source_dialogue({"реплика_id": 1}, source)
