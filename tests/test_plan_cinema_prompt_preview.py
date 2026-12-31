from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.gpt_operator import collect_source_prompts
from app.services.plan_cinema import nodes, prompt_resolution


def project(src="n_excel_gpt_pk_scenes", **meta):
    return SimpleNamespace(
        topic="Сценарий", tenant_id=None, gpt_text_overrides={},
        meta={
            "canvas_graph": {
                "nodes": [{"id": src, "type": "excel_gpt"}, {"id": "check", "type": "excel_gpt"}],
                "edges": [{"id": "edge", "source": src, "target": "check"}],
            },
            **meta,
        },
    )


@pytest.fixture
def group_prompts(tmp_path, monkeypatch):
    from app.services import prompt_library

    (tmp_path / "plan_to_scenes.md").write_text("GROUP DEFAULT", encoding="utf-8")
    monkeypatch.setattr(prompt_library, "node_group_prompts_dir", lambda group: tmp_path)
    monkeypatch.setattr(prompt_resolution, "_decorate", lambda p, text, path, name: text)
    monkeypatch.setattr(
        prompt_library, "read_resolved_project_prompt",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("generic resolver leaked")),
    )
    return tmp_path


def test_preview_uses_group_default_not_global_excel(group_prompts):
    p = project(prompt_slot_variants={"excel_gpt": {"main": "23.11"}})
    entry = collect_source_prompts(p, "check")[0]
    assert entry["ok"]
    assert entry["text"] == nodes._read_master(p, "n_excel_gpt_pk_scenes", nodes.plan_cinema_node_spec("n_excel_gpt_pk_scenes"))
    assert entry["variant"] == "plan_to_scenes"
    assert entry["source"] == "plan_cinema_group_template"
    assert entry["path"] == str(group_prompts / "plan_to_scenes.md")
    assert entry["accompanying"] == ""


def test_preview_selected_db_prompt_matches_runtime(group_prompts, monkeypatch):
    from app.services import prompt_library

    monkeypatch.setattr(prompt_library, "read_prompt", lambda *a, **kw: "SELECTED DB PROMPT")
    monkeypatch.setattr(prompt_library, "resolve_excel_gpt_prompt_path", lambda *a, **kw: Path("nonexistent.md"))
    p = project(prompt_slot_variants={"n_excel_gpt_pk_scenes": {"main": "23.11"}})
    entry = collect_source_prompts(p, "check")[0]
    assert entry["text"] == "SELECTED DB PROMPT"
    assert entry["text"] == nodes._read_master(p, "n_excel_gpt_pk_scenes", nodes.plan_cinema_node_spec("n_excel_gpt_pk_scenes"))
    assert entry["variant"] == "23.11"
    assert entry["source"] == "plan_cinema_node_selected"
    assert entry["path"] is None


@pytest.mark.parametrize("custom_kind", ["meta", "override"])
def test_preview_custom_has_no_fake_file_path(group_prompts, custom_kind):
    p = project()
    if custom_kind == "meta":
        p.meta["custom_prompts"] = {"n_excel_gpt_pk_scenes": {"main": "CUSTOM"}}
    else:
        p.gpt_text_overrides = {"n_excel_gpt_pk_scenes": "CUSTOM"}
    entry = collect_source_prompts(p, "check")[0]
    assert entry["text"] == "CUSTOM"
    assert entry["source"] == "plan_cinema_node_custom"
    assert entry["variant"] is None
    assert entry["path"] is None


@pytest.mark.parametrize("src", ["n_excel_gpt_pk_report", "n_excel_gpt_pk_style"])
def test_code_only_group_nodes_never_read_prompts(group_prompts, monkeypatch, src):
    monkeypatch.setattr(prompt_resolution, "resolve_group_prompt", lambda *a: pytest.fail("code-only prompt read"))
    entry = collect_source_prompts(project(src), "check")[0]
    assert not entry["ok"]
    assert entry["source"] == "plan_cinema_code"
    assert entry["text"] == ""
    assert entry["path"] is None


def test_explicit_missing_selection_is_error_not_generic_fallback(group_prompts, monkeypatch):
    from app.services import prompt_library

    monkeypatch.setattr(prompt_library, "read_prompt", lambda *a, **kw: (_ for _ in ()).throw(FileNotFoundError("missing")))
    p = project(prompt_slot_variants={"n_excel_gpt_pk_scenes": {"main": "missing"}})
    entry = collect_source_prompts(p, "check")[0]
    assert not entry["ok"]
    assert "plan_cinema" in entry["error"]


def test_canonical_empty_slot_clears_legacy_selection(group_prompts):
    p = project(prompt_slot_variants={"n_excel_gpt_pk_scenes": {"main": "23.11"}})
    p.meta["canvas_graph"]["nodes"][0]["data"] = {"config": {"promptSlots": {}}}
    entry = collect_source_prompts(p, "check")[0]
    assert entry["text"] == "GROUP DEFAULT"
    assert entry["variant"] == "plan_to_scenes"
    assert entry["source"] == "plan_cinema_group_template"


def test_generic_source_routing_unchanged(monkeypatch):
    from app.services import gpt_text_builder, prompt_library

    monkeypatch.setattr(prompt_library, "read_resolved_project_prompt", lambda *a, **kw: ("default", Path("real.md"), "GENERIC", "file"))
    monkeypatch.setattr(gpt_text_builder, "get_effective_text", lambda *a, **kw: "ACCOMP")
    entry = collect_source_prompts(project("n_excel_gpt_1"), "check")[0]
    assert entry["text"] == "GENERIC"
    assert entry["accompanying"] == "ACCOMP"
    assert entry["variant"] == "default"
    assert entry["source"] == "file"
    assert entry["path"] == "real.md"
