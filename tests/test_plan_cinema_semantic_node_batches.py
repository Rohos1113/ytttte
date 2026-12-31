"""Offline schema adapters: refusals, validation, merge and durable resume."""
import json
from types import SimpleNamespace

import pytest

from app.services.node_progress import finish_progress, track_node_progress
from app.services.plan_cinema import nodes as n
from app.services.plan_cinema import semantic_node_batches as b


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(n, "node_llm_choice", lambda *args: ("test-model", "medium"))
    return SimpleNamespace(data_dir=str(tmp_path), id=1, meta={})


def cast_reply(numbers, name="Иван", code="c01"):
    return {"персонажи": [{"id": code, "имя": name, "правила": ""}],
            "сцены": [{"номер": number, "персонажи": [name]} for number in numbers]}


@pytest.mark.asyncio
async def test_cast_refusal_halves_and_resume_keeps_accepted(project, monkeypatch):
    data = {"сцены": [{"номер": i, "id_плана": [f"P{i}"]} for i in range(1, 5)],
            "пункты": [{"код": f"P{i}", "текст": f"Действие {i}"} for i in range(1, 5)]}
    calls = []
    fail = True
    observed = []

    async def ask(project, key, prompt, accompanying):
        nonlocal fail
        rows = json.loads(prompt)
        numbers = [row["номер"] for row in rows]
        calls.append(numbers)
        observed.append(json.loads(tracker.path.read_text(encoding="utf-8"))["progress"])
        if len(rows) > 1:
            raise RuntimeError("provider refusal")
        if numbers == [2] and fail:
            raise ValueError("JSON invalid")
        return cast_reply(numbers, "Иван" if numbers[0] < 3 else "Пётр")

    monkeypatch.setattr(n, "_ask_json", ask)
    with track_node_progress(project, "cast") as tracker:
        with pytest.raises(RuntimeError, match="минимальная"):
            await b.cast_payload(project, "cast", "{{СЦЕНЫ}}", data)
        assert tracker.batched and not tracker.complete
        assert tracker.total == 1
        assert tracker.fractions == {"0": 0.25}
        assert observed == [0, 0, 0, 25]
        assert json.loads(tracker.path.read_text(encoding="utf-8"))["progress"] == 25
    assert calls == [[1, 2, 3, 4], [1, 2], [1], [2]]
    calls.clear()
    observed.clear()
    fail = False
    with track_node_progress(project, "cast") as tracker:
        result = await b.cast_payload(project, "cast", "{{СЦЕНЫ}}", data)
        assert observed == [25, 50, 50, 75]
        assert tracker.fractions == {"0": 1.0}
        assert json.loads(tracker.path.read_text(encoding="utf-8"))["progress"] == 99
        finish_progress(tracker)
        assert json.loads(tracker.path.read_text(encoding="utf-8"))["progress"] == 100
    assert [1] not in calls
    assert calls == [[2], [3, 4], [3], [4]]
    assert [(row["id"], row["имя"]) for row in result["персонажи"]] == [("c01", "Иван"), ("c02", "Пётр")]
    assert [row["номер"] for row in result["сцены"]] == [1, 2, 3, 4]


def test_cast_remaps_variation_base_and_scene_ids():
    first = cast_reply([1], "Иван")
    second = {"персонажи": [{"id": "c01", "имя": "Пётр", "правила": ""},
                            {"id": "c02", "имя": "Пётр — ранен (вариация c01)", "правила": "c01"}],
              "сцены": [{"номер": 2, "персонажи": ["c02"]}]}
    result = b.merge_cast([first], second)
    assert result["персонажи"][2]["id"] == "c03"
    assert result["персонажи"][2]["правила"] == "c02"
    assert "вариация c02" in result["персонажи"][2]["имя"]
    assert result["сцены"][1]["персонажи"] == [result["персонажи"][2]["имя"]]


@pytest.mark.asyncio
async def test_skeleton_wrong_numbers_split_and_singleton_is_terminal(project, monkeypatch):
    calls = []

    async def ask(project, key, prompt, accompanying):
        rows = json.loads(prompt)
        calls.append([row["номер"] for row in rows])
        return {"сцены": [{"номер": 1, "сцена": "Действие"}]}

    monkeypatch.setattr(n, "_ask_json", ask)
    with pytest.raises(RuntimeError, match="исходные номера"):
        await b.skeleton_scenes(project, "skeleton", "{{СЦЕНЫ}}", {"сцены": [{"номер": 1}, {"номер": 2}]}, [])
    assert calls == [[1, 2], [1], [2]]


