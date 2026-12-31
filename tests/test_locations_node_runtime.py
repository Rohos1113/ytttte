from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import nodes, semantic_node_batches, spatial_batch_planning


@pytest.fixture
def env(tmp_path, monkeypatch):
    apply = SimpleNamespace(
        load_scenes=AsyncMock(return_value=[SimpleNamespace(number=1, uuid="scene1")]),
        load_characters=AsyncMock(return_value={}), load_backgrounds=AsyncMock(return_value={}),
        save_artifact=Mock(return_value=tmp_path / "locations.json"), write_scene_attrs=AsyncMock(),
    )
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "_scene_dict", lambda f: {"номер": 1, "id": "scene1", "место": "room", "фон": ""})
    monkeypatch.setattr(nodes, "_vo", lambda: SimpleNamespace(shots_node_vo_source=lambda *a: None))
    read_master = Mock(return_value="PASSPORT CUSTOM {{СЦЕНЫ}} {{РЕЕСТР}}")
    monkeypatch.setattr(nodes, "_read_master", read_master)
    ask = AsyncMock(return_value={"response": "mock"})
    monkeypatch.setattr(nodes, "_ask_json", ask)
    generate = AsyncMock(side_effect=AssertionError("No shot generation allowed"))
    picture = Mock(side_effect=AssertionError("No image prompt allowed"))
    monkeypatch.setattr(nodes, "_plan_scene_shots", generate)
    monkeypatch.setattr(nodes, "_shot_prompt_from_fields", picture)
    return SimpleNamespace(apply=apply, project=SimpleNamespace(id=4, data_dir=tmp_path),
                           session=SimpleNamespace(commit=AsyncMock()), ask=ask,
                           generate=generate, picture=picture, read_master=read_master)


@pytest.mark.asyncio
async def test_locations_uses_own_master_and_planning_callback_not_shots(env, monkeypatch):
    plan = {"locations": {"room": {}}, "scenes": {"1": {}}}

    async def load(path, scenes, registry, ask, **kwargs):
        assert path == env.project.data_dir / "spatial-layout-v1.json"
        assert scenes == [{"номер": 1, "id": "scene1", "место": "room", "фон": ""}]
        assert kwargs == {"master": "PASSPORT CUSTOM {{СЦЕНЫ}} {{РЕЕСТР}}",
                          "project": env.project, "node_key": "locations-node"}
        assert await ask("mapping request") == {"response": "mock"}
        return plan

    loader = AsyncMock(side_effect=load)
    monkeypatch.setattr(semantic_node_batches, "location_plan", loader)
    result = await nodes._run_locations(env.session, env.project, node_key="locations-node")
    loader.assert_awaited_once()
    env.ask.assert_awaited_once_with(env.project, "locations-node", "mapping request", "Планирование локаций.")
    assert env.read_master.call_args.args[1] == "locations-node"
    env.generate.assert_not_awaited()
    env.picture.assert_not_called()
    env.apply.write_scene_attrs.assert_not_awaited()
    assert "Локации: 1, сцен: 1" in result.reply_text
    assert len(result.output_paths) == 2


@pytest.mark.asyncio
async def test_shots_without_locations_fail_before_any_llm_or_image_prompt(env, monkeypatch):
    loader = AsyncMock(side_effect=AssertionError("Shots cannot plan locations"))
    monkeypatch.setattr(spatial_batch_planning, "load_batched_spatial_plan", loader)
    with pytest.raises(RuntimeError, match="Локации"):
        await nodes._run_shots(env.session, env.project, node_key="shots-node")
    loader.assert_not_awaited()
    env.ask.assert_not_awaited()
    env.generate.assert_not_awaited()
    env.picture.assert_not_called()
    env.apply.write_scene_attrs.assert_not_awaited()
    env.session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_locations_missing_scenes_fail_before_model(env):
    env.apply.load_scenes.return_value = []
    with pytest.raises(RuntimeError, match="Нет сцен"):
        await nodes._run_locations(env.session, env.project, node_key="locations-node")
    env.ask.assert_not_awaited()
    env.picture.assert_not_called()
