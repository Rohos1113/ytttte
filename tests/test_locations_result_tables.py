"""Location passports remain visible when their rows are keyed JSON registries."""
import json
from types import SimpleNamespace

from app.web import node_tables
from app.web.routers import node_llm


def _passports():
    return {
        "locations": {"coffee_shop": {"id": "coffee_shop", "revision": 1, "description": "Кофейня " * 400}},
        "scenes": {"1": {"location_id": "coffee_shop", "initial_state": {}}},
    }


def test_keyed_passports_become_separate_tables_without_mutating_source():
    value = _passports()
    before = json.dumps(value)
    result = node_tables.normalize_json(value, full=True, with_refs=True)
    assert [table["id"] for table in result["tables"]] == ["locations", "scenes"]
    location, scene = result["tables"]
    assert location["rows"][0]["location_key"] == "coffee_shop"
    assert location["rows"][0]["description"] == value["locations"]["coffee_shop"]["description"]
    assert scene["rows"] == [{"scene_key": "1", "location_id": "coffee_shop"}]
    assert result["params"] == []
    assert len(result["refs"]) == 2
    assert all(ref["columns"] == {} for ref in result["refs"])
    assert json.dumps(value) == before
    trimmed = node_tables.normalize_json(value)
    assert len(trimmed["tables"][0]["rows"][0]["description"]) == 2000


def test_location_table_uses_canonical_document_and_keeps_explicit_cache_access(monkeypatch, tmp_path):
    key = "n_excel_gpt_pk_locations"
    primary = tmp_path / "locations.json"
    cache = tmp_path / "spatial-layout-v1.json"
    primary.write_text(json.dumps(_passports()), encoding="utf-8")
    cache.write_text(json.dumps({"source_key": "hash", "plan": _passports()}), encoding="utf-8")
    (tmp_path / "gpt_reply.txt").write_text(primary.read_text(encoding="utf-8"), encoding="utf-8")
    project = SimpleNamespace(meta={}, data_dir=tmp_path)
    monkeypatch.setattr(node_llm, "_node_info", lambda *args: ("excel_gpt", "Локации"))
    monkeypatch.setattr(node_llm, "_upload_dir", lambda *args: tmp_path)
    monkeypatch.setattr(node_llm, "_meta_result_paths", lambda *args: [primary, cache])
    result = node_llm._collect_node_tables(project, key, doc=None, full=True, with_refs=True)
    assert [source["id"] for source in result["payload"]["sources"]] == ["meta:locations.json"]
    assert [table["id"] for table in result["payload"]["tables"]] == ["locations", "scenes"]
    assert len(result["refs"]) == 2
    documents = node_llm.collect_node_llm_documents(project, key)
    assert {item["name"] for item in documents} == {"locations.json", "spatial-layout-v1.json", "gpt_reply.txt"}
    explicit = node_llm._collect_node_tables(project, key, doc="meta:spatial-layout-v1.json", full=True)
    assert explicit["payload"]["sources"][0]["name"] == cache.name


def test_non_spatial_objects_keep_parameter_contract():
    result = node_tables.normalize_json({"counts": {"rows": 2}, "settings": {"enabled": True}})
    assert result["tables"] == []
    assert {param["key"] for param in result["params"]} == {"counts.rows", "settings.enabled"}
