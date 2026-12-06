import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import nodes


def card(number=1, place="комната, день"):
    return {"номер": number, "id_плана": ["P1"], "место": place,
            "персонажи": ["Иван"], "предметы": [], "событие": "Иван закрывает дверь",
            "примечание": "", "сцена": "Иван закрывает дверь.", "сцена_вставка": False,
            "возврат_к_сцене": 0, "продолжение_фона": False, "кадров_макс": 0}


def reply():
    return json.dumps({"пункты": [{"код": "P1", "текст": "Иван закрывает дверь"}],
                       "сцены": [card()]}, ensure_ascii=False)


def setup_runtime(monkeypatch, tmp_path, ask):
    text = ("Иван закрывает дверь. " * 450).strip()
    project = SimpleNamespace(id=4, data_dir=tmp_path)
    saved = {}

    def save(project, node, name, payload):
        saved[name] = payload
        path = tmp_path / "excel_gpt_uploads" / node / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return tmp_path / name

    monkeypatch.setattr(nodes, "_source", lambda: SimpleNamespace(
        read_node_input_text=lambda *_: (text, "topic")))
    monkeypatch.setattr(nodes, "_read_master", lambda *_: "Сценарий: {{ПЛАН}}")
    monkeypatch.setattr(nodes, "_ask_text", ask)
    monkeypatch.setattr(nodes, "_apply", lambda: SimpleNamespace(save_artifact=save))
    ensure = AsyncMock(return_value=[1])
    monkeypatch.setattr(nodes, "_ensure_scene_cells", ensure)
    monkeypatch.setattr(nodes, "_map_scene_characters_to_codes", AsyncMock(return_value=0))
    return project, saved, ensure


@pytest.mark.asyncio
async def test_chunks_validated_and_written_only_after_success(monkeypatch, tmp_path):
    ask = AsyncMock(return_value=reply())
    project, saved, ensure = setup_runtime(monkeypatch, tmp_path, ask)
    result = await nodes._run_scenes(SimpleNamespace(), project, node_key="n_excel_gpt_pk_scenes")
    assert ask.await_count >= 3
    for call in ask.await_args_list:
        chunk = call.args[2].removeprefix("Сценарий: ")
        assert len(chunk) <= 4000
        assert chunk.rstrip().endswith(".")
    final = saved[nodes.ARTIFACT_SCENES]
    assert len(final["пункты"]) == ask.await_count
    assert len(final["сцены"]) == 1
    assert final["сцены"][0]["id_плана"] == [f"P{i}" for i in range(1, ask.await_count + 1)]
    ensure.assert_awaited_once()
    assert result.output_paths == [tmp_path / nodes.ARTIFACT_SCENES]


@pytest.mark.asyncio
async def test_bad_later_chunk_never_publishes_partial_result(monkeypatch, tmp_path):
    ask = AsyncMock(side_effect=[reply(), "{}", "{}", "{}"])
    project, saved, ensure = setup_runtime(monkeypatch, tmp_path, ask)
    with pytest.raises(RuntimeError, match="фрагмент 2"):
        await nodes._run_scenes(SimpleNamespace(), project, node_key="n_excel_gpt_pk_scenes")
    assert nodes.ARTIFACT_SCENES not in saved
    ensure.assert_not_awaited()


@pytest.mark.asyncio
async def test_resume_uses_only_identical_request_cache(monkeypatch, tmp_path):
    ask = AsyncMock(return_value=reply())
    project, saved, ensure = setup_runtime(monkeypatch, tmp_path, ask)
    await nodes._run_scenes(SimpleNamespace(), project, node_key="n_excel_gpt_pk_scenes")
    calls = ask.await_count
    await nodes._run_scenes(SimpleNamespace(), project, node_key="n_excel_gpt_pk_scenes")
    assert ask.await_count == calls
    assert all(row["cached"] for row in saved[nodes.ARTIFACT_SCENES]["chunks"])
    request = tmp_path / "excel_gpt_uploads/n_excel_gpt_pk_scenes/scenes-request-001-attempt-1.json"
    data = json.loads(request.read_text(encoding="utf-8"))
    data["prompt"] = "другой запрос"
    request.write_text(json.dumps(data), encoding="utf-8")
    await nodes._run_scenes(SimpleNamespace(), project, node_key="n_excel_gpt_pk_scenes")
    assert ask.await_count == calls + 1


@pytest.mark.asyncio
async def test_explicit_place_alias_keeps_time_and_characters(monkeypatch, tmp_path):
    ask = AsyncMock(return_value=reply())
    project, saved, ensure = setup_runtime(monkeypatch, tmp_path, ask)
    project.meta = {"plan_cinema_scene_place_aliases": {"комната": "комната Ивана"}}
    await nodes._run_scenes(SimpleNamespace(), project, node_key="n_excel_gpt_pk_scenes")
    final = saved[nodes.ARTIFACT_SCENES]
    assert final["сцены"][0]["место"] == "комната Ивана, день"
    assert final["сцены"][0]["персонажи"] == ["Иван"]
    assert final["place_aliases"] == {"комната": "комната Ивана"}


def test_dialogue_reporting_is_not_a_false_style_failure():
    scene = card()
    scene["сцена"] = "Иван сообщает о пропаже ключа отцу. Отец объявляет о поиске."
    assert nodes._scene_style_problems([scene]) == []
