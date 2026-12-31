"""Items checks use the real generate_items identifiers and provider path."""
import asyncio
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import Artifact, ArtifactKind, Entity, Project, ProjectStatus
from app.orchestrator.steps import generate_items
from app.services import node_check_regen as regen
from app.services import node_sheet_check as checks
from app.web.routers.project_ops import node_check_history


async def make_project(session, descriptions=None):
    project = Project(slug=f"items-check-{uuid.uuid4().hex[:8]}", topic="t",
                      status=ProjectStatus.items_ready, meta={}, item_descriptions=descriptions or [])
    session.add(project)
    await session.flush()
    return project


def add_art(session, project, index, **meta):
    path = project.data_dir / "items" / f"predmet{index}_{uuid.uuid4().hex[:8]}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (20, 20)).save(path)
    art = Artifact(project_id=project.id, kind=ArtifactKind.item_reference, uuid=uuid.uuid4().hex,
                   path=str(path), meta={"item_index": index, "item_id": f"predmet{index}", **meta})
    session.add(art)
    return art


async def test_collect_latest_items_and_missing_without_mutating_project():
    async with session_scope() as session:
        project = await make_project(session, ["Ключ: медный", "Письмо"])
        session.add(Entity(project_id=project.id, type="item", code="p42", name="Ключ",
                           attrs={"description": "медный", "кадры": ["S1-K1", "S2-K1"]}))
        add_art(session, project, 1, prompt="old")
        latest = add_art(session, project, 1, prompt="actual generation prompt")
        add_art(session, project, 1, archived=True, prompt="archived")
        await session.commit()
        units = await checks.list_units(session, project, "items")
        assert [u.key for u in units] == ["item:predmet1", "item:predmet2"]
        assert units[0].images == [Path(latest.path)]
        assert units[0].prompt == "actual generation prompt"
        assert "p42" in units[0].card and "S2-K1" in units[0].card
        assert units[1].missing and not units[1].images
        assert project.item_descriptions == ["Ключ: медный", "Письмо"]
        assert [u.key for u in await checks.list_units(session, project, "items", ["item:predmet2"])] == ["item:predmet2"]


async def test_entity_fallback_uses_generator_sort_order_and_both_types():
    async with session_scope() as session:
        project = await make_project(session)
        session.add_all([
            Entity(project_id=project.id, type="item", code="p01", name="Второй", attrs={}, sort_key=20),
            Entity(project_id=project.id, type="prop", code="p99", name="Первый", attrs={}, sort_key=10),
        ])
        await session.flush()
        units = await checks.collect_items(session, project)
        assert "Первый" in units[0].title and "Второй" in units[1].title
        assert project.item_descriptions == []


async def test_item_regen_preserves_other_items_status_and_history(monkeypatch):
    async with session_scope() as session:
        project = await make_project(session, ["Ключ", "Письмо"])
        old = add_art(session, project, 1, prompt="original")
        add_art(session, project, 2, prompt="other")
        await session.commit()
        pid = project.id
        old_path = Path(old.path)

    async def render(project, index, prompt, **kwargs):
        assert index == 1 and prompt == "corrected" and kwargs == {"preserve_prompt": True}
        async with session_scope() as other:
            saved = await other.get(Project, pid)
            assert saved.meta["item_prompt_overrides"]["predmet1"] == "corrected"
        path = project.data_dir / "items" / "predmet1_new.png"
        Image.new("RGB", (20, 20)).save(path)
        return SimpleNamespace(file_path=path)

    monkeypatch.setattr(generate_items, "render_item", render)
    new_path = await regen.regen_unit(pid, "items", "item:predmet1", "corrected")
    assert new_path.is_file() and old_path.is_file()
    async with session_scope() as session:
        project = await session.get(Project, pid)
        assert project.status == ProjectStatus.items_ready
        units = await checks.collect_items(session, project)
        assert units[0].images == [new_path] and units[1].prompt == "other"
        history = await node_check_history(pid, "items", "item:predmet1", 300, 0, session)
        assert history["total"] == 2
        assert {i["unit_key"] for i in history["items"]} == {"item:predmet1"}


