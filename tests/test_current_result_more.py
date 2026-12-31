import pytest
from fastapi import HTTPException

from app.web.routers import node_llm
from tests.test_current_result import document, project


def test_missing_artifact_does_not_use_raw(tmp_path):
    raw = document(tmp_path, 'gpt_reply.txt', {'rows': [{'old': True}]})
    p = project(tmp_path, {'outputPaths': [raw['path'], str(tmp_path / 'shots.json')]})
    assert node_llm._current_table_document(p, 'n', [raw]) == []


def test_artifact_wins_over_raw_and_cache(tmp_path):
    raw = document(tmp_path, 'gpt_reply.txt', {'rows': [{'old': True}]})
    current = document(tmp_path, 'locations.json', {'locations': {}})
    cache = document(tmp_path, 'spatial-layout-v1.json', {})
    p = project(tmp_path, {'outputPaths': [raw['path'], cache['path'], current['path']]})
    assert node_llm._current_table_document(p, 'n', [raw, cache, current]) == [current]


def test_ambiguous_published_documents_are_not_guessed(tmp_path):
    a = document(tmp_path, 'one.json', {'rows': [{'id': 1}]})
    b = document(tmp_path, 'two.json', {'rows': [{'id': 2}]})
    p = project(tmp_path, {'outputPaths': [a['path'], b['path']]})
    assert node_llm._current_table_document(p, 'n', [a, b]) == []


def test_explicit_old_doc_cannot_bypass_current_result(tmp_path, monkeypatch):
    current = document(tmp_path, 'shots.json', {'ops': [{'id': 1}]})
    old = document(tmp_path, 'shots.before-fix.json', {'ops': [{'id': 99}]})
    monkeypatch.setattr(node_llm, 'collect_node_llm_documents', lambda *_: [current, old])
    monkeypatch.setattr(node_llm, '_node_info', lambda *_: ('excel_gpt', ''))
    with pytest.raises(HTTPException) as caught:
        node_llm._collect_node_tables(project(tmp_path), 'n', doc=old['id'], full=True)
    assert caught.value.status_code == 404
