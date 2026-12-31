"""Location library selection preserves accepted geometry and card precedence."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import prompt_library
from app.services.plan_cinema.location_passports import load_passports
from app.services.plan_cinema.locations_render import location_spec


@pytest.fixture
def location(tmp_path):
    passport = {"id": "coffee_shop", "revision": 1,
                "description": "Cream walls; green counter along the east wall."}
    payload = {"source_key": "accepted-coffee", "plan": {"locations": {"coffee_shop": passport}}}
    (tmp_path / "spatial-layout-v1.json").write_text(json.dumps(payload), encoding="utf-8")
    project = SimpleNamespace(data_dir=tmp_path, topic="test", prompt_overrides={}, meta={
        "canvas_graph": {"nodes": [
            {"id": "actual_locations", "type": "locations", "data": {}},
            {"id": "n_backgrounds", "type": "backgrounds", "data": {}},
        ]},
    })
    attrs = next(iter(load_passports(project).values()))
    return project, attrs


def spec_for(location):
    project, attrs = location
    return location_spec(project, attrs, media={"aspect_slug": "9_16"})


@pytest.mark.parametrize("slots", [
    {}, {"n_backgrounds": {"style": "wrong"}},
    {"n_locations": {"style": "ghost"}},
    {"actual_locations": {"main": "wrong"}},
    {"actual_locations": {"style": "  "}},
])
def test_no_explicit_location_selection_preserves_default(location, monkeypatch, slots):
    baseline = spec_for(location)
    location[0].meta["prompt_slot_variants"] = slots
    location[0].prompt_overrides = {"excel_gpt": "wrong-global"}
    read = Mock(side_effect=AssertionError("Unselected prompts must not be resolved"))
    monkeypatch.setattr(prompt_library, "read_resolved_project_prompt", read)
    assert spec_for(location) == baseline
    read.assert_not_called()


@pytest.mark.parametrize("template", ["Warm painted colours.", "BEGIN\n{{LOCATION_PROMPT}}\nWarm colours."])
def test_explicit_selection_composes_full_base_and_changes_fingerprint(location, monkeypatch, template):
    baseline = spec_for(location)
    project, _attrs = location
    project.meta["prompt_slot_variants"] = {"actual_locations": {"style": "chosen"},
                                           "n_backgrounds": {"style": "wrong"}}
    read = Mock(return_value=("chosen", project.data_dir / "chosen.md", template, "slot"))
    monkeypatch.setattr(prompt_library, "read_resolved_project_prompt", read)
    result = spec_for(location)
    read.assert_called_once_with(project, "excel_gpt", node_key="actual_locations", slot_id="style")
    expected = (template.replace("{{LOCATION_PROMPT}}", baseline["prompt"])
                if "{{LOCATION_PROMPT}}" in template else baseline["prompt"] + "\n\n" + template)
    assert result["prompt"] == expected
    assert result["passport"] == baseline["passport"]
    assert result["view_orientations"] == baseline["view_orientations"]
    assert result["fingerprint"] != baseline["fingerprint"]
    assert result["topdown_prompt_sha256"] != baseline["topdown_prompt_sha256"]


def test_cleared_config_selection_does_not_revive_legacy_binding(location, monkeypatch):
    baseline = spec_for(location)
    project, _attrs = location
    project.meta["canvas_graph"]["nodes"][0]["data"]["config"] = {"promptSlots": {}}
    project.meta["prompt_slot_variants"] = {"actual_locations": {"style": "old"}}
    monkeypatch.setattr(prompt_library, "read_resolved_project_prompt", Mock(side_effect=AssertionError))
    assert spec_for(location) == baseline


def test_card_replacement_prevails_over_library_even_if_binding_is_broken(location, monkeypatch):
    baseline = spec_for(location)
    project, attrs = location
    project.meta["prompt_slot_variants"] = {"actual_locations": {"style": "missing"}}
    attrs["_location_override"] = {"prompt": baseline["prompt"] + "\nPer-card finish."}
    read = Mock(side_effect=FileNotFoundError("missing selection"))
    monkeypatch.setattr(prompt_library, "read_resolved_project_prompt", read)
    assert spec_for(location)["prompt"] == attrs["_location_override"]["prompt"]
    read.assert_not_called()


def test_local_card_full_prompt_prevails_over_library(location, monkeypatch):
    baseline = spec_for(location)
    project, attrs = location
    project.meta["prompt_slot_variants"] = {"actual_locations": {"style": "missing"}}
    attrs.pop("_spatial_passport")
    attrs.update(_location_local=True, промт=baseline["prompt"] + "\nLocal card finish.")
    read = Mock(side_effect=FileNotFoundError("missing selection"))
    monkeypatch.setattr(prompt_library, "read_resolved_project_prompt", read)
    assert spec_for(location)["prompt"] == attrs["промт"]
    read.assert_not_called()


def test_real_library_resolution_preserves_location_placeholder(location, monkeypatch):
    project, _attrs = location
    baseline = spec_for(location)
    project.meta["prompt_slot_variants"] = {"actual_locations": {"style": "chosen"}}
    monkeypatch.setattr(prompt_library, "prompt_exists", lambda step, name: name == "chosen")
    monkeypatch.setattr(prompt_library, "resolve_excel_gpt_prompt_path", lambda *a, **kw: project.data_dir / "chosen.md")
    monkeypatch.setattr(prompt_library, "read_prompt", lambda *a, **kw: "{{LOCATION_PROMPT}}\nPainted colours.")
    assert spec_for(location)["prompt"] == baseline["prompt"] + "\nPainted colours."


@pytest.mark.parametrize("source", ["preferred", "global", "override", "default", "fallback"])
def test_missing_selected_variant_never_consumes_resolver_fallback(location, monkeypatch, source):
    project, _attrs = location
    project.meta["prompt_slot_variants"] = {"actual_locations": {"style": "missing"}}
    monkeypatch.setattr(prompt_library, "read_resolved_project_prompt",
                        Mock(return_value=("wrong", project.data_dir / "wrong.md", "Wrong instructions", source)))
    with pytest.raises(ValueError, match="не найден"):
        spec_for(location)
