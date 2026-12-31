"""A finished two-view location is authoritative for its actual appearance."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services.plan_cinema import background_reference as reference
from app.services.plan_cinema import backgrounds_render as render


def test_background_uses_whole_finished_location_without_style_override(monkeypatch):
    source = {"ready": True, "layout": "two_views_9x16", "path": "complete-location.png",
              "sha256": "accepted", "instruction": "Preserve the complete location's real colours and materials."}
    monkeypatch.setattr(reference, "reference_info", lambda *_: dict(source))
    forbidden_style = Mock(side_effect=AssertionError("A finished location must not get a separate appearance/style override"))
    monkeypatch.setattr(render, "project_style", forbidden_style)
    attrs = {"id": "f16", "location_code": "f16", "background_sheet_version": 1,
             "промт": "Four camera views of the SAME accepted set.", "описание": "OLD appearance replacement"}
    result = render.build_background_prompt(SimpleNamespace(id=4, meta={}), attrs)
    assert result["layout_reference"]["path"] == "complete-location.png"
    assert result["prompt"].count(source["instruction"]) == 1
    assert "OLD appearance replacement" not in result["prompt"]
    assert result["style"] == "" and result["preserve_prompt"] is True
    forbidden_style.assert_not_called()


def test_background_rejects_old_location_layout_before_crop_or_generation(monkeypatch):
    monkeypatch.setattr(reference, "reference_info", lambda *_: {"ready": True, "layout": "2x2", "path": "old-sheet.png"})
    monkeypatch.setattr(render, "project_style", Mock(side_effect=AssertionError("legacy branch must not run")))
    with pytest.raises(ValueError, match="локац|формат"):
        render.build_background_prompt(SimpleNamespace(id=4, meta={}),
                                       {"id": "f16", "background_sheet_version": 1, "промт": "accepted views"})