@pytest.mark.asyncio
async def test_scenes_preserve_whole_sentences_and_merge(project, monkeypatch):
    from app.services.plan_cinema.scene_chunks import merge_chunk_replies

    calls = []
    fake_split = SimpleNamespace(
        parse_plan_reply=lambda raw, **kwargs: ([('P1', raw)], [{"номер": 1, "id_плана": ["P1"], "место": raw, "сцена": raw}]),
        fix_homoglyphs=lambda value: value,
        fix_scene_homoglyphs=lambda value: value,
        insert_scene_problems=lambda scenes: [],
    )
    monkeypatch.setattr(n, "_split", lambda: fake_split)
    monkeypatch.setattr(n, "_scene_reply_problems", lambda *args: [])

    async def ask(project, key, prompt, accompanying):
        calls.append(prompt)
        if prompt == "Первое. Второе!":
            raise ValueError("invalid JSON")
        return prompt

    monkeypatch.setattr(n, "_ask_text", ask)
    replies = await b.scene_replies(project, "scenes", "{{ПЛАН}}", "Первое. Второе!")
    assert calls == ["Первое. Второе!", "Первое.", " Второе!"]
    points, scenes = merge_chunk_replies(replies)
    assert [point[0] for point in points] == ["P1", "P2"]
    assert [scene["id_плана"] for scene in scenes] == [["P1"], ["P2"]]
    await b.scene_replies(project, "scenes", "{{ПЛАН}}", "Первое. Второе!")
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_locations_happy_path_uses_one_call(project, tmp_path):
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return {"locations": {"yard": {"id": "yard", "revision": 1,
                                       "description": "полный паспорт"}},
                "scenes": {"1": {"location_id": "yard", "initial_state": {}},
                           "2": {"location_id": "yard", "initial_state": {}}}}

    with track_node_progress(project, "locations") as tracker:
        result = await b.location_plan(
            tmp_path / "layout.json",
            [{"номер": 1, "место": "двор, день"}, {"номер": 2, "место": "двор, ночь"}],
            [], ask, master="MASTER {{СЦЕНЫ}} {{РЕЕСТР}}", project=project,
            node_key="locations")
        assert tracker.total == 2
        assert tracker.fractions == {"maps": 1.0, "passports": 1.0}
        assert json.loads(tracker.path.read_text(encoding="utf-8"))["progress"] == 99
        finish_progress(tracker)
        assert json.loads(tracker.path.read_text(encoding="utf-8"))["progress"] == 100
    assert len(calls) == 1
    assert "Объедини названия" not in calls[0]
    assert "Фиксированная карта" not in calls[0]
    assert set(result["locations"]) == {"yard"}


@pytest.mark.asyncio
async def test_locations_single_call_merges_same_place_ids(project, tmp_path):
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return {"locations": {
            "yard_day": {"id": "yard_day", "revision": 1, "description": "двор днём"},
            "yard_night": {"id": "yard_night", "revision": 1, "description": "двор ночью"}},
                "scenes": {
            "1": {"location_id": "yard_day", "initial_state": {}},
            "2": {"location_id": "yard_night", "initial_state": {}}}}

    result = await b.location_plan(
        tmp_path / "layout.json",
        [{"номер": 1, "место": "двор, день"}, {"номер": 2, "место": "двор, ночь"}],
        [], ask, master="{{СЦЕНЫ}} {{РЕЕСТР}}", project=project,
        node_key="locations")
    assert len(calls) == 1
    assert set(result["locations"]) == {"yard_day"}
    assert result["scenes"]["2"]["location_id"] == "yard_day"


