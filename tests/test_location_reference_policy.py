"""The location producer has one coloured, opposite-perspective reference policy."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from app.services.plan_cinema import background_reference as reference
from app.services.plan_cinema import backgrounds_render


def source(tmp_path, monkeypatch):
    project = SimpleNamespace(id=4, data_dir=tmp_path, meta={})
    attrs = {"id": "f16", "location_code": "f16", "location_id": "house", "source_key": "accepted"}
    passport = {"id": "house", "description": "North: brown oak table. South: blue painted door. East: copper sink."}
    card = "One oak table, one blue door and one copper sink; empty location."
    payload = {"локации": [{"фон": "f16", "location_id": "house", "source_key": "accepted", "паспорт": passport,
                            "result": {"локация": {"промт": card}}}]}
    artifact = tmp_path / "excel_gpt_uploads/n_excel_gpt_pk_backgrounds/backgrounds-v2.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(backgrounds_render, "_background_media_settings", lambda _: {
        "model_slug": "gpt-image-2", "aspect_slug": "3:2", "resolution_slug": "2K", "quality_slug": "medium"})
    return project, attrs, passport, card


def test_normal_reference_spec_uses_only_new_coloured_opposite_view_policy(tmp_path, monkeypatch):
    project, attrs, passport, card = source(tmp_path, monkeypatch)
    spec = reference.reference_spec(project, attrs)
    assert spec["reference_contract"] == "location_opposite_views_v1"
    assert spec["layout"] == "two_views_9x16"
    assert spec["view_orientations"] == {"upper": "north", "lower": "south"}
    assert spec["media"]["aspect_slug"] == "9:16"
    prompt = spec["prompt"]
    for value in ("EXACTLY TWO", "9:16", "180", "25–35", "UPPER", "LOWER", "north", "south", "colours", "materials", "textures", card, passport["description"]):
        assert value in prompt
    for obsolete in ("TOP-DOWN", "orthographic", "MATTE CLAY", "GEOMETRY PROXY", "IGNORE ITS APPEARANCE", "STYLE block"):
        assert obsolete not in prompt
    assert spec["style"] == spec["style_block"] == ""
    assert spec["topdown_prompt_sha256"] == hashlib.sha256(prompt.encode()).hexdigest()


def test_old_contract_and_missing_contract_cannot_be_ready_even_with_matching_passport(tmp_path, monkeypatch):
    project, attrs, _, _ = source(tmp_path, monkeypatch)
    spec = reference.reference_spec(project, attrs)
    spec["path"].parent.mkdir(parents=True)
    Image.new("RGB", (36, 64), "brown").save(spec["path"])
    record = {key: value for key, value in spec.items() if key not in {"path", "manifest"}}
    record["image_sha256"] = hashlib.sha256(spec["path"].read_bytes()).hexdigest()
    project.meta["published_location_references"] = {"f16": {"manifest": str(spec["manifest"]), "path": str(spec["path"])}}
    record["prompt"] = "Generate one TOP-DOWN orthographic neutral matte clay geometry proxy."
    record["topdown_prompt_sha256"] = hashlib.sha256(record["prompt"].encode()).hexdigest()
    for contract in ("untextured_geometry_v1", "location_views_2x2", None, "location_opposite_views_v1"):
        record["reference_contract"] = contract
        spec["manifest"].write_text(json.dumps(record), encoding="utf-8")
        with pytest.raises(ValueError, match="контракт|образец|промпт"):
            reference._published_reference(project, spec)
    spec["topdown_prompt_sha256"] = record["topdown_prompt_sha256"]
    with pytest.raises(ValueError, match="устарел"):
        reference.verified_manifest(spec, spec["manifest"])


def test_single_view_uses_whole_reference_without_style_or_appearance_override(monkeypatch):
    from app.services.plan_cinema import locations_render, render_appearance

    def forbidden(*args, **kwargs):
        raise AssertionError("Independent appearance/style is forbidden")

    project = SimpleNamespace(meta={})
    info = {"ready": True, "location_code": "f16", "layout": "two_views_9x16", "path": "whole.png"}
    monkeypatch.setattr(locations_render, "location_spec", lambda *args: {})
    monkeypatch.setattr(reference, "reference_info", lambda *args, **kwargs: info)
    monkeypatch.setattr(backgrounds_render, "project_style", forbidden)
    monkeypatch.setattr(render_appearance, "background_appearance_block", forbidden)
    value = reference.single_view_prompt(project, {"виды": [{"id": "v1", "промт": "Camera north, wide view."}]}, "v1")
    assert value["layout_reference"] is info and value["panel"] == {}
    assert value["style"] == "" and "Camera north, wide view." in value["prompt"]
    assert "STYLE" not in value["prompt"]


def test_location_prompt_rejects_oversize_passport_without_truncation():
    from app.services.plan_cinema.location_reference_policy import build_location_prompt

    with pytest.raises(ValueError, match="4900; ничего не обрезано"):
        build_location_prompt({"description": "X" * 5000}, "One accepted location.")


def test_shared_policy_preserves_whole_image_and_real_appearance_without_global_style():
    from app.services.plan_cinema.location_reference_policy import (
        DEFAULT_VIEW_ORIENTATIONS,
        LOCATION_REFERENCE_CONTRACT,
        LOCATION_REFERENCE_INSTRUCTION,
        LOCATION_REFERENCE_LAYOUT,
        build_location_prompt,
    )

    assert LOCATION_REFERENCE_CONTRACT == "location_opposite_views_v1"
    assert LOCATION_REFERENCE_LAYOUT == "two_views_9x16"
    assert DEFAULT_VIEW_ORIENTATIONS == {"upper": "north", "lower": "south"}
    instruction = LOCATION_REFERENCE_INSTRUCTION.lower()
    assert "whole" in instruction and "crop" in instruction and "colours" in instruction and "materials" in instruction
    assert "placeholder" not in instruction and "geometry only" not in instruction
    prompt = build_location_prompt({"id": "x", "description": "Red brick walls with blue wooden door."}, "One door, two windows.")
    assert "Red brick walls with blue wooden door." in prompt and "One door, two windows." in prompt
    assert "global style" in prompt.lower()
