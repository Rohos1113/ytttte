"""Prompt change: exact references, explicit model route and isolated START/END."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Frame, Project
from app.services.llm_override import NodeLlmOverride
from app.services.montage_ai_change import rewrite_prompt_via_gpt
from app.services.montage_board_apply import _run_op_with_short_sessions
from app.services.montage_board_meta import normalize_queue_ops, slot_key_from_op
from app.services.montage_prompt_change_refs import freeze_prompt_change_refs, prompt_change_model


def test_freeze_refs_keeps_order_bytes_labels_and_detects_replacement(tmp_path):
    char = tmp_path / "characters" / "c05.png"
    item = tmp_path / "items" / "p02.png"
    char.parent.mkdir()
    item.parent.mkdir()
    char.write_bytes(b"character snapshot")
    item.write_bytes(b"item snapshot")
    frame = SimpleNamespace(attrs={"ref_manual": [{"id": "r1", "file": "items/p02.png", "имя": "часы"}]})
    snapshot = freeze_prompt_change_refs([char, item], tmp_path / "snapshot", frame=frame)
    manifest = json.loads(snapshot.manifest)
    assert [row["image_index"] for row in manifest] == [1, 2]
    assert [row["code"] for row in manifest] == ["c05", "p02"]
    assert manifest[1]["name"] == "часы"
    assert [path.read_bytes() for path in snapshot.files] == [b"character snapshot", b"item snapshot"]
    assert [path.name for path in snapshot.files] == ["c05.png", "p02.png"]
    snapshot.assert_current([char, item])
    char.write_bytes(b"replacement")
    assert snapshot.files[0].read_bytes() == b"character snapshot"
    with pytest.raises(RuntimeError, match="референсы изменились"):
        snapshot.assert_current([char, item])
    with pytest.raises(RuntimeError, match="референсы изменились"):
        snapshot.assert_current([item])


def test_free_system_demands_quality_and_current_reference_authority():
    from app.services.montage_ai_change import _SYSTEM_IMAGE_FREE

    assert "качественные, точные и согласованные" in _SYSTEM_IMAGE_FREE
    assert "готовые промты для генерации изображений" in _SYSTEM_IMAGE_FREE
    assert "единственный актуальный состав" in _SYSTEM_IMAGE_FREE
    assert "Удалённые оператором в монтаже референсы не восстанавливать" in _SYSTEM_IMAGE_FREE
    assert "Добавленные и заменённые референсы уже подгружены" in _SYSTEM_IMAGE_FREE
    assert "Старые Image N переадресовать по manifest" in _SYSTEM_IMAGE_FREE


def test_nine_refs_fail_before_creating_snapshot(tmp_path):
    with pytest.raises(RuntimeError, match="максимум 8"):
        freeze_prompt_change_refs([tmp_path / f"{i}.png" for i in range(9)], tmp_path / "snapshot")
    assert not (tmp_path / "snapshot").exists()


@pytest.mark.parametrize("provider", ["52pay", "vibecode"])
def test_model_is_gpt61_on_bound_provider(monkeypatch, provider):
    from app.settings import settings

    monkeypatch.setattr(settings, "vibecode_api_key", "test-only-placeholder")
    monkeypatch.setattr(
        "app.services.pay52_routes.resolve_text",
        lambda mid: SimpleNamespace(api_model="gpt-6.1-sol"),
    )
    bound = NodeLlmOverride("old-model", "stable", "text", provider, "Old", "high")
    selected = prompt_change_model(bound)
    suffix = "pay52" if provider == "52pay" else "vibecode"
    assert selected.model_id == f"gpt-6.1-sol-{suffix}"
    assert selected.provider == provider
    assert selected.reasoning_effort == "high"


def test_model_does_not_fallback_to_other_provider(monkeypatch):
    bound = NodeLlmOverride("old", "stable", "text", "52pay", "Old")
    monkeypatch.setattr("app.services.pay52_routes.resolve_text", lambda mid: None)
    with pytest.raises(RuntimeError, match="не настроен"):
        prompt_change_model(bound)
    with pytest.raises(RuntimeError, match="недоступен"):
        prompt_change_model(NodeLlmOverride("old", "stable", "text", "kie", "Old"))


@pytest.mark.asyncio
async def test_gpt_receives_current_prompt_refs_manifest_and_fixed_model(tmp_path, monkeypatch):
    captured = {}
    ref = tmp_path / "c05.png"
    ref.write_bytes(b"reference")
    monkeypatch.setattr(
        "app.services.pay52_routes.resolve_text",
        lambda mid: SimpleNamespace(api_model="gpt-6.1-sol"),
    )
    monkeypatch.setattr(
        "app.services.llm_override.generation_text_override",
        lambda *a, **k: NodeLlmOverride("other-model", "stable", "text", "52pay", "Other"),
    )

    class FakeGpt:
        async def ask_with_files(self, text, files, **kwargs):
            from app.services.llm_override import current_override
            captured.update(text=text, files=files, model=current_override().model_id)
            return "NEW BODY WITHOUT A CHARACTER CODE"

    monkeypatch.setattr("app.services.montage_ai_change.get_gpt_client", lambda: FakeGpt())
    result = await rewrite_prompt_via_gpt(
        voiceover_text="vo", kind="image", image_prompt="CURRENT c05", instruction="добавь дождь",
        rewrite_mode="free_describe", reference_paths=[ref], reference_manifest='[{"image_index":1,"code":"c05"}]',
    )
    assert result == "NEW BODY WITHOUT A CHARACTER CODE"
    assert captured["model"] == "gpt-6.1-sol-pay52"
    assert captured["files"] == [ref]
    assert "CURRENT c05" in captured["text"]
    assert '"image_index":1' in captured["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("is_end", [False, True])
async def test_free_describe_targets_exact_shot_phase_and_keeps_metadata(tmp_path, monkeypatch, is_end):
    refs = [tmp_path / name for name in ("f01.png", "c05.png", "p02.png")]
    for index, path in enumerate(refs):
        path.write_bytes(f"ref-{index}".encode())
    metadata = {"visible_characters": [{"code": "c05", "position": "left", "visibility": "full"}],
                "reference_descriptions": ["Image 1 location", "Image 2 c05", "Image 3 p02"]}
    card = {"id": "S1-K2", "действие": "opens door", "закадр": "shot vo",
            "image_prompt": {"version": 2, "start": {"prompt": "OLD START", **copy.deepcopy(metadata)},
                             "end": {"prompt": "OLD END", **copy.deepcopy(metadata)}},
            "промт_картинки": "OLD START", "промт_картинки_конец": "OLD END"}
    async with session_scope() as session:
        session.add(Project(id=1988, slug="prompt-change", topic="t", hero_mode="auto"))
        session.add(Frame(project_id=1988, number=1, uuid="prompt-change-frame", voiceover_text="shot vo", attrs={"кадры": [card]}))
    calls = []

    async def resolve(session, project, current_card, *, phase="start"):
        calls.append(phase)
        return SimpleNamespace(prompt=current_card["image_prompt"][phase]["prompt"], refs=refs)

    rewrite = AsyncMock(return_value="NEW PROMPT WITHOUT c05")
    monkeypatch.setattr("app.services.plan_cinema.image_prompt_refs_v2.resolve_card_refs", resolve)
    monkeypatch.setattr("app.services.montage_board_apply.rewrite_prompt_via_gpt", rewrite)
    monkeypatch.setattr("app.services.montage_board_apply.load_img_pr_master", lambda p: (None, ""))
    rendered = {}

    async def regenerate(session, project, *, frame_number, shot_id, reference_snapshot):
        reference_snapshot.assert_current(refs)
        rendered.update(shot_id=shot_id, refs=[path.read_bytes() for path in reference_snapshot.files])
        return shot_id, tmp_path / "out.png"

    monkeypatch.setattr("app.services.plan_cinema.shots_render.regenerate_shot_image", regenerate)
    target = "S1-K2-END" if is_end else "S1-K2"
    op = {"type": "image_free_describe", "frame_number": 1, "shot": 2 if is_end else 1,
          "shot_id": target, "instruction": "добавь дождь"}
    result = await _run_op_with_short_sessions(1988, op, {})
    phase = "end" if is_end else "start"
    other = "start" if is_end else "end"
    assert calls == [phase, phase]
    assert rewrite.await_args.kwargs["image_prompt"] == ("OLD END" if is_end else "OLD START")
    assert len(rewrite.await_args.kwargs["reference_paths"]) == 3
    assert rendered == {"shot_id": target, "refs": [b"ref-0", b"ref-1", b"ref-2"]}
    assert result["highlight"] == f"1:shot:{target}"
    assert slot_key_from_op(op) == f"1:shot:{target}"
    assert normalize_queue_ops([op])[0]["shot_id"] == target
    async with session_scope() as session:
        frame = (await session.execute(select(Frame).where(Frame.project_id == 1988))).scalar_one()
        saved = frame.attrs["кадры"][0]
    assert saved["image_prompt"][phase]["prompt"] == "NEW PROMPT WITHOUT c05"
    assert saved["image_prompt"][phase]["reference_descriptions"] == metadata["reference_descriptions"]
    assert saved["image_prompt"][phase]["visible_characters"] == metadata["visible_characters"]
    assert saved["image_prompt"][other]["prompt"] == card["image_prompt"][other]["prompt"]


@pytest.mark.asyncio
async def test_v2_effective_refs_include_manual_and_respect_exact_hidden_ids(tmp_path, monkeypatch):
    from app.services.montage_prompt_change_refs import apply_montage_reference_choices

    root = tmp_path
    project = Project(id=1991, slug="effective", topic="t", hero_mode="auto")
    # Use isolated settings data root through the real Project.data_dir property.
    root = project.data_dir
    refs = [root / "characters" / name for name in ("c01.png", "c010.png")]
    manual = root / "refs" / "new.png"
    for path in [*refs, manual]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(path.name.encode())
    card = {"id": "S1-K1", "image_prompt": {"start": {"prompt": "OLD"}}}
    frame = Frame(project_id=1991, number=1, uuid="effective-frame", voiceover_text="vo", attrs={
        "кадры": [card], "ref_hidden": "c01", "ref_manual": [{"id": "m1", "file": "refs/new.png", "имя": "новый"}],
    })
    async with session_scope() as session:
        session.add_all([project, frame])
    monkeypatch.setattr("app.services.plan_cinema.image_prompt_refs_v2.resolve_card_refs", AsyncMock(
        return_value=SimpleNamespace(prompt="OLD", refs=refs),
    ))
    monkeypatch.setattr("app.services.plan_cinema.image_prompt_refs_v2.validate_reference_transport", lambda *a, **k: None)
    state = {"prompt": "OLD", "reference_descriptions": ["Image 1 c01", "Image 2 c010"]}
    before = copy.deepcopy(state)
    prompt, effective = apply_montage_reference_choices(project, frame, card, state, "OLD", refs)
    assert prompt.startswith("OLD")
    assert "Image 1 c010" in prompt
    assert "Image 2 — reference: новый" in prompt
    assert state == before
    assert effective == [refs[1], manual]
    snapshot = freeze_prompt_change_refs(effective, tmp_path / "frozen", descriptions=["Image 1 c01", "Image 2 c010", "Image 3 new"])
    descriptions = [row["description"] for row in json.loads(snapshot.manifest)]
    assert descriptions[0] == "Image 1 c010"
    assert "c01" not in descriptions[1]
    manual.write_bytes(b"replaced manual")
    with pytest.raises(RuntimeError, match="референсы изменились"):
        snapshot.assert_current(effective)


def test_board_has_canonical_end_prompt_without_png(tmp_path, monkeypatch):
    from app.services.montage_board import _planned_shots_payload

    cards = [{"id": "S1-K1", "image_prompt": {"start": {"prompt": "CANONICAL START"},
               "end": {"prompt": "CANONICAL END"}}, "промт_картинки": "STALE"}]
    monkeypatch.setattr("app.services.vo_shot_expand.planned_shots_from_attrs", lambda frame: cards)
    payload = _planned_shots_payload(
        SimpleNamespace(), data_dir=tmp_path, chars_dir=tmp_path / "characters",
        items_dir=tmp_path / "items", backgrounds_dir=tmp_path / "backgrounds",
        char_names={}, item_names={},
    )
    assert payload[0]["промт_картинки"] == "CANONICAL START"
    assert payload[0]["промт_картинки_конец"] == "CANONICAL END"
    assert payload[0]["end_image_url"] is None


@pytest.mark.asyncio
async def test_legacy_effective_refs_keep_auto_items_manual_and_hidden_selection(tmp_path, monkeypatch):
    from app.services.montage_prompt_change_refs import resolve_legacy_change_inputs

    project = Project(id=1992, slug="legacy-refs", topic="t", hero_mode="auto")
    root = project.data_dir
    paths = [root / folder / name for folder, name in (
        ("characters", "c01.png"), ("characters", "c010.png"), ("items", "i02.png"), ("refs", "manual.png"),
    )]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(path.name.encode())
    frame = Frame(project_id=1992, number=1, uuid="legacy-refs-frame", voiceover_text="vo", image_prompt="OLD", attrs={
        "characters": "c01, c010", "предметы": "i02", "ref_hidden": "c01",
        "ref_manual": [{"id": "m1", "file": "refs/manual.png", "имя": "manual"}],
    })
    async with session_scope() as session:
        session.add_all([project, frame])
    monkeypatch.setattr("app.services.plan_cinema.image_prompt_refs_v2.validate_reference_transport", lambda *a, **k: None)
    monkeypatch.setattr("app.services.montage_board_regen._lock_montage_image_refs", lambda project, fr, text, refs, **kw: (text, refs))
    async with session_scope() as session:
        loaded = (await session.execute(select(Frame).where(Frame.project_id == 1992))).scalar_one()
        _prompt, effective = await resolve_legacy_change_inputs(session, project, loaded, shot=1)
    assert effective == [paths[3], paths[1], paths[2]]


@pytest.mark.asyncio
async def test_shot_renderer_sends_frozen_reference_bytes(tmp_path, monkeypatch):
    from app.services.plan_cinema.shots_render import regenerate_shot_image

    ref = tmp_path / "c05.png"
    ref.write_bytes(b"current appearance")
    snapshot = freeze_prompt_change_refs([ref], tmp_path / "snapshot")
    card = {"id": "S1-K1", "image_prompt": {"start": {"prompt": "NEW"}}}
    async with session_scope() as session:
        session.add(Project(id=1990, slug="renderer", topic="t", hero_mode="auto"))
        session.add(Frame(project_id=1990, number=1, uuid="renderer-frame", voiceover_text="vo", attrs={"кадры": [card]}))
    resolver = AsyncMock(return_value=SimpleNamespace(
        prompt="NEW", refs=[ref], fingerprint="v2:fingerprint", source_fingerprint="source",
    ))
    monkeypatch.setattr("app.services.plan_cinema.image_prompt_refs_v2.resolve_card_refs", resolver)
    render = AsyncMock(return_value=tmp_path / "out.png")
    monkeypatch.setattr("app.services.plan_cinema.shots_render.render_one", render)
    async with session_scope() as session:
        project = await session.get(Project, 1990)
        await regenerate_shot_image(session, project, frame_number=1, shot_id="S1-K1", reference_snapshot=snapshot)
    assert render.await_args.kwargs["refs"] == snapshot.files
    assert render.await_args.kwargs["refs"][0].read_bytes() == b"current appearance"
    assert render.await_args.kwargs["preserve_prompt"] is True
    assert render.await_args.kwargs["fingerprint"] == "v2:fingerprint"


@pytest.mark.asyncio
async def test_conflicting_refs_are_rejected_before_prompt_save(tmp_path, monkeypatch):
    from app.services.montage_board_apply import _save_shot_ai_change_prompt

    ref = tmp_path / "c05.png"
    ref.write_bytes(b"old")
    snapshot = freeze_prompt_change_refs([ref], tmp_path / "snapshot")
    ref.write_bytes(b"replacement")
    card = {"id": "S1-K1", "промт_картинки": "OLD"}
    async with session_scope() as session:
        session.add(Project(id=1989, slug="conflict", topic="t", hero_mode="auto"))
        session.add(Frame(project_id=1989, number=1, uuid="conflict-frame", voiceover_text="vo", attrs={"кадры": [card]}))
    monkeypatch.setattr(
        "app.services.montage_prompt_change_refs.resolve_shot_change_inputs",
        AsyncMock(return_value=("OLD", [ref])),
    )
    with pytest.raises(RuntimeError, match="референсы изменились"):
        await _save_shot_ai_change_prompt(
            1989, frame_number=1, shot_card_id="S1-K1", is_end=False,
            new_prompt="NEW", expected_prompt="OLD", reference_snapshot=snapshot,
        )
    async with session_scope() as session:
        frame = (await session.execute(select(Frame).where(Frame.project_id == 1989))).scalar_one()
        assert frame.attrs["кадры"][0]["промт_картинки"] == "OLD"


@pytest.mark.asyncio
async def test_save_strips_returned_derived_suffix_without_metadata_changes(tmp_path, monkeypatch):
    from app.services.montage_board_apply import _save_shot_ai_change_prompt
    from app.services.plan_cinema.prompt_blocks import prompt_suffix

    ref = tmp_path / "c05.png"
    ref.write_bytes(b"appearance")
    snapshot = freeze_prompt_change_refs([ref], tmp_path / "snapshot")
    state = {"reference_descriptions": ["Image 1 canonical c05"], "visible_characters": [{"code": "c05"}]}
    card = {"id": "S1-K1", "image_prompt": {"start": state}}
    canonical_suffix = prompt_suffix(state, card)
    state["prompt"] = "OLD BODY\n" + canonical_suffix
    derived = copy.deepcopy(state)
    derived["reference_descriptions"] = [row["description"] for row in json.loads(snapshot.manifest)]
    returned = "NEW BODY\n" + prompt_suffix(derived, card)
    async with session_scope() as session:
        session.add(Project(id=1993, slug="suffix-once", topic="t", hero_mode="auto"))
        session.add(Frame(project_id=1993, number=1, uuid="suffix-once-frame", voiceover_text="vo", attrs={"кадры": [card]}))
    monkeypatch.setattr(
        "app.services.montage_prompt_change_refs.resolve_shot_change_inputs",
        AsyncMock(return_value=(state["prompt"], [ref])),
    )
    await _save_shot_ai_change_prompt(
        1993, frame_number=1, shot_card_id="S1-K1", is_end=False,
        new_prompt=returned, expected_prompt=state["prompt"], reference_snapshot=snapshot,
    )
    async with session_scope() as session:
        frame = (await session.execute(select(Frame).where(Frame.project_id == 1993))).scalar_one()
        saved = frame.attrs["кадры"][0]["image_prompt"]["start"]
    assert saved["prompt"] == "NEW BODY\n" + canonical_suffix
    assert saved["prompt"].count("РЕФЕРЕНСЫ") == 1
    assert saved["reference_descriptions"] == state["reference_descriptions"]
    assert saved["visible_characters"] == state["visible_characters"]


@pytest.mark.asyncio
async def test_real_gpt_client_keeps_free_change_as_plain_text_with_img_pr_master(tmp_path, monkeypatch):
    from app.services.gpt_client import ApiGptClient
    from app.services.llm_batch_recovery import batch_adapter

    master = tmp_path / "img_pr_master.md"
    master.write_text("Write a quality image prompt.", encoding="utf-8")
    card = tmp_path / "db_frames.json"
    card.write_text(json.dumps({"frames": [{"uuid": "target-frame"}]}), encoding="utf-8")
    ref = tmp_path / "c05.png"
    ref.write_bytes(b"appearance")
    captured = {}

    async def fake_chat(**kwargs):
        captured.update(kwargs)
        assert batch_adapter(kwargs) is None
        return SimpleNamespace(text="NEW IMAGE PROMPT", model="gpt-6.1-sol")

    monkeypatch.setattr("app.services.gpt_client.require_gpt_api", lambda: None)
    monkeypatch.setattr("app.services.gpt_api.chat", fake_chat)
    monkeypatch.setattr("app.services.montage_ai_change.get_gpt_client", lambda: ApiGptClient())
    monkeypatch.setattr(
        "app.services.llm_override.generation_text_override",
        lambda *args, **kwargs: NodeLlmOverride("old", "stable", "text", "52pay", "Old"),
    )
    monkeypatch.setattr(
        "app.services.pay52_routes.resolve_text", lambda model: SimpleNamespace(api_model="gpt-6.1-sol"),
    )
    result = await rewrite_prompt_via_gpt(
        voiceover_text="vo", kind="image", image_prompt="CURRENT PROMPT", instruction="rain",
        rewrite_mode="free_describe", img_pr_path=master, db_card_path=card,
        reference_paths=[ref], reference_manifest="[]",
    )
    assert result == "NEW IMAGE PROMPT"
    assert captured["pack_kind"] is None
    assert captured["input_paths"] == [master, card, ref]
    assert "CURRENT PROMPT" in captured["prompt"]
    assert captured["auto_pack"] is False
