"""Location identity and whole-image refs remain; textual passport is not frame prose."""
from __future__ import annotations

from app.services.plan_cinema import direct_prompt_node as node
from app.services.plan_cinema import direct_shot_prompts as compiler
from tests.test_direct_shot_prompts import TEMPLATE, data


def test_final_basis_omits_passport_and_instruction_but_keeps_location_image_for_each_phase():
    shot, attrs, characters, location = data()
    description = "ПАСПОРТ_НЕ_ПЕРЕНОСИТЬ: ровно одна дверь слева от двух окон."
    instruction = "ИНСТРУКЦИЯ_НЕ_ПЕРЕНОСИТЬ: деревянные стены тёмно-коричневые; рамы белые."
    attrs["паспорт_локации"]["description"] = description
    location["instruction"] = instruction
    value = compiler.build_card(shot, attrs, characters, location, TEMPLATE, metadata_only=True)["image_prompt_v2"]
    assert value["status"] == "ready", value["reasons"]
    for phase in ("start", "end"):
        state = value[phase]
        basis = node._prompt_basis(state, "frame")
        assert description not in basis and instruction not in basis
        assert state["shot_data"]["геометрия_локации"] == ""
        assert not any("КОНТЕКСТ ЛОКАЦИИ" in text for text in state["required_text"])
        final = node.finalize(basis, state, {}, "FORBIDDEN_STYLE")
        assert description not in final and instruction not in final
        assert "Image 1" in final and state["location"] == location
        assert "FORBIDDEN_STYLE" not in final and len(final) <= 4900


def test_passport_description_is_not_required_and_never_consumes_final_budget():
    shot, attrs, characters, location = data()
    attrs["паспорт_локации"]["description"] = "G" * 5000
    value = compiler.build_card(shot, attrs, characters, location, TEMPLATE, metadata_only=True)["image_prompt_v2"]
    assert value["status"] == "ready", value["reasons"]
    state = value["start"]
    assert attrs["паспорт_локации"]["description"] not in node._prompt_basis(state, "frame")
    assert len(node.finalize(node._prompt_basis(state, "frame"), state, {}, "")) <= 4900
    attrs["паспорт_локации"].pop("description")
    assert compiler.build_card(shot, attrs, characters, location, TEMPLATE, metadata_only=True)["image_prompt_v2"]["status"] == "ready"
