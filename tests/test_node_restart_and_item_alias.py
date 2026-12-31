"""Regression tests for manual node restart and item-reference aliases."""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Artifact, ArtifactKind, Base, Entity, Project, ProjectStatus
from app.orchestrator.steps import generate_items
from app.services import step_cancel
from app.services.project_steps import manual_start_is_busy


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


def test_manual_start_is_busy_while_old_advance_is_alive(monkeypatch):
    project = SimpleNamespace(id=7, status=ProjectStatus.image_prompts_ready)
    monkeypatch.setattr(step_cancel, "is_advance_active", lambda _pid: True)
    assert manual_start_is_busy(project, "items") is True
    monkeypatch.setattr(step_cancel, "is_advance_active", lambda _pid: False)
    assert manual_start_is_busy(project, "items") is False


@pytest.mark.asyncio
async def test_item_aliases_use_prop_name_not_index(mem_db):
    async with mem_db() as session:
        project = Project(
            slug=f"alias-{uuid.uuid4().hex[:8]}",
            topic="t",
            status=ProjectStatus.items_ready,
            meta={},
            item_descriptions=[],
        )
        session.add(project)
        await session.flush()
        items_dir = project.data_dir / "items"
        items_dir.mkdir(parents=True, exist_ok=True)
        session.add_all([
            Entity(project_id=project.id, type="prop", code="p02", name="Экран"),
            Entity(project_id=project.id, type="prop", code="p05", name="Баржа"),
        ])
        # Нарочно переставляем индексы: связь задаёт имя в описании, а не N.
        for index, description, content in (
            (2, "Баржа — корпус и мостик", b"barge" * 20),
            (5, "Экран — светящаяся панель", b"screen" * 20),
        ):
            path = items_dir / f"predmet{index}_{uuid.uuid4().hex[:8]}.png"
            path.write_bytes(content)
            session.add(Artifact(
                project_id=project.id,
                kind=ArtifactKind.item_reference,
                uuid=uuid.uuid4().hex,
                path=str(path),
                meta={
                    "item_index": index,
                    "item_id": f"predmet{index}",
                    "description": description,
                },
            ))
        await session.flush()
        published = await generate_items._publish_item_aliases(session, project)
        assert published == 2
        assert (items_dir / "p02.png").read_bytes() == b"screen" * 20
        assert (items_dir / "p05.png").read_bytes() == b"barge" * 20
