import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import nodes, shot_semantics


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.delenv("PLAN_CINEMA_SCENES", raising=False)
    frames = [SimpleNamespace(number=n, uuid=f"scene-{n}") for n in (1, 2)]
    passport = {"id": "room", "revision": 1, "zones": [
        {"id": "entry", "description": "Вход"}, {"id": "table", "description": "Стол"},
    ], "anchors": []}
    initial = {"c03": {"zone": "entry", "holding": [], "visible": True}}
    plan = {"locations": {"room": passport}, "scenes": {
        "1": {"location_id": "room", "initial_state": initial},
        "2": {"location_id": "room", "initial_state": {}},
    }}
    apply = SimpleNamespace(
        load_scenes=AsyncMock(return_value=frames), load_backgrounds=AsyncMock(return_value={}),
        load_characters=AsyncMock(return_value={"c03": {"id": "c03", "имя": "Аделфус"}}), write_scene_attrs=AsyncMock(),
        save_artifact=Mock(return_value=tmp_path / "artifact.json"),
    )
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "_vo", lambda: SimpleNamespace(shots_node_vo_source=lambda *a: None))
    monkeypatch.setattr(nodes, "_scene_dict", lambda f: {
        "id": f.uuid, "номер": f.number, "фон": "", "место": "room", "сцена": "Действие",
    })
    monkeypatch.setattr(nodes, "_speech_of", lambda f: {"тип": "нет", "реплики": []})
    monkeypatch.setattr(nodes, "_background_placeholder", lambda s: {})
    monkeypatch.setattr(nodes, "_read_master", lambda *a: "master")
    monkeypatch.setattr(nodes, "_shot_prompt_from_fields", lambda *a: "rendered picture")
    import json
    (tmp_path / "spatial-layout-v1.json").write_text(json.dumps({"plan": plan}), encoding="utf-8")
    monkeypatch.setattr(nodes, "_parallel_limits", lambda: (1, 0.0))
    critic = AsyncMock(return_value=[])
    monkeypatch.setattr(shot_semantics, "validate_shot_semantics", critic)
    session = SimpleNamespace(commit=AsyncMock())
    project = SimpleNamespace(id=4, data_dir=tmp_path)
    return SimpleNamespace(apply=apply, session=session, project=project, critic=critic, initial=initial)


def delta(field, old, new):
    return {"entity": "c03", "field": field, "from": old, "to": new, "action": "Переход"}


def attempt(changes):
    return nodes._ShotAttempt([{"id": "K1", "говорит": "", "реплика": "", "пространство": {
        "camera": {"zone": "entry", "target": "c03", "axis_side": "south"},
        "changes": changes,
    }}], [])


@pytest.mark.asyncio
async def test_same_location_concurrent_scenes_use_state_available_at_start(runtime, monkeypatch):
    import asyncio

    inputs = []
    both_started = asyncio.Event()

    async def generate(project, node_key, scene, speech, background, **kwargs):
        inputs.append(copy.deepcopy(scene))
        if len(inputs) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=2)
        if scene["номер"] == 1:
            return attempt([delta("zone", "entry", "table"), delta("holding", [], ["document"])])
        return attempt([delta("pose", None, "Сидит")])

    generator = AsyncMock(side_effect=generate)
    monkeypatch.setattr(nodes, "_plan_scene_shots", generator)
    result = await nodes._run_shots(runtime.session, runtime.project, node_key="shots")
    assert generator.await_count == 2
    initial_by_scene = {scene["номер"]: scene["начальное_состояние"] for scene in inputs}
    assert initial_by_scene[1] == runtime.initial
    assert initial_by_scene[2] == {}
    assert runtime.apply.write_scene_attrs.await_count == 2
    written = {call.args[2]: call.args[3] for call in runtime.apply.write_scene_attrs.await_args_list}
    first, second = written["scene-1"], written["scene-2"]
    assert second["начальное_состояние"] == {}
    assert second["конечное_состояние"]["c03"]["pose"] == "Сидит"
    assert "промт_картинки" not in first["кадры"][0]
    assert "кто_где" not in first["кадры"][0]
    assert "позы" not in first["кадры"][0]
    runtime.critic.assert_not_awaited()
    assert "сцен 2" in result.reply_text


