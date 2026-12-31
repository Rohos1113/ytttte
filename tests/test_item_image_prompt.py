"""Regression coverage: real item runner and semantic style assembly, no providers."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models import Project, ProjectStatus
from app.orchestrator.steps import generate_items as items
from app.services import item_image_prompt as prompts


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    import socket

    original_connect = socket.socket.connect

    def denied(sock, address):
        # Windows asyncio creates its wakeup socket pair over loopback.
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
            return original_connect(sock, address)
        raise AssertionError("external network is forbidden in item regression tests")

    monkeypatch.setattr(socket.socket, "connect", denied)


def project():
    return Project(id=6, slug="item-regression", status=ProjectStatus.generating_items,
                   item_descriptions=["worn iron sword"], meta={"video_style_prompts": {
                       "general": {"step": "excel_gpt", "name": "warhamer"}}})


@pytest.mark.asyncio
async def test_selected_style_reaches_semantic_request(monkeypatch):
    monkeypatch.setattr(prompts.prompt_library, "read_prompt",
                        lambda step, name: "STYLE: grimdark hyperrealism")
    client = SimpleNamespace(ask_fresh=AsyncMock(return_value="A worn iron sword, grimdark hyperrealism."))
    monkeypatch.setattr(prompts, "get_gpt_client", lambda: client)
    result = await prompts.prepare_item_image_prompt(project(), "Describe one sword")
    request = client.ask_fresh.call_args.args[0]
    assert "STYLE: grimdark hyperrealism" in request
    assert "neutral background" in request
    assert result == "A worn iron sword, grimdark hyperrealism."


def test_index_falls_back_to_executable_master(monkeypatch):
    calls = []
    def read(step, name):
        calls.append((step, name))
        return "Create one isolated item reference."
    monkeypatch.setattr(prompts.prompt_library, "read_prompt", read)
    assert prompts.validate_item_master("# Индекс переработанных промтов\nvisual_style -> pixel") == "Create one isolated item reference."
    assert calls == [("items", "default")]


@pytest.mark.asyncio
async def test_saved_index_cannot_reach_image_provider():
    with pytest.raises(ValueError, match="индекс"):
        await items.render_item(project(), 1, "# Индекс переработанных промтов", preserve_prompt=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [False, True])
async def test_runner_sends_prepared_prompt_and_preserves_explicit_override(monkeypatch, tmp_path, override):
    p = project()
    if override:
        p.meta = {**p.meta, "item_prompt_overrides": {"predmet1": "My explicit watercolor sword"}}
    monkeypatch.setattr(Project, "data_dir", property(lambda self: tmp_path))
    monkeypatch.setattr(items, "_resolve_item_descriptions", AsyncMock(return_value=p.item_descriptions))
    monkeypatch.setattr(items, "_existing_item_indices", AsyncMock(return_value=set()))
    monkeypatch.setattr(items, "_publish_item_aliases", AsyncMock(return_value=0))
    monkeypatch.setattr(items, "_items_style_prompt", lambda project: "Write a final image prompt")
    prepare = AsyncMock(return_value="A grimdark sword on neutral background")
    monkeypatch.setattr(prompts, "prepare_item_image_prompt", prepare)
    draw = AsyncMock(return_value=SimpleNamespace(file_path=str(tmp_path / "sword.png")))
    monkeypatch.setattr(items, "render_item", draw)
    monkeypatch.setattr("app.services.node_sheet_check.notify_new_image", lambda *args: None)
    saved = []
    session = SimpleNamespace(
        flush=AsyncMock(), add=saved.append, commit=AsyncMock(), refresh=AsyncMock()
    )
    await items.run(session, p)
    expected = "My explicit watercolor sword" if override else "A grimdark sword on neutral background"
    assert draw.call_args.args[2] == expected
    assert draw.call_args.kwargs["preserve_prompt"] is True
    assert saved[0].meta["prompt"] == expected
    assert prepare.await_count == (0 if override else 1)
    assert p.status == ProjectStatus.items_ready


@pytest.mark.asyncio
async def test_bare_codes_trigger_real_extraction_path(monkeypatch):
    p = project()
    p.item_descriptions = ["p01", "p02"]
    entities = [SimpleNamespace(code=code, name=code, attrs={}) for code in p.item_descriptions]
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: entities))))
    monkeypatch.setattr(items, "_existing_item_indices", AsyncMock(return_value=set()))
    monkeypatch.setattr(items, "_pk_scene_cards", AsyncMock(return_value=[]))
    extract = AsyncMock(return_value={"iron sword": {"description": "rusted", "frames": ["S1-K1", "S1-K2"]}})
    monkeypatch.setattr(items, "_extract_props_from_frames", extract)
    write = AsyncMock(return_value=["iron sword — rusted"])
    monkeypatch.setattr(items, "_write_props", write)
    assert await items._resolve_item_descriptions(session, p) == ["iron sword — rusted"]
    extract.assert_awaited_once()
    assert write.call_args.args[2]["iron sword"]["description"] == "rusted"


@pytest.mark.asyncio
async def test_failed_code_recovery_stops_before_images(monkeypatch):
    p = project()
    p.item_descriptions = ["p01"]
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: []))))
    monkeypatch.setattr(items, "_existing_item_indices", AsyncMock(return_value=set()))
    monkeypatch.setattr(items, "_pk_scene_cards", AsyncMock(return_value=[]))
    monkeypatch.setattr(items, "_extract_props_from_frames", AsyncMock(return_value={}))
    with pytest.raises(ValueError, match="характеристики"):
        await items._resolve_item_descriptions(session, p)
    assert p.item_descriptions == ["p01"]


@pytest.mark.asyncio
async def test_existing_reference_prevents_code_reordering(monkeypatch):
    p = project()
    p.item_descriptions = ["p01"]
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: []))))
    monkeypatch.setattr(items, "_existing_item_indices", AsyncMock(return_value={1}))
    extract = AsyncMock()
    monkeypatch.setattr(items, "_extract_props_from_frames", extract)
    with pytest.raises(ValueError, match="predmetN"):
        await items._resolve_item_descriptions(session, p)
    extract.assert_not_awaited()
    assert p.item_descriptions == ["p01"]
