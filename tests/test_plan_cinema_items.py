"""Нода ``pk_items`` пишет описания предметов для генерации картинок."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base, Entity, Project, ProjectStatus
from app.services.plan_cinema import nodes


@pytest.fixture
async def mem_db(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    from app import settings as app_settings

    monkeypatch.setattr(app_settings.settings, "data_dir", tmp_path / "data")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    @asynccontextmanager
    async def _scope():
        async with factory() as session:
            yield session

    yield _scope
    await engine.dispose()


@pytest.mark.asyncio
async def test_run_items_writes_descriptions_and_prop_registry(mem_db, monkeypatch):
    scenes = {
        "план_с_номерами": "P1: Лоргар читает послание.",
        "сцены": [
            {
                "номер": 1,
                "предметы": ["послание Императора"],
                "сцена": "Лоргар читает послание Императора.",
            },
            {
                "номер": 2,
                "предметы": ["клинок"],
                "сцена": "Эреб достаёт клинок.",
            },
        ],
    }
    captured: dict[str, str] = {}

    def fake_render(master, **context):
        captured.update({key: str(value) for key, value in context.items()})
        return "PROMPT"

    async def fake_ask(_project, _node_key, _prompt, _accompanying):
        return {
            "предметы": [
                {
                    "название": "послание Императора",
                    "описание": "свёрнутый лист пергамента с золотой печатью, по краям потёртый",
                    "кадры": ["сцена 1"],
                },
                {
                    "название": "клинок",
                    "описание": "тёмный металлический клинок с гнилостным узором на лезвии",
                    "кадры": ["сцена 2"],
                },
            ]
        }

    monkeypatch.setattr(nodes, "_require_scenes_artifact", lambda _project: scenes)
    monkeypatch.setattr(nodes, "_read_master", lambda *a, **k: "MASTER")
    monkeypatch.setattr(nodes, "_render", fake_render)
    monkeypatch.setattr(nodes, "_ask_json", fake_ask)

    async with mem_db() as session:
        project = Project(
            slug=f"items-{uuid.uuid4().hex[:8]}",
            topic="тест",
            status=ProjectStatus.enriching_1,
            meta={"source_mode": "plan"},
        )
        session.add(project)
        await session.flush()

        result = await nodes._run_items(
            session, project, node_key="n_excel_gpt_pk_items"
        )

        assert captured["ПЛАН_С_НОМЕРАМИ"] == scenes["план_с_номерами"]
        assert "клинок" in captured["СЦЕНЫ"]
        assert project.item_descriptions == [
            "послание Императора — свёрнутый лист пергамента с золотой печатью, по краям потёртый",
            "клинок — тёмный металлический клинок с гнилостным узором на лезвии",
        ]
        rows = (
            (
                await session.execute(
                    select(Entity)
                    .where(
                        Entity.project_id == project.id,
                        Entity.type == "prop",
                    )
                    .order_by(Entity.code)
                )
            )
            .scalars()
            .all()
        )
        assert [(row.code, row.name) for row in rows] == [
            ("p01", "послание Императора"),
            ("p02", "клинок"),
        ]
        assert rows[1].attrs["description"] == "тёмный металлический клинок с гнилостным узором на лезвии"
        assert rows[1].attrs["кадры"] == ["сцена 2"]
        assert "предметы: 2 записей" in result.reply_text


def test_logic_item_registry_uses_item_name_not_description():
    from types import SimpleNamespace

    project = SimpleNamespace(
        item_descriptions=["клинок — тёмный металлический клинок с узором"]
    )
    scenes = [{"предметы": ["клинок"]}]
    assert nodes._logic_item_registry(project, scenes) == [
        {"код": "p01", "название": "клинок"}
    ]


@pytest.mark.asyncio
async def test_run_items_rejects_empty_answer_when_scenes_have_props(mem_db, monkeypatch):
    scenes = {
        "план_с_номерами": "P1",
        "сцены": [{"номер": 1, "предметы": ["клинок"], "сцена": "Эреб достаёт клинок."}],
    }

    async def fake_ask(_project, _node_key, _prompt, _accompanying):
        return {"предметы": []}

    monkeypatch.setattr(nodes, "_require_scenes_artifact", lambda _project: scenes)
    monkeypatch.setattr(nodes, "_read_master", lambda *a, **k: "MASTER")
    monkeypatch.setattr(nodes, "_render", lambda master, **context: "PROMPT")
    monkeypatch.setattr(nodes, "_ask_json", fake_ask)

    async with mem_db() as session:
        project = Project(
            slug=f"items-{uuid.uuid4().hex[:8]}",
            topic="тест",
            status=ProjectStatus.enriching_1,
            meta={"source_mode": "plan"},
        )
        session.add(project)
        await session.flush()

        with pytest.raises(RuntimeError, match="ответ без предметов"):
            await nodes._run_items(session, project, node_key="n_excel_gpt_pk_items")
        assert project.item_descriptions == []