@pytest.mark.asyncio
async def test_invalid_delta_is_saved_once_per_scene_without_critic(runtime, monkeypatch):
    def generate(*args, **kwargs):
        answer = attempt([delta("zone", "wrong", "table")])
        answer.problems.append("quality concern must not block")
        return answer

    generator = AsyncMock(side_effect=generate)
    monkeypatch.setattr(nodes, "_plan_scene_shots", generator)
    await nodes._run_shots(runtime.session, runtime.project, node_key="shots")
    assert generator.await_count == 2
    assert runtime.apply.write_scene_attrs.await_count == 2
    assert runtime.session.commit.await_count == 2
    runtime.critic.assert_not_awaited()
    for call in runtime.apply.write_scene_attrs.await_args_list:
        assert call.args[3]["конечное_состояние"]["c03"]["zone"] == "table"
    assert all(call.args[2] != "shots-checkpoints.json" for call in runtime.apply.save_artifact.call_args_list)


@pytest.mark.asyncio
async def test_quality_validators_and_renderers_are_not_called(runtime, monkeypatch):
    from app.services.plan_cinema import spatial_contract, spatial_identity

    def forbidden(*args, **kwargs):
        raise AssertionError("Automatic shot validation/correction must not run")

    for module, names in (
        (shot_semantics, ("shot_replica_problems", "validate_shot_semantics")),
        (spatial_contract, ("validate_spatial_shots", "materialize_spatial_shots", "render_spatial_composition")),
        (spatial_identity, ("canonical_state_problems", "make_spatial_image_prompt")),
    ):
        for name in names:
            monkeypatch.setattr(module, name, forbidden)

    async def generate(*args, **kwargs):
        answer = attempt([delta("zone", "wrong", "table")])
        answer.kadry[0].update({"кто_где": "Исходная композиция модели", "позы": "Исходная поза модели"})
        return answer

    generator = AsyncMock(side_effect=generate)
    monkeypatch.setattr(nodes, "_plan_scene_shots", generator)
    await nodes._run_shots(runtime.session, runtime.project, node_key="shots")
    assert generator.await_count == 2
    for call in runtime.apply.write_scene_attrs.await_args_list:
        row = call.args[3]["кадры"][0]
        assert row["кто_где"] == "Исходная композиция модели"
        assert row["позы"] == "Исходная поза модели"
        assert "промт_картинки" not in row


@pytest.mark.asyncio
async def test_second_run_reuses_all_scene_checkpoints_without_generation(runtime, monkeypatch):
    generator = AsyncMock(side_effect=lambda *args, **kwargs: attempt([delta("zone", "entry", "table")]))
    monkeypatch.setattr(nodes, "_plan_scene_shots", generator)
    await nodes._run_shots(runtime.session, runtime.project, node_key="shots")
    assert generator.await_count == 2
    first_writes = copy.deepcopy({call.args[2]: call.args[3] for call in runtime.apply.write_scene_attrs.await_args_list})
    runtime.apply.write_scene_attrs.reset_mock()
    await nodes._run_shots(runtime.session, runtime.project, node_key="shots")
    assert generator.await_count == 2
    second_writes = {call.args[2]: call.args[3] for call in runtime.apply.write_scene_attrs.await_args_list}
    assert second_writes == first_writes
    runtime.critic.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_parallel_scene_resume_generates_only_missing_scene(runtime, monkeypatch):
    import asyncio

    monkeypatch.setattr(nodes, "_parallel_limits", lambda: (3, 0.0))
    first_committed = asyncio.Event()
    original_write = runtime.apply.write_scene_attrs

    async def write(*args, **kwargs):
        await original_write(*args, **kwargs)
        if args[2] == "scene-1":
            first_committed.set()

    monkeypatch.setattr(runtime.apply, "write_scene_attrs", AsyncMock(side_effect=write))
    requested = []
    fail = True

    async def generate(project, node_key, scene, speech, background, **kwargs):
        requested.append(scene["номер"])
        if scene["номер"] == 2 and fail:
            await asyncio.wait_for(first_committed.wait(), timeout=2)
            raise RuntimeError("scene two failed")
        return attempt([delta("pose", None, "Сидит")])

    monkeypatch.setattr(nodes, "_plan_scene_shots", AsyncMock(side_effect=generate))
    with pytest.raises(RuntimeError, match="scene two failed"):
        await nodes._run_shots(runtime.session, runtime.project, node_key="shots")
    assert requested.count(1) == 1 and requested.count(2) == 1
    assert first_committed.is_set()
    fail = False
    await nodes._run_shots(runtime.session, runtime.project, node_key="shots")
    assert requested.count(1) == 1
    assert requested.count(2) == 2
    runtime.critic.assert_not_awaited()
