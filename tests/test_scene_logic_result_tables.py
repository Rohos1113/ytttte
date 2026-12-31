"""Saved scene logic registries must expose actions in the Result table."""
import copy
import json
from types import SimpleNamespace

from app.web import node_tables
from app.web.routers import node_llm


def _logic():
    return {
        "сцены": {
            "1": {
                "натянуто": None,
                "начальное_состояние": [{"код": "c01", "место": "двор"}],
                "входы": [],
                "таймлайн": [
                    {"порядок": 1, "код": "c01", "что_делает": "Открывает дверь", "реплика": None},
                    {"порядок": 2, "код": "c01", "что_делает": "Входит", "держит_после": ["ключ"]},
                ],
                # Larger than the timeline: these must not become action rows.
                "предметы": [{"id": str(i)} for i in range(4)],
                "после_сцены": [{"код": "c01", "место": "дом"}],
            },
            "2": {"таймлайн": [], "натянуто": "Нет действий"},
            "3": {"таймлайн": [{"порядок": 1, "код": None, "что_делает": "т" * 2500}]},
        },
        "статус": "готово",
    }


def test_keyed_logic_expands_timeline_and_preserves_scene_context():
    value = _logic()
    before = copy.deepcopy(value)
    result = node_tables.normalize_json(value, full=True, with_refs=True)
    assert len(result["tables"]) == 1
    table = result["tables"][0]
    assert table["id"] == "сцены"
    assert table["total"] == 4
    assert table["truncated"] is False
    assert [row["номер"] for row in table["rows"]] == ["1", "1", "2", "3"]
    assert [row.get("таймлайн.порядок") for row in table["rows"]] == [1, 2, None, 1]
    assert table["rows"][0]["таймлайн.реплика"] == ""
    assert table["rows"][1]["таймлайн.держит_после"] == "ключ"
    assert table["rows"][2]["натянуто"] == "Нет действий"
    for row in table["rows"][:2]:
        for field in ("начальное_состояние", "входы", "предметы", "после_сцены"):
            assert json.loads(row[field]) == value["сцены"]["1"][field]
    assert table["rows"][3]["таймлайн.что_делает"] == "т" * 2500
    assert result["params"] == [{"key": "статус", "label": "статус", "value": "готово"}]
    assert result["refs"] == [{"id": "сцены", "groups": [], "columns": {}, "rows": []}]
    assert value == before
    trimmed = node_tables.normalize_json(value)
    assert len(trimmed["tables"][0]["rows"][3]["таймлайн.что_делает"]) == 2000
    assert trimmed["warnings"]


def test_table_endpoint_collection_exposes_published_scene_logic(tmp_path, monkeypatch):
    key = "n_excel_gpt_pk_logic"
    path = tmp_path / "scene_logic.json"
    text = json.dumps(_logic(), ensure_ascii=False)
    path.write_text(text, encoding="utf-8")
    document = {"id": "file:scene_logic.json", "name": path.name,
                "path": str(path), "size": path.stat().st_size, "kind": "file"}
    project = SimpleNamespace(data_dir=tmp_path, meta={
        "gpt_operator_results": {key: {"resultPath": str(path)}},
    })
    monkeypatch.setattr(node_llm, "collect_node_llm_documents", lambda *_: [document])
    monkeypatch.setattr(node_llm, "_node_info", lambda *_: ("excel_gpt", "Логика"))
    monkeypatch.setattr(node_llm, "_document_text_for_table", lambda *_: text)
    result = node_llm._collect_node_tables(project, key, doc=None, full=True, with_refs=True)
    payload = result["payload"]
    assert payload["sources"][0]["name"] == "scene_logic.json"
    assert payload["sources"][0]["rows"] == 4
    assert payload["sources"][0]["tables"] == 1
    assert payload["tables"][0]["rows"][0]["таймлайн.что_делает"] == "Открывает дверь"
    assert [param["key"] for param in payload["params"]] == ["статус"]
    assert result["refs"][0]["columns"] == {}


def test_table_endpoint_keeps_child_backgrounds_table_for_logic(tmp_path, monkeypatch):
    key = "n_excel_gpt_pk_logic"
    value = {
        "сцены": {
            "13": {
                "номер": "13",
                "код_локации": "istvaan_ruins_bunkers",
                "дочерние_фоны": [
                    {
                        "код": "istvaan_ruins_bunkers__street",
                        "название": "улица",
                        "родитель": "istvaan_ruins_bunkers",
                        "что_видно": "руины и лестницы убежищ",
                    }
                ],
                "единицы": [
                    {
                        "порядок": 1,
                        "тип": "действие",
                        "что_делает": "Бежит к убежищам",
                        "фон_код": "istvaan_ruins_bunkers__street",
                    }
                ],
            }
        }
    }
    path = tmp_path / "scene_logic.json"
    text = json.dumps(value, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")
    document = {"id": "file:scene_logic.json", "name": path.name,
                "path": str(path), "size": path.stat().st_size, "kind": "file"}
    project = SimpleNamespace(data_dir=tmp_path, meta={
        "gpt_operator_results": {key: {"resultPath": str(path)}},
    })
    monkeypatch.setattr(node_llm, "collect_node_llm_documents", lambda *_: [document])
    monkeypatch.setattr(node_llm, "_node_info", lambda *_: ("excel_gpt", "Логика"))
    monkeypatch.setattr(node_llm, "_document_text_for_table", lambda *_: text)
    result = node_llm._collect_node_tables(project, key, doc=None, full=True, with_refs=True)
    payload = result["payload"]
    assert [table["id"] for table in payload["tables"]] == ["сцены", "дочерние_фоны"]
    assert payload["tables"][0]["rows"][0]["фон"].startswith("Дочерний фон: улица")
    assert payload["tables"][1]["rows"][0]["код"] == "istvaan_ruins_bunkers__street"
    assert len(result["refs"]) == 2


def test_scene_numbers_sort_numerically_and_timeline_obeys_row_limit(monkeypatch):
    monkeypatch.setattr(node_tables, "MAX_ROWS", 3)
    result = node_tables.normalize_json({"сцены": {
        "10": {"таймлайн": [{"порядок": 1}]},
        "2": {"таймлайн": [{"порядок": i} for i in range(1, 5)]},
    }})
    table = result["tables"][0]
    assert [row["номер"] for row in table["rows"]] == ["2", "2", "2"]
    assert [row["таймлайн.порядок"] for row in table["rows"]] == [1, 2, 3]
    assert table["truncated"] is True
    assert any("показано 3 из 5" in warning for warning in result["warnings"])


def test_non_logic_scene_dictionary_keeps_parameter_contract():
    result = node_tables.normalize_json({"сцены": {"1": {"место": "двор"}}})
    assert result["tables"] == []
    assert result["params"][0]["key"] == "сцены.1"
