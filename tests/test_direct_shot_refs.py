"""Direct Shots refs use the complete accepted location, never BG sheets/crops."""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.services.plan_cinema import direct_shot_prompts as compiler
from app.services.plan_cinema import image_prompt_refs_v2 as resolver
from tests.test_shot_filming import REGISTRY, shot


@pytest.fixture
def world(tmp_path, monkeypatch):
    from app.services import media_route
    from app.services.plan_cinema import direct_shot_images, shots_render

    project = SimpleNamespace(id=4, data_dir=tmp_path, meta={})
    path = tmp_path / "backgrounds" / "topdown" / "full-source.png"
    path.parent.mkdir(parents=True)
    Image.new("RGB", (24, 40), "blue").save(path)
    characters = {person["id"]: {**person, "внешность": person["имя"]} for person in REGISTRY}
    for code in characters:
        folder = tmp_path / "characters"
        folder.mkdir(exist_ok=True)
        Image.new("RGB", (12, 20), "red").save(folder / f"{code}.png")
    location = {"code": "f16", "location_id": "home", "key": "accepted", "ready": True,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "path": str(path),
                "prompt": "Exactly two opposite location views", "instruction": "Use the full materialized location.",
                "layout": "two_views_9x16"}
    raw = shot()
    state = {code: {"zone": "У стола", "pose": "Стоит", "appearance": code} for code in ("c01", "c02", "c03")}
    raw.update(anchor=True, пространство={"state": state, "changes": []})
    attrs = {"кадры": [raw], "конечное_состояние": copy.deepcopy(state),
             "паспорт_локации": {"id": "home", "description": "A fixed room"}}
    card = compiler.build_card(raw, attrs, characters, location, "{{кадр_id}} {{состояние}} {{камера}} {{цель}} {{пространство}} {{персонажи}} {{фон}} {{референсы}}")
    assert card["image_prompt_v2"]["status"] == "ready", card["image_prompt_v2"]["reasons"]
    card["image_prompt_v2"].update(source_mode="shots_direct_node_v1", prompt_node="n_excel_gpt_pk_prompts")
    attrs["кадры"] = [card]
    scene = SimpleNamespace(number=1, uuid="scene1", attrs=attrs)
    monkeypatch.setattr(resolver, "_current_sources", AsyncMock(return_value=([scene], characters, {})))
    monkeypatch.setattr(direct_shot_images, "location_reference", lambda *args: copy.deepcopy(location))
    monkeypatch.setattr(resolver, "_background_artifacts", AsyncMock(side_effect=AssertionError("No BG artifacts")))
    monkeypatch.setattr(resolver, "_sheet_reference", lambda *args: (_ for _ in ()).throw(AssertionError("No BG sheets")))
    monkeypatch.setattr(resolver, "crop_sheet_panel", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("No crops")))
    monkeypatch.setattr(media_route, "image_provider_for", lambda slug: "pay52")
    monkeypatch.setattr(shots_render, "_model_settings", lambda project: {"model_slug": "offline"})
    from app.services.plan_cinema import backgrounds_render

    monkeypatch.setattr(backgrounds_render, "project_style", lambda project: ("Style", "Unique visual style.", "test"))
    return SimpleNamespace(project=project, card=card, attrs=attrs, scene=scene, location=location, characters=characters, path=path)


async def test_direct_references_attach_appearances_and_whole_location_without_bg(world):
    result = await resolver.resolve_card_refs(None, world.project, world.card)
    assert [path.name for path in result.refs] == ["full-source.png", "c01.png", "c02.png", "c03.png"]
    assert result.refs[0] == world.path
    with Image.open(result.refs[0]) as image:
        assert image.size == (24, 40)
    assert result.prompt == world.card["image_prompt_v2"]["start"]["prompt"]
    assert "Unique visual style." not in result.prompt
    assert result.fingerprint.startswith("v2:")
    assert not (Path(world.project.data_dir) / ".cache").exists()


async def test_actual_compiler_node_finalized_payload_resolves_without_losing_metadata(world):
    endpoint = world.card["image_prompt_v2"]["start"]
    assert isinstance(endpoint["shot_data"], dict)
    assert isinstance(endpoint["required_text"], list) and endpoint["required_text"]
    # Fixture uses the real pure compiler, then simulates only node publication.
    # No model/API invocation: final body retains all immutable source fragments.
    final = endpoint["prompt"] + "\nNode final framing."
    endpoint["prompt"] = final
    resolved = await resolver.resolve_card_refs(None, world.project, world.card)
    assert resolved.prompt == final
    assert all(fragment in final for fragment in endpoint["required_text"])
    assert resolved.refs[0] == world.path


