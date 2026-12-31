from types import SimpleNamespace

import pytest

from app.services.plan_cinema import prompt_resolution as resolver


@pytest.fixture
def setup_resolution(tmp_path, monkeypatch):
    (tmp_path / "plan_cast.md").write_text("GROUP {{ТЕМА}}", encoding="utf-8")
    monkeypatch.setattr(resolver.prompt_library, "node_group_prompts_dir", lambda _: tmp_path)
    calls = []

    def read(step, name, **kwargs):
        calls.append((step, name, kwargs.get("node_key")))
        if name == "missing" or name == "plan_cast":
            raise FileNotFoundError(name)
        return "SELECTED " + name + " {{ТЕМА}}"

    monkeypatch.setattr(resolver.prompt_library, "read_prompt", read)
    monkeypatch.setattr(
        resolver.prompt_library, "resolve_excel_gpt_prompt_path", lambda name, **kw: tmp_path / f"{name}.md"
    )
    monkeypatch.setattr(resolver, "_decorate", lambda project, text, path, name: text.replace("{{ТЕМА}}", project.topic))
    return calls


def project(meta=None, **kwargs):
    return SimpleNamespace(meta=meta or {}, topic="TOPIC", tenant_id=None, **kwargs)


def test_no_selection_uses_own_template_not_excel_default(setup_resolution):
    p = project({"prompt_slot_variants": {"other": {"main": "wrong"}}}, prompt_overrides={"excel_gpt": "wrong"})
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast") == "GROUP TOPIC"
    assert setup_resolution == []


def test_legacy_node_selection_is_read(setup_resolution):
    p = project({"prompt_slot_variants": {"cast": {"main": "23.11"}}})
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast") == "SELECTED 23.11 TOPIC"
    assert setup_resolution == [("excel_gpt", "23.11", "cast")]


def test_canonical_slot_wins_over_legacy(setup_resolution):
    p = project({"canvas_graph": {"nodes": [{"id": "cast", "data": {"config": {"promptSlots": {"main": "new"}}}}]}, "prompt_slot_variants": {"cast": {"main": "old"}}})
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast") == "SELECTED old TOPIC"


def test_legacy_container_fills_missing_canonical_slot(setup_resolution):
    """Старый граф без записи в мете продолжает работать через контейнер."""
    p = project({"canvas_graph": {"nodes": [{"id": "cast", "data": {"config": {"promptSlots": {"main": "legacy"}}}}]}, "prompt_slot_variants": {}})
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast") == "SELECTED legacy TOPIC"


def test_canonical_empty_slot_does_not_clear_legacy_until_migration(setup_resolution):
    """Пустой legacy-контейнер больше не авторитетен; снятие — через канон/миграцию."""
    p = project({"canvas_graph": {"nodes": [{"id": "cast", "data": {"config": {"promptSlots": {}}}}]}, "prompt_slot_variants": {"cast": {"main": "old"}}})
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast") == "SELECTED old TOPIC"


def test_explicit_default_is_honoured(setup_resolution):
    p = project({"prompt_slot_variants": {"cast": {"main": "default"}}})
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast") == "SELECTED default TOPIC"


def test_explicit_missing_does_not_silently_fallback(setup_resolution):
    p = project({"prompt_slot_variants": {"cast": {"main": "missing"}}})
    with pytest.raises(FileNotFoundError):
        resolver.resolve_group_prompt(p, "cast", "plan_cast")


def test_explicit_group_variant_and_spec_supported(setup_resolution):
    p = project({"prompt_slot_variants": {"cast": {"main": "plan_cast.md"}}})
    assert resolver.resolve_group_prompt(p, "cast", SimpleNamespace(prompt_variant="plan_cast")) == "GROUP TOPIC"


@pytest.mark.parametrize("custom", ["CUSTOM", {"main": "CUSTOM"}])
def test_node_custom_text_wins(setup_resolution, custom):
    p = project({"custom_prompts": {"cast": custom}, "prompt_slot_variants": {"cast": {"main": "wrong"}}})
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast") == "CUSTOM"
    assert setup_resolution == []


def test_only_node_key_text_override_not_shared_step(setup_resolution):
    p = project(gpt_text_overrides={"excel_gpt": "wrong", "enrich_1": "wrong", "cast": "LOCAL"})
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast") == "LOCAL"
    p.gpt_text_overrides.pop("cast")
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast") == "GROUP TOPIC"


def test_slot_is_node_local(setup_resolution):
    p = project({"prompt_slot_variants": {"scenes": {"main": "23.11"}}})
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast") == "GROUP TOPIC"


def test_non_main_slot_ignores_main_custom(setup_resolution):
    p = project({"custom_prompts": {"cast": {"main": "MAIN"}}}, gpt_text_overrides={"cast": "MAIN OVERRIDE"})
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast", slot_id="vo_split") == "GROUP TOPIC"
    p.meta["custom_prompts"]["cast"]["vo_split"] = "VO CUSTOM"
    assert resolver.resolve_group_prompt(p, "cast", "plan_cast", slot_id="vo_split") == "VO CUSTOM"


def test_bad_variant_rejected(setup_resolution):
    p = project({"prompt_slot_variants": {"cast": {"main": "../secret"}}})
    with pytest.raises(ValueError):
        resolver.resolve_group_prompt(p, "cast", "plan_cast")


def test_empty_explicit_prompt_rejected(setup_resolution, monkeypatch):
    monkeypatch.setattr(resolver.prompt_library, "read_prompt", lambda *a, **kw: " ")
    p = project({"prompt_slot_variants": {"cast": {"main": "empty"}}})
    with pytest.raises(ValueError, match="Пустой промт"):
        resolver.resolve_group_prompt(p, "cast", "plan_cast")