@pytest.mark.asyncio
async def test_locations_single_call_rejects_non_ascii_ids_and_falls_back(project, tmp_path):
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        if "Объедини названия" not in prompt and "Фиксированная карта" not in prompt:
            return {"locations": {"двор": {"id": "двор", "revision": 1,
                                           "description": "полный паспорт"}},
                    "scenes": {"1": {"location_id": "двор", "initial_state": {}}}}
        if "Фиксированная карта" not in prompt:
            return {"scenes": {"1": "yard"}}
        return {"locations": {"yard": {"id": "yard", "revision": 1,
                                       "description": "полный паспорт"}},
                "scenes": {"1": {"location_id": "yard", "initial_state": {}}}}

    result = await b.location_plan(tmp_path / "layout.json",
                                   [{"номер": 1, "место": "двор"}], [], ask,
                                   master="{{СЦЕНЫ}} {{РЕЕСТР}}", project=project,
                                   node_key="locations")
    assert len(calls) == 3
    assert "Объедини названия" in calls[1]
    assert set(result["locations"]) == {"yard"}


@pytest.mark.asyncio
async def test_locations_control_exception_does_not_fall_back(project, tmp_path):
    class StepCancelledError(Exception):
        pass

    calls = []

    async def ask(prompt):
        calls.append(prompt)
        raise StepCancelledError("explicit stop")

    with pytest.raises(StepCancelledError, match="explicit stop"):
        await b.location_plan(tmp_path / "layout.json",
                              [{"номер": 1, "место": "двор"}], [], ask,
                              master="{{СЦЕНЫ}} {{РЕЕСТР}}", project=project,
                              node_key="locations")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_locations_split_only_complete_passport_ids(project, monkeypatch, tmp_path):
    scenes = [{"номер": 1, "место": "двор"}, {"номер": 2, "место": "дом"}, {"номер": 3, "место": "двор"}]
    calls = []
    observed = []
    single_attempts = []

    async def ask(prompt):
        if "Объедини названия" not in prompt and "Фиксированная карта" not in prompt:
            single_attempts.append(prompt)
            raise RuntimeError("single call refused")
        observed.append(json.loads(tracker.path.read_text(encoding="utf-8"))["progress"])
        calls.append(prompt)
        if "Фиксированная карта" not in prompt:
            return {"scenes": {"1": "yard", "2": "house", "3": "yard"}}
        mapping = json.loads(prompt.split("Фиксированная карта паспортных ID (ровно один паспорт на ID): ")[1])
        if len(set(mapping.values())) > 1:
            raise RuntimeError("refusal")
        location = next(iter(mapping.values()))
        return {"locations": {location: {"id": location, "revision": 1, "description": "полный паспорт"}},
                "scenes": {number: {"location_id": location, "initial_state": {}} for number in mapping}}

    with track_node_progress(project, "locations") as tracker:
        result = await b.location_plan(tmp_path / "layout.json", scenes, [], ask,
            master="{{СЦЕНЫ}} {{РЕЕСТР}}", project=project, node_key="locations")
        assert tracker.total == 2
        assert tracker.fractions == {"maps": 1.0, "passports": 1.0}
        assert observed == [0, 50, 50, 75]
        assert json.loads(tracker.path.read_text(encoding="utf-8"))["progress"] == 99
        finish_progress(tracker)
        assert json.loads(tracker.path.read_text(encoding="utf-8"))["progress"] == 100
    assert len(single_attempts) == 1
    assert set(result["locations"]) == {"yard", "house"}
    # Two nonadjacent scenes of the same passport are never separated.
    assert '"1": "yard", "3": "yard"' in calls[2]
    assert len(calls) == 4
    with track_node_progress(project, "locations") as tracker:
        await b.location_plan(tmp_path / "layout.json", scenes, [], ask,
            master="{{СЦЕНЫ}} {{РЕЕСТР}}", project=project, node_key="locations")
        assert tracker.fractions == {"maps": 1.0, "passports": 1.0}
        assert json.loads(tracker.path.read_text(encoding="utf-8"))["progress"] == 99
        finish_progress(tracker)
        assert json.loads(tracker.path.read_text(encoding="utf-8"))["progress"] == 100
    assert len(calls) == 4
    await b.location_plan(tmp_path / "layout.json", scenes, [], ask,
        master="Изменённый мастер {{СЦЕНЫ}} {{РЕЕСТР}}", project=project, node_key="locations")
    assert len(calls) == 8  # Prompt changes invalidate both final and child checkpoints.
    assert len(single_attempts) == 2


