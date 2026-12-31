"""Local spatial-passport gallery cards must enter the same check collector."""
import uuid
from unittest.mock import AsyncMock

from PIL import Image

from app.db import session_scope
from app.models import Artifact, ArtifactKind, Project, ProjectStatus
from app.services.node_sheet_check import collect_locations
from app.services.plan_cinema import locations_render


async def test_collect_uses_renderer_registry_before_background_entities(monkeypatch):
    async with session_scope() as session:
        project = Project(slug=f"check-passport-{uuid.uuid4().hex[:8]}", topic="t",
                          status=ProjectStatus.locations_ready, meta={})
        session.add(project)
        await session.flush()
        path = project.data_dir / "backgrounds" / "topdown" / "loc_hash.png"
        path.parent.mkdir(parents=True)
        Image.new("RGB", (20, 20)).save(path)
        session.add(Artifact(project_id=project.id, kind=ArtifactKind.location_reference,
                             uuid=uuid.uuid4().hex, path=str(path),
                             meta={"location_code": "loc_hash", "prompt": "actual prompt"}))
        await session.commit()
        registry = AsyncMock(return_value={"loc_hash": {
            "_spatial_passport": True, "место": "Дом", "описание": "Паспорт дома",
            "промт": "registry prompt",
        }})
        monkeypatch.setattr(locations_render, "load_locations", registry)
        units = await collect_locations(session, project)
        assert [unit.key for unit in units] == ["loc:loc_hash"]
        assert units[0].images == [path] and not units[0].missing
        assert units[0].prompt == "actual prompt"
        assert "Паспорт дома" in units[0].card
        registry.assert_awaited_once_with(session, project)
