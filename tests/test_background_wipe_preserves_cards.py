from pathlib import Path

import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, Entity, Frame, FrameStatus, Project, ProjectStatus
from app.services.reset_step import clear_step_outputs_for_rerun


@pytest_asyncio.fixture
async def session(tmp_path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'wipe.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        yield db
    await engine.dispose()


async def test_background_image_wipe_preserves_text_cards(session, tmp_path, monkeypatch):
    monkeypatch.setattr(Project, "data_dir", property(lambda self: tmp_path / "project"))
    project = Project(slug="wipe-bg", topic="t", hero_mode="full_auto", status=ProjectStatus.new)
    session.add(project)
    await session.flush()
    session.add_all(
        [
            Entity(
                project_id=project.id,
                type="background",
                code=f"f{i:02d}",
                name=f"Место {i}",
                attrs={"описание": "текстовая карточка", "фон": f"f{i:02d}"},
            )
            for i in range(1, 4)
        ]
    )
    frame = Frame(
        project_id=project.id,
        number=1,
        voiceover_text="",
        status=FrameStatus.planned,
        attrs={"фон": "f01", "фон_код": "f01", "место": "комната"},
    )
    session.add(frame)
    await session.commit()
    (project.data_dir / "backgrounds").mkdir(parents=True)
    (project.data_dir / "backgrounds" / "f01.png").write_bytes(b"old")

    summary = await clear_step_outputs_for_rerun(session, project, "bg", force_wipe=True)
    result = summary["bg"]
    await session.commit()
    cards = (
        (await session.execute(select(Entity).where(Entity.project_id == project.id))).scalars().all()
    )

    assert result["force_redraw"] is True
    assert result["cards_archived"] == 0
    assert len(cards) == 3
    assert all(not (card.attrs or {}).get("archived") for card in cards)
    assert all(card.attrs["описание"] == "текстовая карточка" for card in cards)
    await session.refresh(frame)
    assert frame.attrs == {"фон": "f01", "фон_код": "f01", "место": "комната"}
    assert not (project.data_dir / "backgrounds" / "f01.png").exists()
