from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Artifact, ArtifactKind, Base, Project
from app.services.plan_cinema.backgrounds_render import prune_backgrounds


@pytest.mark.asyncio
async def test_pruning_backgrounds_keeps_canonical_location_results(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(Project, "data_dir", property(lambda self: tmp_path / "project"))
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        project = Project(slug="prune-owner", topic="test", meta={"published_location_references": {"f16": {"key": "kept"}}})
        session.add(project)
        await session.flush()
        folder = project.data_dir / "backgrounds"
        (folder / "topdown").mkdir(parents=True)
        background = folder / "f16.png"
        background.write_bytes(b"background")
        retained = []
        for index, metadata in enumerate([
            {"owner_node_type": "locations"},
            {"purpose": "canonical_location_topdown_sample"},
            {},
        ]):
            path = folder / "topdown" / f"f16-variant{index}.png"
            path.write_bytes(f"location-{index}".encode())
            artifact = Artifact(project_id=project.id, kind=ArtifactKind.background_reference,
                uuid=f"location-{index}", path=str(path), meta={"background": f"f16-location-{index}", **metadata})
            session.add(artifact)
            retained.append(artifact)
        session.add(Artifact(project_id=project.id, kind=ArtifactKind.background_reference,
            uuid="rendered-background", path=str(background), meta={"background": "f16"}))
        await session.commit()
        before = dict(project.meta)
        result = await prune_backgrounds(session, project, [])
        await session.commit()
        remaining = (await session.execute(select(Artifact))).scalars().all()
        assert {artifact.uuid for artifact in remaining} == {artifact.uuid for artifact in retained}
        assert all(Path(artifact.path).is_file() for artifact in retained)
        assert not background.exists()
        assert result["artifacts_removed"] == 1
        assert project.meta == before
    await engine.dispose()
