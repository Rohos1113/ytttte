from types import SimpleNamespace

import pytest

from app.services.plan_cinema import nodes, prompt_resolution

TEXT_SPECS = [s for s in nodes.plan_cinema_node_specs() if s.prompt_variant and s.kind not in nodes.CODE_ONLY_KINDS]


@pytest.mark.parametrize("spec", TEXT_SPECS, ids=lambda spec: spec.kind)
def test_every_text_group_node_honours_its_selected_main(monkeypatch, tmp_path, spec):
    key = spec.node_id
    marker = "SELECTED_FOR_" + spec.kind
    p = SimpleNamespace(meta={"prompt_slot_variants": {key: {"main": marker}}}, topic="", tenant_id=None)
    monkeypatch.setattr(prompt_resolution, "_decorate", lambda p, text, path, name: text)
    monkeypatch.setattr(prompt_resolution.prompt_library, "read_prompt", lambda step, name, **kw: name)
    monkeypatch.setattr(prompt_resolution.prompt_library, "resolve_excel_gpt_prompt_path", lambda *a, **k: tmp_path / "selected.md")
    assert nodes._read_master(p, key, spec) == marker


@pytest.mark.parametrize("name,slot", [(nodes.VO_PARTITION_PROMPT, "vo_partition"), (nodes.VO_SHOTS_PROMPT, "vo_shots")])
def test_vo_substage_does_not_read_main_prompt(monkeypatch, tmp_path, name, slot):
    key = "n_excel_gpt_pk_shots"
    p = SimpleNamespace(meta={"prompt_slot_variants": {key: {"main": "WRONG_MAIN", slot: "RIGHT_VO"}}}, topic="", tenant_id=None)
    monkeypatch.setattr(prompt_resolution, "_decorate", lambda p, text, path, name: text)
    monkeypatch.setattr(prompt_resolution.prompt_library, "read_prompt", lambda step, name, **kw: name)
    monkeypatch.setattr(prompt_resolution.prompt_library, "resolve_excel_gpt_prompt_path", lambda *a, **k: tmp_path / "selected.md")
    assert nodes._read_vo_prompt(p, name, key) == "RIGHT_VO"
