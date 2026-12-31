from app.services.plan_cinema.nodes import _normalize_kadry


def test_shots_insert_only_original_speaker_and_text_and_drop_camera():
    speech = {"реплики": [{"кто": "c02", "текст": "Точная реплика…"}]}
    rows = _normalize_kadry([{
        "номер": 999, "реплика_id": 1, "говорит": "c99", "реплика": "Придумано",
        "план": "ОБЩИЙ", "ракурс": "фронт", "высота": "уровень глаз",
        "камера": "у двери", "линза": "35", "пространство": {
            "camera": {"zone": "door"}, "changes": [],
        },
    }], speech, {"номер": 1})
    assert rows[0]["реплики"] == speech["реплики"]
    assert rows[0]["реплики_ids"] == [1]
    assert not {"говорит", "реплика", "реплика_id", "номер"} & rows[0].keys()
    assert not set(rows[0]) & {"план", "ракурс", "высота", "камера", "линза"}
    assert "camera" not in rows[0]["пространство"]


def test_shots_without_source_reference_cannot_invent_speech():
    row = _normalize_kadry([{"говорит": "c01", "реплика": "Чужая речь"}], {}, {"номер": 1})[0]
    assert row["реплики"] == [] and row["реплики_ids"] == []
    assert not {"говорит", "реплика", "реплика_id", "номер"} & row.keys()
