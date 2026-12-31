"""Spatial passports retain complete descriptions without duplicating provider input."""
import json
from types import SimpleNamespace

import pytest

from app.services.plan_cinema.location_passports import load_passports
from app.services.plan_cinema.location_reference_policy import build_location_prompt
from app.services.plan_cinema.locations_render import location_spec, prompt_char_limit


def test_full_spatial_description_fits_budget_once(tmp_path):
    # Same shape and budget failure as the accepted coffee-shop passport: a
    # complete description fits once, while repeating it exceeds 4900 characters.
    description = ("Кофейня: кремовые стены, дубовый пол, зелёная стойка вдоль восточной стены. " * 27).strip()
    passport = {"id": "coffee_shop", "revision": 1, "description": description}
    payload = {"source_key": "accepted-coffee", "plan": {"locations": {"coffee_shop": passport}}}
    (tmp_path / "spatial-layout-v1.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    project = SimpleNamespace(data_dir=tmp_path, meta={})
    with pytest.raises(ValueError, match="4900"):
        build_location_prompt(passport, description)

    attrs = next(iter(load_passports(project).values()))
    spec = location_spec(project, attrs, media={"aspect_slug": "9_16"})

    assert len(spec["prompt"]) <= min(4900, prompt_char_limit())
    assert spec["prompt"].count(description) == 1
    assert spec["passport"] == passport
    assert spec["canonical_en_card"] == description
    assert spec["trimmed"] is False
    assert spec["layout"] == "two_views_9x16"
    assert spec["view_orientations"] == {"upper": "north", "lower": "south"}