async def test_regen_failure_keeps_prompt_and_original_artifact(monkeypatch):
    async with session_scope() as session:
        project = await make_project(session, ["Ключ"])
        old = add_art(session, project, 1, prompt="original")
        await session.commit()
        pid, old_path = project.id, Path(old.path)
    render = AsyncMock(side_effect=RuntimeError("provider down"))
    monkeypatch.setattr(generate_items, "render_item", render)
    with pytest.raises(RuntimeError, match="provider down"):
        await regen.regen_unit(pid, "items", "item:predmet1", "saved correction")
    async with session_scope() as session:
        project = await session.get(Project, pid)
        assert project.meta["item_prompt_overrides"]["predmet1"] == "saved correction"
        assert len((await session.execute(select(Artifact))).scalars().all()) == 1
        assert old_path.is_file()
    with pytest.raises(RuntimeError, match="не найден"):
        await regen.regen_unit(pid, "items", "item:predmet999", "invalid")
    assert render.await_count == 1


async def test_regen_without_new_prompt_uses_unclipped_artifact_prompt(monkeypatch):
    text = "complete prompt " * 500
    async with session_scope() as session:
        project = await make_project(session, ["Ключ"])
        old = add_art(session, project, 1, prompt=text)
        await session.commit()
        pid, path = project.id, Path(old.path)
    render = AsyncMock(return_value=SimpleNamespace(file_path=path))
    monkeypatch.setattr(generate_items, "render_item", render)
    await regen.regen_unit(pid, "items", "item:predmet1", None)
    assert render.await_args.args[2] == text.strip()


def test_items_prompt_mechanics_and_identifiers():
    assert "items" in checks.SCOPES and checks.SCOPE_TITLES["items"] == "Предметы"
    prompt = checks.apply_mechanics(checks.read_agent_prompt("items"), "items")
    assert "{{MECHANICS}}" not in prompt and "item:predmet1" in prompt
    rule = checks.MECHANICS["items"][0]
    assert rule["rule"] not in checks.mechanics_block("items", {"mechanics": {rule["id"]: False}})
    for meta, path in [({"item_index": 3}, "x.png"), ({"item_id": "predmet3"}, "x.png"), ({}, "predmet3_deadbeef.png")]:
        assert checks.item_artifact_code(SimpleNamespace(meta=meta, path=path)) == "predmet3"


async def test_step_reuses_saved_correction_for_only_missing_item(monkeypatch):
    async with session_scope() as session:
        project = await make_project(session, ["Ключ", "Письмо"])
        project.status = ProjectStatus.generating_items
        project.meta = {"item_prompt_overrides": {"predmet1": "saved complete prompt"}}
        add_art(session, project, 2, prompt="keep other item")
        await session.commit()
        result_path = project.data_dir / "items" / "predmet1_new.png"
        render = AsyncMock(return_value=SimpleNamespace(file_path=result_path))
        monkeypatch.setattr(generate_items, "render_item", render)
        monkeypatch.setattr(generate_items, "_items_style_prompt", lambda project: "style")
        notified = []
        monkeypatch.setattr(checks, "notify_new_image", lambda *args: notified.append(args))
        await generate_items.run(session, project)
        assert notified == [(project.id, "items", "item:predmet1")]
        render.assert_awaited_once_with(project, 1, "saved complete prompt", preserve_prompt=True)
        assert project.status == ProjectStatus.items_ready
        artifacts = (await session.execute(select(Artifact).order_by(Artifact.id))).scalars().all()
        assert [a.meta["prompt"] for a in artifacts] == ["keep other item", "saved complete prompt"]


