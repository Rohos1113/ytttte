"""Final image prompts contain physical source facts, never an injected visual style."""
from __future__ import annotations

from app.services.plan_cinema import direct_prompt_node as node


def test_finalize_ignores_even_nonempty_legacy_style_argument_and_keeps_geometry():
    value = node.finalize("Полное кто где, позы и эмоции", {"visible_characters": []}, {}, "FORBIDDEN_VISUAL_STYLE")
    assert "FORBIDDEN_VISUAL_STYLE" not in value
    assert "стил" not in node._LOCK.lower()
    assert value.startswith("Полное кто где, позы и эмоции")


def test_prompt_input_preserves_entire_shot_placement_pose_emotion_task_and_filming():
    start = {"кто_где": "FULL_WHO_WHERE north east south west", "позы": "FULL_POSES", "эмоции": "FULL_EMOTIONS", "задача": "FULL_TASK", "камера": {"точка": "FULL_CAMERA"}, "ориентация_локации": "UPPER_NORTH"}
    end = {**start, "кто_где": "END_WHO_WHERE", "позы": "END_POSES"}
    card = {"id": "S1-K1", "позы": "RAW_START_MUST_NOT_LEAK", "image_prompt_v2": {
        "start": {"prompt": "COMPILED_START", "visible_characters": [], "shot_data": start},
        "end": {"prompt": "COMPILED_END", "visible_characters": [], "shot_data": end}}}
    actual = node.prompt_input(card)
    assert actual["выбор_кадра"]["кандидаты"]["начало"]["данные"] == start
    assert actual["выбор_кадра"]["кандидаты"]["конец"]["данные"] == end
    assert "RAW_START_MUST_NOT_LEAK" not in str(actual)
    actual["выбор_кадра"]["кандидаты"]["конец"]["данные"]["камера"]["точка"] = "CHANGED_COPY"
    assert end["камера"]["точка"] == "FULL_CAMERA"


def test_finalize_preserves_long_body_over_old_3600_budget_without_truncation():
    body = "G" * 4100
    value = node.finalize(body, {"visible_characters": []}, {}, "FORBIDDEN_STYLE")
    assert value.startswith(body) and len(value) <= 4900


def test_finalize_rejects_omitted_or_shortened_source_fragments_not_append_or_trim():
    import pytest

    state = {"visible_characters": [], "required_text": ["FULL WHO WHERE", "FULL POSES", "FULL EMOTIONS", "TASK", "NORTH_CAMERA"]}
    complete = "\n".join(state["required_text"])
    assert node.finalize(complete, state, {}, "") .startswith(complete)
    for fragment in state["required_text"]:
        with pytest.raises(ValueError, match="опустил обязательные"):
            node.finalize(complete.replace(fragment, "short"), state, {}, "")


async def test_actual_node_missing_full_source_twice_does_not_write(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    import pytest

    from app.services.plan_cinema import apply, nodes

    required = ["WHO_WHERE_FULL", "POSES_FULL", "EMOTIONS_FULL", "TASK_FULL", "NORTH_UPPER_FULL"]
    raw = {"id": "S1-K1", "действие": "Одно мгновение у стола.", "съемка": {"точность": "одна картинка", "задача": "TASK_FULL"}}
    state = {"prompt": "\n".join(required), "visible_characters": [], "required_text": required,
             "shot_data": {"кто_где": required[0], "задача": "TASK_FULL", "камера": {"фокус": "TASK_FULL"}}}
    compiled = {**raw, "image_prompt_v2": {"source_fingerprint": "fresh", "start": state, "end": None}}
    frame = SimpleNamespace(id=1, uuid="scene", number=1, attrs={"кадры": [raw]}, image_prompt="old")
    monkeypatch.delenv("PLAN_CINEMA_SCENES", raising=False)
    monkeypatch.delenv("PLAN_CINEMA_SHOT_IDS", raising=False)
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[frame]))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value={}))
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={}))
    monkeypatch.setattr(node, "compile_cards", Mock(return_value=([compiled], [compiled])))
    monkeypatch.setattr(node, "location_reference", Mock(return_value={"code": "f16"}))
    monkeypatch.setattr(nodes, "_resolve_style", Mock(side_effect=AssertionError("Style forbidden")))
    monkeypatch.setattr(nodes, "_compact_style", Mock(side_effect=AssertionError("Style forbidden")))
    monkeypatch.setattr(nodes, "_read_master", Mock(return_value="MASTER {{стиль}} {{кадры}}"))
    ask = AsyncMock(return_value={"кадры": [{"id": "S1-K1", "выбор": {"тип": "кадр", "момент": "начало", "причина": "Один момент.", "цитата": "Одно мгновение у стола."},
                                             "визуальная_постановка": "WHO_WHERE_FULL", "опоры_постановки": ["TASK_FULL"],
                                             "промт_картинки": "КАДР: WHO_WHERE_FULL only"}]})
    monkeypatch.setattr(nodes, "_ask_json", ask)
    write = AsyncMock()
    monkeypatch.setattr(apply, "write_scene_attrs", write)
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "report.json"))
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    with pytest.raises(ValueError, match="опустил обязательные"):
        await node.run_prompts(session, SimpleNamespace(id=4), node_key="pk_prompts")
    assert ask.await_count == 2
    assert "POSES_FULL" in ask.await_args.args[2] and "3600" not in ask.await_args.args[2]
    write.assert_not_awaited()
    session.commit.assert_not_awaited()
    ask.reset_mock()
    with pytest.raises(ValueError, match="опустил обязательные"):
        await node.run_prompts(session, SimpleNamespace(id=4), node_key="pk_prompts", max_attempts=1)
    assert ask.await_count == 1
    write.assert_not_awaited()
    session.commit.assert_not_awaited()
    state["location"] = {"layout": "two_views_9x16"}
    state["shot_data"]["ориентация_локации"] = ""
    ask.reset_mock()
    with pytest.raises(ValueError, match="ориентация"):
        await node.run_prompts(session, SimpleNamespace(id=4), node_key="pk_prompts")
    ask.assert_not_awaited()
    write.assert_not_awaited()
    session.commit.assert_not_awaited()
