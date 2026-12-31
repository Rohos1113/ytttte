"""Архивные персонажи не возвращаются в кэш excel_hero и счётчики."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base, Entity, Project
from app.services.db_v2 import archived_character_codes, entity_is_archived
from app.services.plan_cinema.apply import archive_characters_not_in


@pytest.fixture
async def mem_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    @asynccontextmanager
    async def _scope():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    monkeypatch.setattr("app.db.session_scope", _scope)
    yield _scope
    await engine.dispose()


@pytest.mark.asyncio
async def test_archive_characters_prunes_excel_hero_cache(mem_db) -> None:
    async with mem_db() as session:
        project = Project(
            slug=f"arch-{uuid.uuid4().hex[:8]}",
            topic="t",
            meta={
                "excel_hero": {
                    "characters": [
                        {"id": "c01", "name": "Первый", "look": "лицо"},
                        {"id": "c02", "name": "Старый дубль", "look": "лицо"},
                    ]
                }
            },
        )
        session.add(project)
        await session.flush()
        session.add_all(
            [
                Entity(
                    project_id=project.id,
                    type="character",
                    code="c01",
                    name="Первый",
                    sort_key=10.0,
                    attrs={"look": "лицо"},
                ),
                Entity(
                    project_id=project.id,
                    type="character",
                    code="c02",
                    name="Старый дубль",
                    sort_key=20.0,
                    attrs={"look": "лицо"},
                ),
            ]
        )
        await session.flush()

        archived = await archive_characters_not_in(session, project, {"c01"})

        assert archived == 1
        assert [c["id"] for c in project.meta["excel_hero"]["characters"]] == ["c01"]
        assert await archived_character_codes(session, project.id) == {"c02"}

        rows = (
            await session.execute(select(Entity).where(Entity.project_id == project.id))
        ).scalars().all()
        by_code = {e.code: e for e in rows}
        assert not entity_is_archived(by_code["c01"])
        assert entity_is_archived(by_code["c02"])