async def test_items_are_visible_before_first_render(monkeypatch):
    """Состав предметов должен уйти в БД до долгой генерации: UI читает его из другой сессии."""
    async with session_scope() as session:
        project = await make_project(session, [])
        await session.commit()
        project.item_descriptions = ["Клинок"]
        project.status = ProjectStatus.generating_items
        pid = project.id
        seen = []
        result_path = project.data_dir / "items" / f"predmet1_{uuid.uuid4().hex[:8]}.png"

        async def render(project, index, prompt, **kwargs):
            async with session_scope() as other:
                saved = await other.get(Project, pid)
                seen.append(list(saved.item_descriptions))
            Image.new("RGB", (20, 20)).save(result_path)
            return SimpleNamespace(file_path=result_path)

        async def prepare(_project, prompt_text):
            return prompt_text

        monkeypatch.setattr(generate_items, "render_item", render)
        monkeypatch.setattr(generate_items, "_items_style_prompt", lambda project: "")
        monkeypatch.setattr(
            "app.services.item_image_prompt.prepare_item_image_prompt", prepare
        )
        monkeypatch.setattr(checks, "notify_new_image", lambda *args: None)
        await generate_items.run(session, project)
        assert seen == [["Клинок"]]
        assert project.status == ProjectStatus.items_ready

    async with session_scope() as session:
        artifacts = (await session.execute(select(Artifact))).scalars().all()
        assert [a.kind for a in artifacts] == [ArtifactKind.item_reference]


async def test_items_generate_in_parallel_when_img_streams_gt_one(monkeypatch):
    """«Предметы» должны использовать общий IMG_MAX_STREAMS, как «Картинки»."""
    async with session_scope() as session:
        project = await make_project(session, ["один", "два", "три", "четыре"])
        project.status = ProjectStatus.generating_items
        project.meta = {
            "img_streams": 2,
            "outsee_streams": 2,
            "item_prompt_overrides": {f"predmet{i}": f"prompt {i}" for i in range(1, 5)},
        }
        await session.commit()
        active = 0
        max_active = 0
        lock = asyncio.Lock()

        async def render(proj, index, prompt, **kwargs):
            nonlocal active, max_active
            async with lock:
                active += 1
                max_active = max(max_active, active)
            try:
                await asyncio.sleep(0.15)
                path = proj.data_dir / "items" / f"predmet{index}_{uuid.uuid4().hex[:8]}.png"
                path.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (20, 20)).save(path)
                return SimpleNamespace(file_path=path)
            finally:
                async with lock:
                    active -= 1

        monkeypatch.setattr(generate_items, "render_item", render)
        monkeypatch.setattr(generate_items, "_items_style_prompt", lambda project: "")
        monkeypatch.setattr(checks, "notify_new_image", lambda *args: None)
        await generate_items.run(session, project)
        assert max_active >= 2, "две картинки должны рисоваться одновременно"
        assert project.status == ProjectStatus.items_ready

    async with session_scope() as session:
        artifacts = (await session.execute(select(Artifact))).scalars().all()
        assert sorted((a.meta or {}).get("item_index") for a in artifacts) == [1, 2, 3, 4]


async def test_render_item_uses_items_settings_and_preserves_prompt(monkeypatch, tmp_path):
    @asynccontextmanager
    async def context(**kwargs):
        yield None

    from app.services import vibecode_catalog

    monkeypatch.setattr(generate_items, "_optional_browser", context)
    monkeypatch.setattr(generate_items, "acquire_image_slot", context)
    monkeypatch.setattr(generate_items, "http_image_primary", lambda: True)
    monkeypatch.setattr(generate_items, "get_gpt_client", lambda: object())
    media = {"image_generator_id": "", "resolution_id": "", "quality_slug": "high", "aspect_slug": "4:3"}
    def settings(project, node_type):
        assert node_type == "items"
        return media

    monkeypatch.setattr(vibecode_catalog, "resolve_node_media_settings", settings)
    render = AsyncMock(return_value=SimpleNamespace(file_path=tmp_path / "result.png"))
    monkeypatch.setattr(generate_items, "generate_image_with_retries", render)
    await generate_items.render_item(SimpleNamespace(id=7, data_dir=tmp_path), 2, "exact prompt", preserve_prompt=True)
    kwargs = render.await_args.kwargs
    assert kwargs["prompt"] == "exact prompt" and kwargs["aspect_ratio"] == "4:3"
    assert kwargs["preserve_prompt"] is True and kwargs["gpt_rewrite"] is False
    assert kwargs["out_path"].name.startswith("predmet2_")
