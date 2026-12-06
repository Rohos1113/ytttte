from types import SimpleNamespace

import pytest

from app.services import prompt_library, prompt_store
from app.services.scene_design import agents


@pytest.fixture
def prompt_dirs(tmp_path, monkeypatch):
    excel = tmp_path / "excel"
    legacy = tmp_path / "legacy"
    excel.mkdir()
    legacy.mkdir()
    (excel / "sd_world.md").write_text("CONVENTION", encoding="utf-8")
    (legacy / "world.md").write_text("LEGACY", encoding="utf-8")
    monkeypatch.setattr(agents, "_excel_gpt_prompts_dir", lambda: excel)
    monkeypatch.setattr(agents, "prompts_dir", lambda: legacy)
    monkeypatch.setattr(prompt_store, "resolve", lambda *args: None)
    monkeypatch.setattr(prompt_library, "resolve_excel_gpt_prompt_path", lambda name, **kw: excel / f"{name}.md")
    return excel, legacy


def project(selected=None, *, config=None, tenant_id=None):
    data = {"agent": "world"}
    if config is not None:
        data["config"] = config
    return SimpleNamespace(
        meta={
            "canvas_graph": {"nodes": [{"id": "world_node", "data": data}]},
            "prompt_slot_variants": {"world_node": {"main": selected}} if selected else {},
        },
        tenant_id=tenant_id,
    )


def test_selected_db_only_prompt_is_read(prompt_dirs, monkeypatch):
    calls = []

    def resolve(step, name):
        calls.append((step, name))
        return "DB ONLY" if name == "chosen" else None

    monkeypatch.setattr(prompt_store, "resolve", resolve)
    assert agents.load_prompt("world", project("chosen")) == "DB ONLY"
    assert ("excel_gpt", "chosen") in calls
    assert not (prompt_dirs[0] / "chosen.md").exists()


def test_missing_selection_fails_not_convention_fallback(prompt_dirs):
    with pytest.raises(agents.SceneDesignAgentError, match="не найден"):
        agents.load_prompt("world", project("missing"))


def test_empty_selection_fails_not_convention_fallback(prompt_dirs, monkeypatch):
    monkeypatch.setattr(prompt_store, "resolve", lambda *args: " ")
    with pytest.raises(agents.SceneDesignAgentError, match="пуст"):
        agents.load_prompt("world", project("empty"))


def test_no_selection_preserves_convention_fallback(prompt_dirs):
    assert agents.load_prompt("world", project()) == "CONVENTION"
    assert agents.load_prompt("world") == "CONVENTION"


def test_no_selection_preserves_legacy_fallback(prompt_dirs):
    # Existing convention is intentionally made empty, without deleting data.
    (prompt_dirs[0] / "sd_world.md").write_text("", encoding="utf-8")
    assert agents.load_prompt("world", project()) == "LEGACY"


def test_canonical_empty_clears_legacy_choice(prompt_dirs, monkeypatch):
    monkeypatch.setattr(prompt_store, "resolve", lambda *args: pytest.fail("cleared choice was read"))
    assert agents.load_prompt("world", project("old", config={"promptSlots": {}})) == "CONVENTION"


def test_canonical_selection_wins(prompt_dirs, monkeypatch):
    monkeypatch.setattr(prompt_store, "resolve", lambda step, name: "NEW" if name == "new" else "OLD")
    assert agents.load_prompt("world", project("old", config={"promptSlots": {"main": "new"}})) == "NEW"


def test_selected_disk_variant_still_works(prompt_dirs):
    (prompt_dirs[0] / "chosen.md").write_text("DISK SELECTED", encoding="utf-8")
    assert agents.load_prompt("world", project("chosen.md")) == "DISK SELECTED"


def test_selected_prompt_preserves_tenant_scope(prompt_dirs, monkeypatch):
    from app.services.tenant import current_tenant

    tenants = []

    def resolve(step, name):
        tenants.append(current_tenant())
        return "TENANT PROMPT"

    monkeypatch.setattr(prompt_store, "resolve", resolve)
    assert agents.load_prompt("world", project("chosen", tenant_id="12345678-1234-5678-1234-567812345678")) == "TENANT PROMPT"
    assert tenants == ["12345678-1234-5678-1234-567812345678"]


def test_invalid_selection_fails(prompt_dirs):
    with pytest.raises(agents.SceneDesignAgentError, match="некорректный"):
        agents.load_prompt("world", project("../secret"))
