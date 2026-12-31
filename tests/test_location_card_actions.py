"""Real HTTP card actions on a temporary database; no provider/network calls."""
from __future__ import annotations

import copy
import json
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.bots.outsee import GenerationResult
from app.models import Artifact, ArtifactKind, Base, Entity, Project, ProjectStatus
from app.services import outsee_retry
from app.services.plan_cinema import background_reference as reference
from app.services.plan_cinema import locations_render as locations
from app.web.deps import get_session
from app.web.routers.location_images import router


def png(size=(111, 61)):
    output = BytesIO()
    Image.new("RGB", size, "grey").save(output, format="PNG")
    return output.getvalue()


@pytest.mark.asyncio
async def test_card_http_crud_upload_and_explicit_one_regenerate_preserve_accepted_source(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    root = tmp_path / "project"
    monkeypatch.setattr(Project, "data_dir", property(lambda self: root))
    cfg = {"model_slug": "gpt-image-2", "aspect_slug": "16:9", "resolution_slug": "2K", "quality_slug": "medium"}
    monkeypatch.setattr(locations, "media_settings", lambda project: dict(cfg))
    monkeypatch.setattr(locations, "abort_if_cancelled", lambda project_id: None)
    calls = []
    async def draw(*args, **kwargs):
        calls.append(kwargs)
        assert kwargs["prompt"] == "EXPLICIT EDITED CARD PROMPT" and kwargs.get("validate_response", True) is True
        assert kwargs["preserve_prompt"] and kwargs["max_attempts_per_prompt"] == 1
        kwargs["out_path"].write_bytes(png((117, 61)))
        return GenerationResult(file_path=kwargs["out_path"], gen_id=None, raw_url="")
    generate = AsyncMock(side_effect=draw)
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", generate)
    async with factory() as session:
        project = Project(slug="card-actions-offline", topic="test", hero_mode="full_auto",
                          status=ProjectStatus.locations_ready, meta={"unrelated": "retain"})
        session.add(project)
        await session.flush()
        originals = {}
        source_rows = []
        for code in ("f16", "f17"):
            attrs = {"background_plan_version": 2, "location_id": "location-" + code, "source_key": "source-" + code,
                     "место": "Accepted " + code, "описание": "accepted description", "промт": "ACCEPTED " + code,
                     "виды": [{"id": "v01", "промт": "ACCEPTED CAMERA " + code}]}
            originals[code] = copy.deepcopy(attrs)
            session.add(Entity(project_id=project.id, type="background", code=code, name=attrs["место"], attrs=attrs))
            source_rows.append({"фон": code, "location_id": attrs["location_id"], "source_key": attrs["source_key"],
                                "паспорт": {"id": attrs["location_id"], "description": "accepted fixed geometry"},
                                "result": {"локация": {"промт": attrs["промт"]}, "виды": attrs["виды"]}})
        source = root / "excel_gpt_uploads/n_excel_gpt_pk_backgrounds/backgrounds-v2.json"
        source.parent.mkdir(parents=True)
        source.write_text(json.dumps({"локации": source_rows}), encoding="utf-8")
        source_bytes = source.read_bytes()
        await session.commit()
        app = FastAPI()
        app.include_router(router, prefix="/api")
        async def dependency():
            yield session
        app.dependency_overrides[get_session] = dependency
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            base = f"/api/projects/{project.id}/locations"
            response = await client.post(base, json={"name": "Новая локация", "description": "", "prompt": ""})
            assert response.status_code == 200, response.text
            local = response.json()["item"]
            assert local["is_local"] and local["editable"]["prompt"] == "" and not local["exists"]
            code = local["code"]
            response = await client.patch(base + "/" + code, json={"name": "Custom", "description": "Custom layout", "prompt": "LOCAL PROMPT"})
            assert response.status_code == 200 and response.json()["item"]["editable"]["prompt"] == "LOCAL PROMPT"
            assert not calls
            response = await client.post(base + "/f16/image", files={"file": ("custom.png", png(), "image/png")})
            assert response.status_code == 200, response.text
            previous = response.json()["item"]
            old_path = Path(previous["path"])
            old_bytes = old_path.read_bytes()
            assert previous["dimensions"] == [111, 61] and not calls
            consumer = reference.reference_info(project, {**originals["f16"], "location_code": "f16", "id": "f16"})
            assert consumer["ready"] and consumer["path"] == str(old_path)
            assert consumer["dimensions"] == [111, 61]
            response = await client.patch(base + "/f16", json={"name": "Renamed", "description": "Node-only description",
                                                                "prompt": "EXPLICIT EDITED CARD PROMPT"})
            edited = response.json()["item"]
            assert edited["editable"]["name"] == "Renamed" and edited["description"] == "Node-only description"
            assert edited["selected_prompt"] == "EXPLICIT EDITED CARD PROMPT"
            assert edited["prompt"] == previous["prompt"] and not calls
            # A rejected result must not satisfy an explicit regenerate click.
            attrs = (await locations.load_locations(session, project))["f16"]
            spec = locations.location_spec(project, attrs)
            rejected = spec["path"].with_name(spec["path"].stem + ".part.png.rejected")
            rejected.write_bytes(png((30, 20)))
            response = await client.post(base + "/f16/regenerate", json={})
            assert response.status_code == 200, response.text
            regenerated = response.json()["item"]
            assert len(calls) == 1 and regenerated["dimensions"] == [117, 61]
            assert regenerated["path"] != str(old_path) and regenerated["prompt"] == "EXPLICIT EDITED CARD PROMPT"
            assert old_path.read_bytes() == old_bytes and rejected.read_bytes() == png((30, 20))
            consumer = reference.reference_info(project, {**originals["f16"], "location_code": "f16", "id": "f16"})
            assert consumer["ready"] and consumer["path"] == regenerated["path"]
            assert consumer["prompt"] == "EXPLICIT EDITED CARD PROMPT" and consumer["dimensions"] == [117, 61]
            manifest = Path(consumer["manifest"])
            saved = json.loads(manifest.read_text(encoding="utf-8"))
            manifest.write_text(json.dumps({**saved, "source_key": "other-source"}), encoding="utf-8")
            with pytest.raises(ValueError, match="исходник"):
                reference.reference_info(project, {**originals["f16"], "location_code": "f16", "id": "f16"})
            manifest.write_text(json.dumps(saved), encoding="utf-8")
            response = await client.get(base)
            assert len(response.json()["items"]) == 3
            assert next(item for item in response.json()["items"] if item["code"] == "f16")["path"] == regenerated["path"]
            response = await client.post(base + "/" + code + "/image", files={"file": ("local.png", png(), "image/png")})
            assert response.status_code == 200 and response.json()["item"]["exists"]
            assert len(calls) == 1
            response = await client.delete(base + "/f16")
            assert response.status_code == 200 and response.json() == {"ok": True, "code": "f16"}
            result = (await client.get(base)).json()
            assert {item["code"] for item in result["items"]} == {"f17", code}
            assert old_path.read_bytes() == old_bytes and Path(regenerated["path"]).is_file()
            assert "f16" not in project.meta["published_location_references"]
            assert project.meta["location_reference_history"]
            assert (await client.patch(base + "/missing", json={"name": "x"})).status_code == 404
        entities = (await session.execute(select(Entity))).scalars().all()
        assert {entity.code: entity.attrs for entity in entities} == originals
        assert source.read_bytes() == source_bytes and project.meta["unrelated"] == "retain"
        artifacts = (await session.execute(select(Artifact))).scalars().all()
        assert len(artifacts) == 3 and all(artifact.kind == ArtifactKind.location_reference for artifact in artifacts)
        assert all((artifact.meta or {}).get("archived") for artifact in artifacts if artifact.meta["location_code"] == "f16")
    await engine.dispose()
