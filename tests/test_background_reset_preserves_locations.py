"""Background resets must not delete separately-owned canonical Locations outputs."""
from __future__ import annotations

import copy
import json
from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    Artifact,
    ArtifactKind,
    Base,
    NodeRun,
    NodeRunStatus,
    Project,
    ProjectStatus,
    Workflow,
    WorkflowRun,
)
from app.services.reset_step import wipe_background_outputs


def image_bytes() -> bytes:
    output = BytesIO()
    Image.new("RGB", (32, 18), "grey").save(output, format="PNG")
    return output.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("set_force_redraw", [True, False], ids=["bg", "pk_backgrounds"])
async def test_background_reset_preserves_all_location_outputs_and_archives_nested_backgrounds(
    tmp_path, monkeypatch, set_force_redraw,
):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'reset.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    root = tmp_path / "project"
    monkeypatch.setattr(Project, "data_dir", property(lambda self: root))
    originals = {}
    async with factory() as session:
        project = Project(slug="bg-reset-offline", topic="test", hero_mode="full_auto",
                          status=ProjectStatus.locations_ready, meta={"background_style": "old",
                          "background_render_failures": {"f1": "old error"}, "unrelated": "retain"})
        workflow = Workflow(name="test")
        session.add_all([project, workflow])
        await session.flush()
        run = WorkflowRun(project_id=project.id, workflow_id=workflow.id)
        session.add(run)
        await session.flush()
        node = NodeRun(workflow_run_id=run.id, node_key="n_locations", node_type="locations",
                       status=NodeRunStatus.done, progress=100, meta={"loc": "retain"})
        session.add(node)
        refs = {}
        location_uuids = set()
        for index in range(11):
            # Both owner tags must protect files even outside topdown; the
            # remaining nine cover legacy topdown artifacts without metadata.
            path = root / "backgrounds" / (f"owner-location-{index}.png" if index < 2
                                           else f"topdown/f{index + 16}-sample.png")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(image_bytes())
            manifest = path.with_suffix(".json")
            manifest.write_text(json.dumps({"location_code": f"f{index + 16}"}), encoding="utf-8")
            originals[path] = path.read_bytes()
            originals[manifest] = manifest.read_bytes()
            meta = {"manifest": str(manifest)}
            if index == 0:
                meta["owner_node_type"] = "locations"
            if index == 1:
                meta["purpose"] = "canonical_location_topdown_sample"
            uuid = f"location-{index}"
            location_uuids.add(uuid)
            session.add(Artifact(project_id=project.id, kind=ArtifactKind.background_reference,
                                 uuid=uuid, path=str(path), meta=meta))
            refs[f"f{index + 16}"] = {"path": str(path), "manifest": str(manifest)}
        location_meta = {"published_location_references": refs,
                         "location_render_progress": {"state": "ready", "run_id": "accepted-run"},
                         "location_render_failures": {"codes": [], "errors": {}}}
        project.meta = {**project.meta, **copy.deepcopy(location_meta)}
        bg_paths = []
        for name in ("f1.png", "nested/f2.png"):
            path = root / "backgrounds" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(image_bytes())
            bg_paths.append(path)
            session.add(Artifact(project_id=project.id, kind=ArtifactKind.background_reference,
                                 uuid="bg-" + path.stem, path=str(path), meta={"owner_node_type": "backgrounds"}))
        sidecar = bg_paths[0].with_suffix(".json")
        sidecar.write_text('{"background":"old"}', encoding="utf-8")
        await session.commit()

        stats = await wipe_background_outputs(session, project, set_force_redraw=set_force_redraw)
        await session.commit()
        assert stats["artifacts"] == 2
        assert all(not path.exists() for path in [*bg_paths, sidecar])
        assert all(path.read_bytes() == before for path, before in originals.items())
        remaining = (await session.execute(select(Artifact))).scalars().all()
        assert {artifact.uuid for artifact in remaining} == location_uuids
        for key, value in location_meta.items():
            assert project.meta[key] == value
        assert project.meta["unrelated"] == "retain"
        assert "background_style" not in project.meta and "background_render_failures" not in project.meta
        assert bool(project.meta.get("backgrounds_force_redraw")) == set_force_redraw
        await session.refresh(node)
        assert node.status == NodeRunStatus.done and node.progress == 100 and node.meta == {"loc": "retain"}
        # The nested artifact was not in backgrounds/*, but its bytes must be
        # archived before deletion, just like directly stored background PNGs.
        backups = list((root / "old" / "backgrounds").rglob("*"))
        assert any(path.is_file() and path.name.endswith("f2.png") and path.read_bytes() == image_bytes()
                   for path in backups)
        assert any(path.is_file() and path.name.endswith("f1.json") for path in backups)
    await engine.dispose()
