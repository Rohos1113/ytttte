import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, Frame, Project
from app.services.db_apply import ApplyOpsError
from app.services.plan_cinema import apply


@pytest.mark.parametrize("bad", ["['c01']", "c01,c02", None, ["c", "0", "1"], ["[", "'"], [None], [""]])
def test_invalid_roster_rejected(bad):
    with pytest.raises(ApplyOpsError, match="персонажи"):
        apply.validate_scene_participants(bad)


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["персонажи", "characters", "persons"])
async def test_real_db_preserves_list_across_repeated_mixed_ops(alias):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            project = Project(title="test", slug="test", topic="test")
            session.add(project)
            await session.flush()
            frame = Frame(project_id=project.id, number=1, uuid="test-frame", voiceover_text="", attrs={
                "источник": "pk", "characters": "old", "persons": "old",
            })
            session.add(frame)
            await session.flush()
            for _ in range(3):
                await apply.apply_plan_ops(session, project, [{
                    "frame_uuid": frame.uuid, "fields": {
                        alias: ["c01", "c02"],
                        "речь": {"тип": "нет", "реплики": []},
                        "meaning": "updated meaning",
                    },
                }])
                await session.commit()
                await session.refresh(frame)
                assert frame.meaning == "updated meaning"
                assert frame.attrs["речь"] == {"тип": "нет", "реплики": []}
                for key in ("персонажи", "characters", "persons"):
                    assert frame.attrs[key] == ["c01", "c02"]
                    assert isinstance(frame.attrs[key], list)
            with pytest.raises(ApplyOpsError):
                await apply.apply_plan_ops(session, project, [{
                    "frame_uuid": frame.uuid, "fields": {"персонажи": "['c01']", "meaning": "bad"},
                }])
            assert frame.meaning == "updated meaning"
            assert frame.attrs["персонажи"] == ["c01", "c02"]
    finally:
        await engine.dispose()
