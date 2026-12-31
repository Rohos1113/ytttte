from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import dialogue_semantics, nodes


@pytest.mark.parametrize("reject_always", [False, True])
async def test_dialogue_semantic_singleton_rejection_before_publish(monkeypatch, reject_always, tmp_path):
    scene = {"id": "uuid1", "номер": 1, "персонажи": [], "id_плана": ["P1"]}
    apply = SimpleNamespace(
        load_scenes=AsyncMock(return_value=[object()]),
        load_characters=AsyncMock(return_value={}),
        write_scene_attrs=AsyncMock(),
        save_artifact=lambda *a: "result.json",
    )
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "_scene_dict", lambda frame: scene)
    monkeypatch.setattr(nodes, "_plan_points", lambda project: [("P1", "test")])
    monkeypatch.setattr(nodes, "_read_master", lambda *a: "prompt")
    ask = AsyncMock(return_value={"тип": "нет", "реплики": []})
    monkeypatch.setattr(nodes, "_ask_json", ask)
    review = AsyncMock(side_effect=([['missing'], ['missing'], ['missing']] if reject_always else [['missing'], []]))
    monkeypatch.setattr(dialogue_semantics, "validate_dialogue_semantics", review)
    project = SimpleNamespace(id=4, data_dir=tmp_path)
    session = SimpleNamespace(commit=AsyncMock())
    # P1 is already the smallest source-owned unit. Even a later successful
    # verdict must not cause an implicit retry or publish unaccepted speech.
    with pytest.raises(RuntimeError, match="минимальная логическая пачка не принята.*missing"):
        await nodes._run_dialogues(session, project, node_key="test")
    apply.write_scene_attrs.assert_not_awaited()
    assert ask.await_count == 1
    assert review.await_count == 1
