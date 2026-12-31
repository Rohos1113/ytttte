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
    assert card["image_prompt"]["status"] == "ready", card["image_prompt"]["reasons"]
    card["image_prompt"].update(source_mode="shots_direct_node_v1", prompt_node="n_excel_gpt_pk_prompts")
    attrs["кадры"] = [card]
    scene = SimpleNamespace(number=1, uuid="scene1", attrs=attrs)
    monkeypatch.setattr(resolver, "_current_sources", AsyncMock(return_value=([scene], characters, {})))
    from app.services.plan_cinema import locations_render

    monkeypatch.setattr(locations_render, "load_locations", AsyncMock(return_value={"f16": {"location_id": "home"}}))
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
    assert result.prompt == world.card["image_prompt"]["start"]["prompt"]
    assert "Unique visual style." not in result.prompt
    assert result.fingerprint.startswith("v2:")
    assert not (Path(world.project.data_dir) / ".cache").exists()


async def test_actual_compiler_node_finalized_payload_resolves_without_losing_metadata(world):
    endpoint = world.card["image_prompt"]["start"]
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
    world.card["image_prompt"]["start"][field] = value
    with pytest.raises(resolver.ImagePromptV2Error, match=field):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_final_node_prompt_must_preserve_required_source_fragments(world):
    world.card["image_prompt"]["start"]["required_text"] = ["Required source staging missing from final prompt"]
    with pytest.raises(resolver.ImagePromptV2Error, match="required_text fragment"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_legacy_three_field_direct_endpoint_still_resolves(world):
    for phase in ("start", "end"):
        world.card["image_prompt"][phase].pop("shot_data", None)
        world.card["image_prompt"][phase].pop("required_text", None)
    result = await resolver.resolve_card_refs(None, world.project, world.card)
    assert result.prompt == world.card["image_prompt"]["start"]["prompt"]


async def test_direct_end_uses_own_visible_list_and_whole_location(world):
    world.card["image_prompt"]["end"]["visible_characters"] = []
    result = await resolver.resolve_card_refs(None, world.project, world.card, phase="end")
    assert result.refs == [world.path]


@pytest.mark.parametrize("change", ["location", "file", "phase_location", "root_location"])
async def test_direct_rejects_changed_sources_or_reference_bytes(world, change):
    if change == "location":
        world.location["key"] = "different"
    elif change == "file":
        Image.new("RGB", (24, 40), "green").save(world.path)
    elif change == "phase_location":
        world.card["image_prompt"]["start"]["location"]["sha256"] = "0" * 64
    else:
        world.card["image_prompt"]["location"]["key"] = "different"
    with pytest.raises(resolver.ImagePromptV2Error):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_changed_source_reuses_published_prompt(world):
    world.card["действие"] = "Changed event"
    result = await resolver.resolve_card_refs(None, world.project, world.card)
    assert result.prompt == world.card["image_prompt"]["start"]["prompt"]


async def test_direct_missing_appearance_never_falls_back_to_base_or_previous_frame(world):
    (Path(world.project.data_dir) / "characters" / "c01.png").unlink()
    with pytest.raises(resolver.ImagePromptV2Error, match="missing characters"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_resolver_does_not_recompose_published_prompt_when_style_changes(world, monkeypatch):
    from app.services.plan_cinema import backgrounds_render

    first = await resolver.resolve_card_refs(None, world.project, world.card)
    monkeypatch.setattr(backgrounds_render, "project_style", lambda project: ("New", "X" * 32000, "test"))
    second = await resolver.resolve_card_refs(None, world.project, world.card)
    assert first.prompt == second.prompt == world.card["image_prompt"]["start"]["prompt"]
    assert first.fingerprint == second.fingerprint


@pytest.mark.parametrize("size", [4901, 32000])
async def test_published_prompt_above_absolute_4900_refuses_for_pay52_too(world, monkeypatch, size):
    from app.services.plan_cinema import shots_render

    monkeypatch.setattr(shots_render, "_model_settings", lambda project: {"model_slug": "gpt-image-2"})
    world.card["image_prompt"]["start"]["prompt"] = "X" * size
    with pytest.raises(resolver.ImagePromptV2Error, match="absolute 4900"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_exact_4900_published_prompt_is_unchanged(world):
    endpoint = world.card["image_prompt"]["start"]
    prompt = "\n".join(endpoint.get("required_text", []))
    prompt += "X" * (4900 - len(prompt))
    endpoint["prompt"] = prompt
    result = await resolver.resolve_card_refs(None, world.project, world.card)
    assert len(result.prompt) == 4900
    assert result.prompt == prompt


@pytest.mark.parametrize("mode", ["shots_direct_v1", "shots_direct_assembled_v1", "user-supplied-new-producer"])
async def test_ready_supplied_contract_accepts_producer_metadata(world, mode):
    world.card["image_prompt"]["source_mode"] = mode
    world.card["image_prompt"].pop("prompt_node", None)
    result = await resolver.resolve_card_refs(None, world.project, world.card)
    assert result.prompt == world.card["image_prompt"]["start"]["prompt"]
    assert result.refs[0] == world.path


async def test_canonical_locations_are_used_instead_of_background_plans(world, monkeypatch):
    from app.services.plan_cinema import direct_shot_images

    def location_reference(project, attrs, locations):
        assert locations == {"f16": {"location_id": "home"}}
        return copy.deepcopy(world.location)

    monkeypatch.setattr(direct_shot_images, "location_reference", location_reference)
    result = await resolver.resolve_card_refs(None, world.project, world.card)
    assert result.refs[0] == world.path


async def test_direct_payload_cannot_mix_background_panels(world):
    world.card["image_prompt"]["start"]["background"] = {"panel": 1}
    with pytest.raises(resolver.ImagePromptV2Error, match="no background/panel"):
        await resolver.resolve_card_refs(None, world.project, world.card)


@pytest.mark.asyncio
async def test_assembled_end_attaches_ready_start_and_blocks_unready(world):
    import hashlib as _hashlib

    from app.models import Artifact, ArtifactKind
    from app.services.plan_cinema import shots_render
    from app.services.plan_cinema.assembled_prompt_node import assemble_card
    from app.services.plan_cinema.prompt_blocks import prompt_suffix
    from app.services.plan_cinema.reference_chain import build_scene_chain

    world.location["view_orientations"] = {"upper": "north", "lower": "south"}
    card = copy.deepcopy(world.card)
    card["image_prompt"]["location"]["view_orientations"] = {"upper": "north", "lower": "south"}
    for phase in ("start", "end"):
        card["image_prompt"][phase]["location"]["view_orientations"] = {"upper": "north", "lower": "south"}
    card["image_prompt"]["end"]["shot_data"]["reference_chain"] = build_scene_chain([card])[("S1-K1", "end")]
    assembled = assemble_card(card, card)
    world.scene.attrs["кадры"] = [assembled]

    start_path = shots_render.shot_path(world.project, "S1-K1")
    start_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 24), "green").save(start_path)
    start_prompt = assembled["image_prompt"]["start"]["prompt"]
    start_artifact = Artifact(
        project_id=world.project.id,
        kind=ArtifactKind.scene_image,
        uuid="start-artifact",
        path=str(start_path),
        storage_key="",
        meta={
            "shot_id": "S1-K1",
            "prompt_sha256": _hashlib.sha256(start_prompt.encode("utf-8")).hexdigest(),
            "source_fingerprint": assembled["image_prompt"]["source_fingerprint"],
            "mtime": int(start_path.stat().st_mtime),
        },
    )

    class _Result:
        def __init__(self, rows):
            self.rows = rows

        def scalars(self):
            return self

        def all(self):
            return self.rows

    class _Session:
        def __init__(self, rows):
            self.rows = rows

        async def execute(self, *args, **kwargs):
            return _Result(self.rows)

    start = await resolver.resolve_card_refs(
        _Session([]), world.project, assembled, phase="start"
    )
    assert start_path not in start.refs
    assert start.prompt == assembled["image_prompt"]["start"]["prompt"]

    end = await resolver.resolve_card_refs(
        _Session([start_artifact]), world.project, assembled, phase="end"
    )
    assert end.refs[-1] == start_path
    assert end.prompt == assembled["image_prompt"]["end"]["prompt"]
    assert end.prompt.endswith(prompt_suffix(assembled["image_prompt"]["end"], assembled))
    assert "Референс S1-K1 START прошлый кадр" in end.prompt
    assert "если не указано отдельно не меняй детали фона" in end.prompt

    with pytest.raises(resolver.ImagePromptV2Error, match="not ready"):
        await resolver.resolve_card_refs(_Session([]), world.project, assembled, phase="end")

    start_artifact.meta = {**(start_artifact.meta or {}), "prompt_sha256": "0" * 64}
    with pytest.raises(resolver.ImagePromptV2Error, match="another prompt"):
        await resolver.resolve_card_refs(_Session([start_artifact]), world.project, assembled, phase="end")


async def test_assembled_ready_prompt_reaches_image_provider_unchanged(world, monkeypatch):
    from app.services import outsee_retry
    from app.services.plan_cinema import shots_render

    contract = world.card["image_prompt"]
    contract.update(source_mode="shots_direct_assembled_v1", prompt_author="code")
    contract["image_selection"] = {"kind": "frame", "source_phase": "start"}
    contract["end"] = None
    resolved = await resolver.resolve_card_refs(None, world.project, world.card)

    async def provider(*args, **kwargs):
        assert kwargs["prompt"] == contract["start"]["prompt"]
        assert kwargs["reference_image"] == resolved.refs
        assert kwargs["preserve_prompt"] is True
        assert kwargs["gpt_rewrite"] is False
        Image.new("RGB", (24, 40), "green").save(kwargs["out_path"], format="PNG")

    mock_provider = AsyncMock(side_effect=provider)
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", mock_provider)
    monkeypatch.setattr(shots_render, "_model_settings", lambda project: {
        "model_slug": "gpt-image-2", "aspect_slug": "16:9",
        "resolution_slug": "2K", "quality_slug": "medium",
    })
    path = await shots_render.render_one(
        None, world.project, shot_id=world.card["id"], frame_number=1,
        prompt=resolved.prompt, refs=resolved.refs, record=False, preserve_prompt=True,
    )
    assert path.is_file()
    mock_provider.assert_awaited_once()


async def test_verified_semantic_shortening_resolves_with_all_refs_and_rejects_tampering(world, monkeypatch):
    from app.services.plan_cinema import nodes
    from app.services.plan_cinema.prompt_shortening import shorten_prompt

    contract = world.card["image_prompt"]
    state = contract["start"]
    body = "КАДР: " + "Повтор. " * 700 + "\n".join(state["required_text"])
    compact = "КАДР: c01, c02, c03; вся геометрия и камера сохранены."
    monkeypatch.setattr(nodes, "_ask_json", AsyncMock(side_effect=[
        {"body": compact}, {"equivalent": True, "requirements": [True] * len(state["required_text"]), "issues": []},
    ]))
    prompt, evidence = await shorten_prompt(world.project, "prompts", body, state, world.card)
    state["prompt"] = prompt
    contract["semantic_shortening"] = {"start": evidence}
    result = await resolver.resolve_card_refs(None, world.project, world.card)
    assert result.prompt == prompt
    assert [path.name for path in result.refs] == ["full-source.png", "c01.png", "c02.png", "c03.png"]
    state["prompt"] += " tampered"
    with pytest.raises(resolver.ImagePromptV2Error, match="required_text fragment"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_reaccepted_same_location_uses_current_verified_image_without_rewriting_prompt(world):
    before = copy.deepcopy(world.card)
    first = await resolver.resolve_card_refs(None, world.project, world.card)
    replacement = world.path.with_name("replacement.png")
    Image.new("RGB", (24, 40), "green").save(replacement)
    world.location.update(path=str(replacement), key="reaccepted",
                          sha256=hashlib.sha256(replacement.read_bytes()).hexdigest())
    second = await resolver.resolve_card_refs(None, world.project, world.card)
    assert second.refs[0] == replacement
    assert second.prompt == first.prompt
    assert second.fingerprint != first.fingerprint
    assert second.source_fingerprint != first.source_fingerprint
    assert world.card == before


@pytest.mark.parametrize("change", ["prompt", "instruction", "layout", "orientation", "bytes", "endpoint"])
async def test_reaccepted_location_preserves_source_and_reference_checks(world, change):
    replacement = world.path.with_name("replacement.png")
    Image.new("RGB", (24, 40), "green").save(replacement)
    world.location.update(path=str(replacement), key="reaccepted",
                          sha256=hashlib.sha256(replacement.read_bytes()).hexdigest())
    if change == "orientation":
        world.location["view_orientations"] = {"upper": "north"}
    elif change == "bytes":
        Image.new("RGB", (24, 40), "yellow").save(replacement)
    elif change == "endpoint":
        world.card["image_prompt"]["start"]["location"]["sha256"] = "0" * 64
    else:
        world.location[change] = "Changed declaration"
    with pytest.raises(resolver.ImagePromptV2Error):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_direct_refs_fingerprint_includes_complete_reference_bytes(world):
    first = await resolver.resolve_card_refs(None, world.project, world.card)
    appearance = Path(world.project.data_dir) / "characters" / "c01.png"
    Image.new("RGB", (12, 20), "yellow").save(appearance)
    second = await resolver.resolve_card_refs(None, world.project, world.card)
    assert first.fingerprint != second.fingerprint
