from types import SimpleNamespace

import pytest

from app.web.routers import node_llm


@pytest.mark.parametrize(("name", "hidden"), [
    ("dialogues-semantic-audit.json", True),
    ("shots-scene-001-attempt-1.json", True),
    ("shots-scene-123-attempt-12.json", True),
    ("shots-checkpoints.json", True),
    ("shots-scene-001-candidate.json", True),
    ("shots-checkpoints-user.json", False),
    ("shots-scene-001-candidate-user.json", False),
    ("shots-scene-001-candidate.json.bak", False),
    ("audit.json", False), ("my-audit.json", False),
    ("dialogues-semantic-audit-custom.json", False),
    ("shots-scene-001-attempt-1.json.bak", False),
    ("shots-scene-001-attempt-user.json", False),
    ("shots.json", False), ("dialogues.json", False),
])
def test_filter_matches_only_internal_names(name, hidden):
    assert node_llm._internal_semantic_diagnostic(name) is hidden


def test_collection_hides_diagnostics_without_deleting_files(monkeypatch, tmp_path):
    primary = tmp_path / "dialogues.json"
    primary.write_text('{"речь": []}', encoding="utf-8")
    diagnostic = tmp_path / "dialogues-semantic-audit.json"
    diagnostic.write_text('{"review": true}', encoding="utf-8")
    checkpoint = tmp_path / "shots-scene-001-attempt-2.json"
    checkpoint.write_text('{"accepted": false}', encoding="utf-8")
    internal_paths = [tmp_path / "shots-checkpoints.json", tmp_path / "shots-scene-002-candidate.json"]
    for path in internal_paths:
        path.write_text('{"internal": true}', encoding="utf-8")
    user_audit = tmp_path / "my-audit.json"
    user_audit.write_text('{"user": true}', encoding="utf-8")
    project = SimpleNamespace(meta={}, data_dir=tmp_path)
    monkeypatch.setattr(node_llm, "_node_info", lambda *args: ("excel_gpt", ""))
    monkeypatch.setattr(node_llm, "_upload_dir", lambda *args: tmp_path)
    monkeypatch.setattr(node_llm, "_meta_result_paths", lambda *args: [primary])
    docs = node_llm.collect_node_llm_documents(project, "n_excel_gpt_pk_dialogues")
    names = [d["name"] for d in docs]
    assert "dialogues.json" in names
    assert "my-audit.json" in names
    assert "dialogues-semantic-audit.json" not in names
    assert "shots-scene-001-attempt-2.json" not in names
    assert diagnostic.read_text(encoding="utf-8") == '{"review": true}'
    assert checkpoint.read_text(encoding="utf-8") == '{"accepted": false}'
    for path in internal_paths:
        assert path.name not in names
        assert path.read_text(encoding="utf-8") == '{"internal": true}'


def test_primary_explicit_meta_result_is_not_filtered(monkeypatch, tmp_path):
    diagnostic = tmp_path / "dialogues-semantic-audit.json"
    diagnostic.write_text("{}", encoding="utf-8")
    project = SimpleNamespace(meta={}, data_dir=tmp_path)
    monkeypatch.setattr(node_llm, "_node_info", lambda *args: ("excel_gpt", ""))
    monkeypatch.setattr(node_llm, "_upload_dir", lambda *args: tmp_path)
    monkeypatch.setattr(node_llm, "_meta_result_paths", lambda *args: [diagnostic])
    docs = node_llm.collect_node_llm_documents(project, "node")
    assert [doc["name"] for doc in docs] == [diagnostic.name]
