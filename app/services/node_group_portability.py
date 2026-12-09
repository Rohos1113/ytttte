"""Export calibrated prompt sources without opening a database or copying results.

The caller supplies an already loaded Project and prompt-store cache. Assets hold
raw templates: topic, cast and generated output must never be baked into a preset.
"""
from __future__ import annotations

import copy
import hashlib
from typing import Any

from app.services import prompt_library
from app.services.node_config import prompt_slots_for_node

# User configuration only. Do not copy job/results/history/paths or execution state.
CONFIG_META_KEYS = (
    "source_mode", "plan_cinema_scene_place_aliases", "img_streams",
    "outsee_streams", "ai_control",
)
GENERIC_PROMPT_STEPS = {"hero": "hero", "items": "items", "music": "music"}
# These read their own source in code; a similarly named group template is inactive.
CODE_PROMPT_KINDS = frozenset({"camera", "prompts_v2", "report", "style"})
GROUP_DEPENDENCIES = {
    "locations": (("locations_map", "locations_map_ru"),),
    "logic": (("logic_review", "scene_logic_review_ru"),),
    "shots": (("vo_partition", "plan_vo_partition"), ("vo_shots", "scenes_to_frames_plan_vo")),
}


def _asset(step: str, name: str, text: str) -> dict[str, str]:
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"Empty portable prompt: {step}/{name}")
    return {"step": step, "name": name, "text": text,
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def _custom(project: Any, meta: dict, node_id: str) -> dict[str, str]:
    out: dict[str, str] = {}
    raw = (meta.get("custom_prompts") or {}).get(node_id)
    if isinstance(raw, str) and raw.strip():
        out["main"] = raw
    elif isinstance(raw, dict):
        out.update({str(k): v for k, v in raw.items() if isinstance(v, str) and v.strip()})
    raw = (getattr(project, "gpt_text_overrides", None) or {}).get(node_id)
    if isinstance(raw, str) and raw.strip():
        out["main"] = raw
    return out


def _group_text(project: Any, node_id: str, name: str, *, selected: bool) -> str:
    # An imported asset is authoritative even if the old fallback file no longer
    # exists. Without an asset the runtime's unselected fallback bypasses DB.
    imported = prompt_library._portable_node_prompt(project, node_id, "excel_gpt", name)
    if imported is not None:
        return imported
    if selected:
        try:
            return prompt_library.read_prompt("excel_gpt", name, group_id="plan_cinema",
                                              project=project, node_key=node_id)
        except FileNotFoundError:
            # Same explicit group-file fallback as resolve_group_prompt.
            pass
    clean = name[:-3] if name.endswith(".md") else name
    if not prompt_library.is_valid_prompt_name(clean):
        raise ValueError(f"Invalid portable group prompt name: {name!r}")
    path = prompt_library.node_group_prompts_dir("plan_cinema") / f"{clean}.md"
    return path.read_text(encoding="utf-8")


def portable_group_payload(project: Any, raw: dict[str, Any]) -> dict[str, Any]:
    """Return a detached JSON payload with exact active prompts and safe settings.

    No DB initialization, network call, cache refresh or source write occurs here.
    The caller is responsible for filling the runtime prompt cache before export.
    """
    from app.services.plan_cinema.nodes import plan_cinema_node_spec
    from app.services.tenant import current_tenant, tenant_scope

    result = copy.deepcopy(raw)
    meta = getattr(project, "meta", None) or {}
    graph = {str(n.get("id")): n for n in (meta.get("canvas_graph") or {}).get("nodes", [])}
    config = {k: copy.deepcopy(meta[k]) for k in CONFIG_META_KEYS if k in meta}
    # Location editor overrides are user prompts; exclude cached files/results
    # if another producer has attached bookkeeping to the same record.
    cards = meta.get("location_card_overrides")
    if isinstance(cards, dict):
        config["location_card_overrides"] = {
            key: {"prompt": value["prompt"]}
            for key, value in cards.items()
            if isinstance(value, dict) and isinstance(value.get("prompt"), str)
        }
    checks = meta.get("node_checks") or {}
    settings = {scope: {"settings": copy.deepcopy(value["settings"])}
                for scope, value in checks.items()
                if isinstance(value, dict) and isinstance(value.get("settings"), dict)}
    if settings:
        config["node_checks"] = settings
    result["project_meta"] = config
    total = 0
    for node in result.get("nodes", []):
        nid = str(node.get("preferred_id") or node.get("local_key") or "")
        source = graph.get(nid, {})
        typ = str(source.get("type") or node.get("node_type") or "")
        slots = prompt_slots_for_node(meta, nid)
        custom = _custom(project, meta, nid)
        node["prompt_texts"] = custom
        assets: list[dict[str, str]] = []
        spec = plan_cinema_node_spec(nid)
        tenant = getattr(project, "tenant_id", None)
        with tenant_scope(str(tenant) if tenant else current_tenant()):
            if spec and spec.kind not in CODE_PROMPT_KINDS and spec.prompt_variant:
                wanted = {"main": slots.get("main") or spec.prompt_variant}
                wanted.update({slot: name for slot, name in slots.items() if slot != "main"})
                for slot, fallback in GROUP_DEPENDENCIES.get(spec.kind, ()):
                    wanted.setdefault(slot, fallback)
                for slot, name in wanted.items():
                    if slot in custom:
                        continue
                    text = _group_text(project, nid, name, selected=bool(slots.get(slot)))
                    assets.append(_asset("excel_gpt", name, text))
                    slots[slot] = name
            elif typ in GENERIC_PROMPT_STEPS:
                step = GENERIC_PROMPT_STEPS[typ]
                name, _ = prompt_library.resolve_project_prompt_with_source(
                    getattr(project, "prompt_overrides", None) or {}, step, meta=meta, node_key=nid)
                if "main" not in custom:
                    # Resolve exactly what this project currently reads (DB cache before file),
                    # then pin that name so another machine's global active variant cannot win.
                    text = prompt_library.read_prompt(step, name, project=project, node_key=nid)
                    assets.append(_asset(step, name, text))
                    slots["main"] = name
                if typ == "hero":
                    style_name, _ = prompt_library.resolve_project_prompt_with_source(
                        getattr(project, "prompt_overrides", None) or {}, "hero_style", meta=meta,
                        node_key=nid, slot_id="style")
                    if style_name and "style" not in custom:
                        text = prompt_library.read_prompt("hero_style", style_name, project=project, node_key=nid)
                        assets.append(_asset("hero_style", style_name, text))
                        slots["style"] = style_name
        node["prompt_assets"] = list({(a["step"], a["name"]): a for a in assets}.values())
        if node.get("node_config") is None:
            node["node_config"] = {}
        if slots:
            node["node_config"]["promptSlots"] = copy.deepcopy(slots)
        if typ == "excel_gpt":
            checks = getattr(project, "meta", {}).get("node_checks", {})
            current = checks.get(nid) if isinstance(checks, dict) else None
            if isinstance(current, dict) and isinstance(current.get("settings"), dict):
                node["node_data"] = {"check": copy.deepcopy(current["settings"])}
        if custom and "main" in custom:
            node["prompt_variant"] = None
        elif slots.get("main"):
            node["prompt_variant"] = slots["main"]
        total += len(node["prompt_assets"])
    result["portability"] = {"version": 1, "prompt_assets": total,
                             "raw_templates": True, "contains_project_results": False}
    return result


build_portable_group_payload = portable_group_payload