@pytest.mark.parametrize("field,value", [("shot_data", []), ("required_text", {}), ("required_text", [1]), ("required_text", [""])])
async def test_invalid_optional_node_metadata_is_rejected(world, field, value):
    world.card["image_prompt_v2"]["start"][field] = value
    with pytest.raises(resolver.ImagePromptV2Error, match=field):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_final_node_prompt_must_preserve_required_source_fragments(world):
    world.card["image_prompt_v2"]["start"]["required_text"] = ["Required source staging missing from final prompt"]
    with pytest.raises(resolver.ImagePromptV2Error, match="required_text fragment"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_legacy_three_field_direct_endpoint_still_resolves(world):
    for phase in ("start", "end"):
        world.card["image_prompt_v2"][phase].pop("shot_data", None)
        world.card["image_prompt_v2"][phase].pop("required_text", None)
    result = await resolver.resolve_card_refs(None, world.project, world.card)
    assert result.prompt == world.card["image_prompt_v2"]["start"]["prompt"]


async def test_direct_end_uses_own_visible_list_and_whole_location(world):
    world.card["image_prompt_v2"]["end"]["visible_characters"] = []
    result = await resolver.resolve_card_refs(None, world.project, world.card, phase="end")
    assert result.refs == [world.path]


@pytest.mark.parametrize("change", ["shot", "passport", "location", "file", "phase_location", "root_location"])
async def test_direct_rejects_changed_sources_or_reference_bytes(world, change):
    if change == "shot":
        world.card["действие"] = "Changed event"
    elif change == "passport":
        world.attrs["паспорт_локации"]["description"] = "Changed geometry"
    elif change == "location":
        world.location["key"] = "different"
    elif change == "file":
        Image.new("RGB", (24, 40), "green").save(world.path)
    elif change == "phase_location":
        world.card["image_prompt_v2"]["start"]["location"]["sha256"] = "0" * 64
    else:
        world.card["image_prompt_v2"]["location"]["key"] = "different"
    with pytest.raises(resolver.ImagePromptV2Error):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_direct_missing_appearance_never_falls_back_to_base_or_previous_frame(world):
    (Path(world.project.data_dir) / "characters" / "c01.png").unlink()
    with pytest.raises(resolver.ImagePromptV2Error, match="missing characters"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_resolver_does_not_recompose_published_prompt_when_style_changes(world, monkeypatch):
    from app.services.plan_cinema import backgrounds_render

    first = await resolver.resolve_card_refs(None, world.project, world.card)
    monkeypatch.setattr(backgrounds_render, "project_style", lambda project: ("New", "X" * 32000, "test"))
    second = await resolver.resolve_card_refs(None, world.project, world.card)
    assert first.prompt == second.prompt == world.card["image_prompt_v2"]["start"]["prompt"]
    assert first.fingerprint == second.fingerprint


@pytest.mark.parametrize("size", [4901, 32000])
async def test_published_prompt_above_absolute_4900_refuses_for_pay52_too(world, monkeypatch, size):
    from app.services.plan_cinema import shots_render

    monkeypatch.setattr(shots_render, "_model_settings", lambda project: {"model_slug": "gpt-image-2"})
    world.card["image_prompt_v2"]["start"]["prompt"] = "X" * size
    with pytest.raises(resolver.ImagePromptV2Error, match="absolute 4900"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_exact_4900_published_prompt_is_unchanged(world):
    endpoint = world.card["image_prompt_v2"]["start"]
    prompt = "\n".join(endpoint.get("required_text", []))
    prompt += "X" * (4900 - len(prompt))
    endpoint["prompt"] = prompt
    result = await resolver.resolve_card_refs(None, world.project, world.card)
    assert len(result.prompt) == 4900
    assert result.prompt == prompt


async def test_ad_hoc_direct_compiler_contract_cannot_render(world):
    world.card["image_prompt_v2"]["source_mode"] = "shots_direct_v1"
    with pytest.raises(resolver.ImagePromptV2Error, match="через ноду Промт картинок"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_node_contract_requires_prompt_node_provenance(world):
    del world.card["image_prompt_v2"]["prompt_node"]
    with pytest.raises(resolver.ImagePromptV2Error, match="node provenance"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_direct_payload_cannot_mix_background_panels(world):
    world.card["image_prompt_v2"]["start"]["background"] = {"panel": 1}
    with pytest.raises(resolver.ImagePromptV2Error, match="no background/panel"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_direct_refs_fingerprint_includes_complete_reference_bytes(world):
    first = await resolver.resolve_card_refs(None, world.project, world.card)
    appearance = Path(world.project.data_dir) / "characters" / "c01.png"
    Image.new("RGB", (12, 20), "yellow").save(appearance)
    second = await resolver.resolve_card_refs(None, world.project, world.card)
    assert first.fingerprint != second.fingerprint