@pytest.mark.asyncio
async def test_locations_fallback_mapping_call_includes_selected_style(project, tmp_path, monkeypatch):
    from app.services import prompt_library

    project.meta = {"video_style_prompts": {
        "locations": {"step": "excel_gpt", "name": "style_locations_test"}}}
    monkeypatch.setattr(prompt_library, "read_prompt",
                        lambda step, name: "STYLE: grimdark locations")
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        if "Объедини названия" not in prompt and "Фиксированная карта" not in prompt:
            raise RuntimeError("single call refused")
        if "Фиксированная карта" not in prompt:
            return {"scenes": {"1": "yard"}}
        return {"locations": {"yard": {"id": "yard", "revision": 1,
                                      "description": "полный паспорт"}},
                "scenes": {"1": {"location_id": "yard", "initial_state": {}}}}

    await b.location_plan(tmp_path / "layout.json",
                          [{"номер": 1, "место": "двор"}], [], ask,
                          master="{{СЦЕНЫ}} {{РЕЕСТР}}", project=project,
                          node_key="locations")
    assert len(calls) == 3
    assert "Объедини названия" in calls[1]
    assert "STYLE: grimdark locations" in calls[1]


@pytest.mark.asyncio
async def test_locations_passport_failure_keeps_completed_mapping_progress(project, tmp_path):
    scenes = [{"номер": 1, "место": "двор"}]
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        if "Объедини названия" not in prompt and "Фиксированная карта" not in prompt:
            raise RuntimeError("single call refused")
        if "Фиксированная карта" not in prompt:
            return {"scenes": {"1": "yard"}}
        assert tracker.fractions == {"maps": 1.0}
        assert json.loads(tracker.path.read_text(encoding="utf-8"))["progress"] == 50
        raise ValueError("passport refusal")

    path = tmp_path / "failed-layout.json"
    with track_node_progress(project, "locations") as tracker:
        with pytest.raises(RuntimeError, match="passport refusal"):
            await b.location_plan(path, scenes, [], ask,
                master="{{СЦЕНЫ}} {{РЕЕСТР}}", project=project, node_key="locations")
        assert tracker.total == 2
        assert tracker.fractions == {"maps": 1.0}
        saved = json.loads(tracker.path.read_text(encoding="utf-8"))
        assert saved["progress"] == 50
        assert not saved["complete"]
    assert len(calls) == 3
    assert not path.exists()


@pytest.mark.asyncio
async def test_legacy_backgrounds_keep_locations_whole_and_renumber(project, monkeypatch):
    built = {"сцены": [{"сцена": i} for i in [1, 2, 3]],
             "keys": {1: "yard", 2: "house", 3: "yard"}, "frames": {1: 1, 2: 2, 3: 1}}
    calls = []

    async def ask(project, key, prompt, accompanying):
        numbers = [row["сцена"] for row in json.loads(prompt)]
        calls.append(numbers)
        if len(numbers) == 3:
            return {"фоны": []}  # Validation, not just transport, must split.
        return {"фоны": [{"id": "f01", "место": "место", "сцены": numbers}]}

    monkeypatch.setattr(n, "_ask_json", ask)
    result = await b.legacy_backgrounds(project, "backgrounds", "{{КАДРЫ}}", built)
    assert calls == [[1, 3, 2], [1, 3], [2]]
    assert result["code_by_scene"] == {1: "f01", 3: "f01", 2: "f02"}


@pytest.mark.asyncio
async def test_backgrounds_v2_single_location_refusal_is_terminal(project, monkeypatch):
    from app.services.plan_cinema import background_planning as bg

    monkeypatch.setattr(n, "_apply", lambda: SimpleNamespace(load_scenes=lambda *args: _async_value([object()])))
    monkeypatch.setattr(bg, "build_jobs", lambda *args: [
        {"location_id": "yard", "source_key": "key", "prompt": "complete location", "shots": []}])
    calls = []

    async def ask(*args):
        calls.append(args[2])
        raise ValueError("refusal")

    monkeypatch.setattr(n, "_ask_text", ask)
    with pytest.raises(RuntimeError, match="минимальная"):
        await b.backgrounds_v2(None, project, node_key="backgrounds", master="master", scene_numbers=None)
    assert calls == ["complete location"]


async def _async_value(value):
    return value
