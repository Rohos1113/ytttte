"""Direct image preparation uses the same passport registry as Locations."""
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import (
    apply,
    background_reference,
    direct_prompt_node,
    direct_shot_images,
    nodes,
)
from tests.test_direct_shot_prompts import data
from tests.test_plan_cinema_prompts_v2 import TEMPLATE


@pytest.fixture
def passport_only(monkeypatch, tmp_path):
    _, attrs, characters, reference = data()
    location_id = attrs["паспорт_локации"]["id"]
    code = "loc_" + hashlib.sha256(location_id.encode()).hexdigest()[:24]
    (tmp_path / "spatial-layout-v1.json").write_text(json.dumps({
        "source_key": "source", "plan": {"locations": {
            location_id: {"id": location_id, "description": "A complete physical location"}
        }}
    }), encoding="utf-8")
    project = SimpleNamespace(id=5, data_dir=tmp_path, meta={})
    frame = SimpleNamespace(id=1, uuid="scene", number=1, attrs=attrs, image_prompt="old")
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[frame]))
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={}))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value=characters))
    monkeypatch.setattr(apply, "write_scene_attrs", AsyncMock())
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "report.json"))
    monkeypatch.setattr(background_reference, "reference_info", Mock(return_value={**reference, "location_code": code}))
    monkeypatch.setattr(nodes, "_read_master", Mock(return_value=TEMPLATE))
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    return project, frame, characters, code, session


async def test_prepare_shot_uses_passport_without_background_entities(passport_only):
    project, frame, _, code, session = passport_only
    card = await direct_shot_images.prepare_shot(session, project, frame, "S1-K1")
    assert card["image_prompt"]["status"] == "ready"
    assert background_reference.reference_info.call_args.args[1]["location_code"] == code
    apply.write_scene_attrs.assert_awaited_once()


async def test_direct_node_initial_and_fresh_lookup_use_passport(passport_only, monkeypatch):
    project, frame, _, code, session = passport_only
    state = {"prompt": "source", "visible_characters": [], "required_text": []}
    selected = [{"id": "S1-K1", "съемка": {"точность": "одна картинка"},
                 "image_prompt": {"source_fingerprint": "fresh", "start": state, "end": None}}]
    monkeypatch.setattr(direct_prompt_node, "compile_cards", Mock(return_value=([], selected)))
    monkeypatch.setattr(direct_prompt_node, "source_fingerprint", Mock(return_value="fresh"))
    monkeypatch.setattr(nodes, "_ask_json", AsyncMock(return_value={"кадры": [{"id": "S1-K1", "промт_картинки": "body"}]}))
    monkeypatch.delenv("PLAN_CINEMA_SCENES", raising=False)
    monkeypatch.delenv("PLAN_CINEMA_SHOT_IDS", raising=False)
    result = await direct_prompt_node.run_prompts(session, project, node_key="n_excel_gpt_pk_prompts_v2")
    assert "1 шотов" in result.reply_text
    assert background_reference.reference_info.call_count == 2
    assert all(call.args[1]["location_code"] == code for call in background_reference.reference_info.call_args_list)
    apply.write_scene_attrs.assert_awaited_once()


def test_root_fon_code_by_location_id_resolves_card(monkeypatch):
    sources = {
        "loc_temple": {
            "id": "loc_temple", "location_code": "loc_temple",
            "location_id": "temple_square", "archived": False,
        },
    }
    attrs = {"паспорт_локации": {"id": "temple_square"}, "фон": "loc_old"}
    card = {"id": "S1-K1", "фон_код": "temple_square"}
    reference_info = Mock(return_value={
        "ready": True, "location_code": "loc_temple", "key": "k",
        "sha256": "s", "path": "p", "manifest": "m",
    })
    monkeypatch.setattr(background_reference, "reference_info", reference_info)
    value = direct_shot_images.location_reference(
        SimpleNamespace(id=7), attrs, sources, card,
    )
    sent = reference_info.call_args.args[1]
    assert sent["id"] == "loc_temple"
    assert sent["location_code"] == "loc_temple"
    assert value["location_code"] == "loc_temple"


@pytest.mark.parametrize("sources", [{}, {"a": {"location_id": "same"}, "b": {"location_id": "same"}}])
def test_missing_or_ambiguous_location_still_refused(sources):
    with pytest.raises(ValueError, match="единственный"):
        direct_shot_images.location_reference(SimpleNamespace(), {"паспорт_локации": {"id": "same"}}, sources)
