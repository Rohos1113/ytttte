import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.web.routers import node_llm


def project(tmp_path, result=None, cfg=None):
    return SimpleNamespace(data_dir=tmp_path, meta={
        "gpt_operator_results": {"n": result or {}},
        "excel_gpt_nodes": {"n": cfg or {}},
    })


def document(tmp_path, name, payload):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return {"id": "file:" + name, "name": name, "path": str(path),
            "kind": "file", "size": path.stat().st_size}


def test_backup_does_not_join_current_result(tmp_path, monkeypatch):
    current = document(tmp_path, "plan_scenes.json", {"сцены": [{"номер": 1}]})
    old = document(tmp_path, "plan_scenes.before-screen-scenes-fix.json", {
        "сцены": [{"номер": 99}], "chunks": [{"old": True}]})
    p = project(tmp_path, {"outputPaths": [current["path"]]})
    monkeypatch.setattr(node_llm, "collect_node_llm_documents", lambda *_: [current, old])
    monkeypatch.setattr(node_llm, "_node_info", lambda *_: ("excel_gpt", ""))
    monkeypatch.setattr(node_llm, "_document_text_for_table", lambda p, n, d: Path(d["path"]).read_text())
    result = node_llm._collect_node_tables(p, "n", doc=None, full=True, with_refs=True)
    assert [s["name"] for s in result["payload"]["sources"]] == ["plan_scenes.json"]
    assert len(result["payload"]["tables"]) == 1
    assert result["payload"]["tables"][0]["rows"] == [{"номер": 1}]
    assert len(result["refs"]) == 1
    assert old and Path(old["path"]).exists()


@pytest.mark.parametrize("name", ["plan.before-fix.json", "plan.old.json", "plan_backup.json", "plan.json.bak", "plan.previous.json"])
def test_history_only_is_not_a_result(tmp_path, name):
    old = document(tmp_path, name, {"rows": [{"old": True}]})
    assert node_llm._current_table_document(project(tmp_path), "n", [old]) == []


@pytest.mark.parametrize("field", ["resultPath", "outputPaths"])
def test_missing_published_result_never_falls_back(tmp_path, field):
    old = document(tmp_path, "shots.json", {"ops": [{"old": True}]})
    missing = str(tmp_path / "current.json")
    p = project(tmp_path, {field: [missing] if field == "outputPaths" else missing})
    assert node_llm._current_table_document(p, "n", [old]) == []


def test_relative_result_path_and_authority_over_size(tmp_path):
    current = document(tmp_path, "current.json", {"rows": [{"id": 1}]})
    old = document(tmp_path, "shots.json", {"ops": [{"id": i} for i in range(50)]})
    p = project(tmp_path, {"resultPath": "current.json", "outputPaths": [old["path"]]})
    assert node_llm._current_table_document(p, "n", [old, current]) == [current]


def test_legacy_artifact_hides_raw_and_cache(tmp_path):
    cache = document(tmp_path, "spatial-layout-v1.json", {"cached": True})
    current = document(tmp_path, "locations.json", {"locations": {}})
    raw = document(tmp_path, "gpt_reply.txt", {"rows": [{"old": True}]})
    assert node_llm._current_table_document(project(tmp_path), "n", [cache, raw, current]) == [current]


@pytest.mark.parametrize(("key", "ids", "expected"), [
    ("n_excel_gpt_pk_cast", ["сцены", "персонажи"], "персонажи"),
    ("n_excel_gpt_pk_locations", ["scenes", "locations"], "locations"),
    ("n_excel_gpt_pk_logic", ["проблемы", "исправленный.таймлайн"], "исправленный.таймлайн"),
])
def test_one_primary_table_with_matching_refs(tmp_path, monkeypatch, key, ids, expected):
    doc = document(tmp_path, "gpt_reply.txt", {name: [{"value": name}] for name in ids})
    monkeypatch.setattr(node_llm, "collect_node_llm_documents", lambda *_: [doc])
    monkeypatch.setattr(node_llm, "_node_info", lambda *_: ("excel_gpt", ""))
    monkeypatch.setattr(node_llm, "_document_text_for_table", lambda p, n, d: Path(d["path"]).read_text())
    result = node_llm._collect_node_tables(project(tmp_path), key, doc=None, full=True, with_refs=True)
    assert [t["id"] for t in result["payload"]["tables"]] == [expected]
    assert [r["id"] for r in result["refs"]] == [expected]
