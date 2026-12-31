"""Image nodes must stay on image models even when the canvas saves raw model fields."""
from __future__ import annotations

from app.services.node_edit import sanitize_media_node_models
from app.services.project_meta import _accepted_canvas_graph


def _image_node(node_id: str, top: str | None, cfg: str | None, *, pinned: bool = False) -> dict:
    data: dict = {"label": "Локации со светом"}
    if top is not None:
        data["modelId"] = top
    if pinned:
        data["modelPinned"] = True
    if cfg is not None:
        data["config"] = {"modelId": cfg}
    return {"id": node_id, "type": "locations_light", "data": data}


def test_llm_model_on_image_node_is_replaced_by_valid_config_model() -> None:
    nodes = [_image_node("n_locations_light", "claude-haiku-5-5", "gpt-image-2", pinned=True)]

    assert sanitize_media_node_models(nodes) == 1

    data = nodes[0]["data"]
    assert data["modelId"] == "gpt-image-2"
    assert data["config"]["modelId"] == "gpt-image-2"
    assert "modelPinned" not in data


def test_valid_canvas_image_choice_is_synced_into_execution_config() -> None:
    nodes = [_image_node("n_locations_light", "nano-banana-2", "gpt-image-2", pinned=True)]

    assert sanitize_media_node_models(nodes) == 1

    # config.modelId is what the image runner reads first; selecting on the
    # canvas must actually change the generator.
    assert nodes[0]["data"]["modelId"] == "nano-banana-2"
    assert nodes[0]["data"]["config"]["modelId"] == "nano-banana-2"
    assert nodes[0]["data"]["modelPinned"] is True


def test_text_node_is_not_touched_by_media_guard() -> None:
    nodes = [
        {
            "id": "n_excel_gpt_pk_light",
            "type": "excel_gpt",
            "data": {"modelId": "claude-haiku-5-5", "config": {"modelId": "claude-haiku-5-5"}},
        }
    ]

    assert sanitize_media_node_models(nodes) == 0

    assert nodes[0]["data"]["modelId"] == "claude-haiku-5-5"


def test_canvas_meta_patch_repairs_the_bad_model_before_storage() -> None:
    graph = {"nodes": [_image_node("n_locations_light", "claude-haiku-5-5", "gpt-image-2", pinned=True)]}

    stored = _accepted_canvas_graph(graph)

    assert stored["nodes"][0]["data"]["modelId"] == "gpt-image-2"
    assert "modelPinned" not in stored["nodes"][0]["data"]
