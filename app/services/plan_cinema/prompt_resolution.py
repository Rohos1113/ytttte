"""Node-local prompt routing for plan_cinema, without global Excel leakage."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.services import prompt_library
from app.services.node_config import prompt_slots_for_node

GROUP_ID = "plan_cinema"
STEP_CODE = "excel_gpt"

#: Источники промта группы для панели ноды (тот же порядок, что в
#: ``resolve_group_prompt``: свой текст → слот ноды → шаблон группы).
GROUP_PROMPT_SOURCE_LABELS: dict[str, str] = {
    "custom": "свой текст ноды",
    "slot": "слот ноды",
    "group": "промт группы",
    "code": "нода пишет кодом",
}


def _variant_name(value: Any) -> str:
    name = str(value or "").strip()
    if name.endswith(".md"):
        name = name[:-3]
    if not name or not prompt_library.is_valid_prompt_name(name):
        raise ValueError(f"Некорректное имя промта plan_cinema: {value!r}")
    return name


def _custom_text(
    project: Any, node_key: str, meta: dict[str, Any], slot_id: str
) -> str | None:
    # Only node-key overrides: an enrich_1/excel_gpt text belongs to a step,
    # not to every group node sharing that step.
    overrides = getattr(project, "gpt_text_overrides", None)
    value = overrides.get(node_key) if isinstance(overrides, dict) and slot_id == "main" else None
    if isinstance(value, str) and value.strip():
        return value
    custom = meta.get("custom_prompts")
    value = custom.get(node_key) if isinstance(custom, dict) else None
    if isinstance(value, dict):
        value = value.get(slot_id)
    elif slot_id != "main":
        value = None
    return value if isinstance(value, str) and value.strip() else None


def _decorate(project: Any, text: str, path: Path, name: str) -> str:
    from app.services.gpt_text_builder import inject_topic_placeholders
    from app.services.prompt_style_vars import apply_style_vars

    meta = getattr(project, "meta", None) or {}
    text = apply_style_vars(text, path, meta, STEP_CODE, name)
    return inject_topic_placeholders(text, str(getattr(project, "topic", None) or ""))


def _prompt_folder(name: str) -> str:
    """Где реально лежит файл варианта: ``library`` (DB/05_excel_gpt) или ``group``.

    Нода группы берёт мастер через ``read_prompt(..., group_id=...)``: сначала
    база/библиотека, потом папка группы. Панель промтов должна открыть ту
    папку, где файл действительно есть, иначе покажет чужой ``default``.
    """
    if not name:
        return ""
    from app.services import prompt_store

    if prompt_store.resolve(STEP_CODE, name) is not None:
        return "library"
    group_file = prompt_library.node_group_prompts_dir(GROUP_ID) / f"{name}.md"
    if group_file.is_file():
        return "group"
    try:
        if prompt_library.resolve_excel_gpt_prompt_path(name).is_file():
            return "library"
    except Exception:  # noqa: BLE001 — путь не критичен для подсказки панели
        pass
    return "library"


def resolve_group_prompt_name(
    project: Any, node_key: str, spec_or_variant: Any, *, slot_id: str = "main"
) -> tuple[str, str, str]:
    """(имя варианта, источник, папка) — без чтения текста.

    Зеркало приоритетов ``resolve_group_prompt``: свой текст ноды, затем слот
    ноды (``prompt_slots_for_node``), затем шаблон группы из спецификации.
    Источник: ``custom`` (своего файла нет), ``slot`` или ``group``.
    Папка: ``library`` / ``group`` — куда смотреть панели промтов.
    """
    fallback_name = _variant_name(getattr(spec_or_variant, "prompt_variant", spec_or_variant))
    meta = getattr(project, "meta", None)
    meta = meta if isinstance(meta, dict) else {}
    if _custom_text(project, node_key, meta, slot_id) is not None:
        return "", "custom", ""
    selected = prompt_slots_for_node(meta, node_key).get(slot_id)
    if selected:
        name = _variant_name(selected)
        return name, "slot", _prompt_folder(name)
    return fallback_name, "group", _prompt_folder(fallback_name)


def resolve_group_prompt(
    project: Any, node_key: str, spec_or_variant: Any, *, slot_id: str = "main"
) -> str:
    """Read the chosen node prompt or its own group template.

    Priority: node-key custom text, canonical/legacy node slot, group template.
    An explicit missing/empty prompt fails visibly. Global active Excel names,
    project-wide Excel overrides and other nodes' slots never select a group
    agent. Canonical empty config.promptSlots intentionally clears legacy slots.
    ``spec_or_variant`` accepts a node spec exposing prompt_variant or its name.
    """
    fallback = getattr(spec_or_variant, "prompt_variant", spec_or_variant)
    fallback_name = _variant_name(fallback)
    meta = getattr(project, "meta", None)
    meta = meta if isinstance(meta, dict) else {}
    group_dir = prompt_library.node_group_prompts_dir(GROUP_ID)
    path = group_dir / f"{fallback_name}.md"
    custom = _custom_text(project, node_key, meta, slot_id)
    if custom is not None:
        text = _decorate(project, custom, path, fallback_name)
    else:
        selected = prompt_slots_for_node(meta, node_key).get(slot_id)
        if selected:
            name = _variant_name(selected)
            from app.services.tenant import current_tenant, tenant_scope

            tenant_id = getattr(project, "tenant_id", None)
            with tenant_scope(str(tenant_id) if tenant_id else current_tenant()):
                try:
                    text = prompt_library.read_prompt(
                        STEP_CODE, name, group_id=GROUP_ID, project=project, node_key=node_key
                    )
                except FileNotFoundError:
                    # Group variants aren't all registered in the general Excel
                    # path resolver. Still honour an explicitly selected group file.
                    path = group_dir / f"{name}.md"
                    text = path.read_text(encoding="utf-8")
                else:
                    # A DB-only selected prompt may have no real disk file. The
                    # path is styling context, never grounds to discard its text.
                    path = prompt_library.resolve_excel_gpt_prompt_path(
                        name, group_id=GROUP_ID, project=project, node_key=node_key
                    )
            text = _decorate(project, text, path, name)
        else:
            text = _decorate(project, path.read_text(encoding="utf-8"), path, fallback_name)
    if not text.strip():
        raise ValueError(f"Пустой промт plan_cinema для ноды {node_key}")
    if slot_id == "main":
        from app.services.plan_cinema.nodes import plan_cinema_node_spec
        from app.services.video_style_prompts import append_video_style_prompts

        spec = plan_cinema_node_spec(node_key)
        category = {
            "cast": "characters",
            "cast_lf": "characters",
            "locations": "locations",
            "locations_lf": "locations",
        }.get(spec.kind if spec is not None else "")
        if category:
            text = append_video_style_prompts(project, text, category)
    return text
