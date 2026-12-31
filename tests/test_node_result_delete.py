"""Удаление результата excel-GPT ноды из окна JSON без запуска ноды.

Регрессия: пользователь стирал JSON в редакторе и жал «Сохранить», но пустой
JSON отклонялся, отдельной кнопки удаления не было, а старые файлы и ссылки в
meta оставались. Ручка DELETE должна удалить файлы ноды, очистить meta и
вернуть её NodeRun в pending.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session as SyncSession
from sqlalchemy.pool import NullPool

from app.models import Base, Project
from app.settings import settings
from app.web.deps import get_session
from app.web.routers import node_llm

KEY = "n_excel_gpt_pk_dialogues"
SLUG = "result-delete-test"


def _graph() -> dict[str, Any]:
    return {
        "canvas_graph": {
            "nodes": [
                {
                    "id": KEY,
                    "type": "excel_gpt",
                    "data": {"label": "Диалоги"},
                }
            ]
        }
    }


@pytest.fixture
def studio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    db_path = tmp_path / "result-delete.db"
    sync_engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(sync_engine)

    data_dir = tmp_path / "videos" / SLUG
    up = data_dir / "excel_gpt_uploads" / KEY
    up.mkdir(parents=True)
    (up / "dialogues.json").write_text(
        json.dumps({"сцены": [{"номер": 1, "речь": "привет"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (up / "gpt_reply.txt").write_text("старый ответ модели", encoding="utf-8")

    meta = {
        **_graph(),
        "gpt_operator_results": {
            KEY: {"replyPreview": "старый ответ", "outputPaths": [str(up / "dialogues.json")]}
        },
        "excel_gpt_nodes": {
            KEY: {
                "lastReplyPath": str(up / "dialogues.json"),
                "uploadedFileNames": ["input.xlsx"],
            }
        },
        "excel_gpt_completed_keys": [KEY, "n_other"],
        "active_excel_gpt_node_key": KEY,
        "excel_gpt_stop_after_key": KEY,
    }

    with SyncSession(sync_engine) as session:
        project = Project(slug=SLUG, topic="тема", meta=meta)
        session.add(project)
        session.commit()
        project_id = int(project.id)
    sync_engine.dispose()

    async_engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", poolclass=NullPool)
    factory = async_sessionmaker(async_engine, expire_on_commit=False)

    async def _session() -> Any:
        async with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(node_llm.router, prefix="/api")
    app.dependency_overrides[get_session] = _session

    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            project_id=project_id,
            data_dir=data_dir,
            upload=up,
            db_path=db_path,
        )


def test_delete_result_removes_files_and_meta(studio: Any) -> None:
    response = studio.client.delete(
        f"/api/projects/{studio.project_id}/node-llm/{KEY}/result"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert "dialogues.json" in body["removed"]

    assert not (studio.upload / "dialogues.json").exists()
    assert not (studio.upload / "gpt_reply.txt").exists()

    docs = studio.client.get(
        f"/api/projects/{studio.project_id}/node-llm/{KEY}/documents"
    ).json()["documents"]
    assert [d["id"] for d in docs] == ["file:gpt_reply.txt"]
    assert docs[0]["exists"] is False

    read_engine = create_engine(f"sqlite:///{studio.db_path}")
    with SyncSession(read_engine) as session:
        project = session.get(Project, studio.project_id)
        meta = project.meta
        assert KEY not in (meta.get("gpt_operator_results") or {})
        cfg = (meta.get("excel_gpt_nodes") or {})[KEY]
        assert "lastReplyPath" not in cfg
        assert "lastReplyAt" not in cfg
        assert cfg["uploadedFileNames"] == ["input.xlsx"]
        assert meta["excel_gpt_completed_keys"] == ["n_other"]
        assert "active_excel_gpt_node_key" not in meta
        assert "excel_gpt_stop_after_key" not in meta
    read_engine.dispose()


def test_delete_result_rejects_non_excel_node(studio: Any) -> None:
    response = studio.client.delete(
        f"/api/projects/{studio.project_id}/node-llm/n_plan/result"
    )
    assert response.status_code == 400
    assert "excel-GPT" in response.json()["detail"]
