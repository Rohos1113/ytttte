"""Full background-node path on temporary files/DB and mocked HTTP only."""
from __future__ import annotations

import base64
import hashlib
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.bots import pay52_images
from app.models import Artifact, Base, Entity, Project, ProjectStatus
from app.orchestrator.steps import generate_backgrounds
from app.services import project_steps
from app.services.plan_cinema import background_reference as ref
from app.services.plan_cinema import backgrounds_render as render


def png(size=(2560, 1440)):
    stream = BytesIO()
    Image.new("RGB", size, "brown").save(stream, format="PNG")
    return stream.getvalue()


@pytest_asyncio.fixture
async def node(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(Project, "data_dir", property(lambda self: tmp_path / "project"))
    monkeypatch.setattr(render, "project_style", lambda project: ("test", "UNCHANGED MATERIAL STYLE", "test"))
    monkeypatch.setattr(pay52_images, "_headers", lambda **kwargs: {})
    async with factory() as session:
        project = Project(slug="offline-background-node", topic="test", hero_mode="full_auto",
            status=ProjectStatus.enrich_1_ready, image_generator="gpt_image_2", aspect_ratio="16_9",
            image_resolution="2k", image_quality="medium", meta={"auto_mode": False, "canvas_graph": {
                "nodes": [{"id": "n_backgrounds", "type": "backgrounds", "data": {
                    "modelId": "gpt-image-2.6-sunburst", "aspectRatio": "16:9",
                    "imageResolution": "2K", "imageQuality": "high"}}], "edges": []}})
        session.add(project)
        await session.flush()
        attrs = {"background_plan_version": 2, "location_id": "test-location", "source_key": "accepted",
            "location_topdown_required": True, "виды": [{"id": f"v{i:02d}", "промт": f"EMPTY ORIGINAL VIEW {i}"}
                for i in range(1, 6)], "место": "Test room", "промт": "One fixed room"}
        session.add(Entity(project_id=project.id, type="background", code="f18", name="Test room", attrs=attrs))
        await session.commit()
        artifact = project.data_dir / "excel_gpt_uploads/n_excel_gpt_pk_backgrounds/backgrounds-v2.json"
        artifact.parent.mkdir(parents=True)
        artifact.write_text(json.dumps({"локации": [{"фон": "f18", "location_id": "test-location",
            "source_key": "accepted", "паспорт": {"id": "test-location", "description": "Same fixed room"},
            "result": {"локация": {"промт": "ONE FIXED ROOM"}}}]}), encoding="utf-8")
        spec = ref.reference_spec(project, {**attrs, "id": "f18"})
        spec["path"].parent.mkdir(parents=True)
        original_claim = spec["path"].with_suffix(".attempt.json")
        original_claim.write_text(json.dumps({"prompt_sha256": spec["topdown_prompt_sha256"],
            "status": "old_failed_attempt"}), encoding="utf-8")
        yield SimpleNamespace(session=session, project=project, attrs=attrs, spec=spec,
            claim=original_claim, claim_bytes=original_claim.read_bytes(), artifact=artifact)
    await engine.dispose()


def mock_transport(monkeypatch, *, reject_reference=False):
    calls = []
    output = png()
    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def post(self, url, **kwargs):
            calls.append((url, kwargs))
            if reject_reference and url.endswith("/generations"):
                return httpx.Response(400, text="provider refused reference")
            return httpx.Response(200, json={"quality": "high", "size": "2560x1440", "data": [
                {"b64_json": base64.b64encode(output).decode()}]})
    monkeypatch.setattr(pay52_images.httpx, "AsyncClient", Client)
    return calls


@pytest.mark.asyncio
async def test_manual_node_run_recovers_f18_once_and_completes_all_sheets(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    source_before = node.artifact.read_bytes()
    ref.set_reference_retry_run(node.project, explicit_ui_start=True)
    nonce = node.project.meta["background_reference_retry_run"]
    await generate_backgrounds.run(node.session, node.project)
    assert node.project.status == ProjectStatus.backgrounds_ready
    assert "background_reference_retry_run" not in node.project.meta
    assert "background_render_failures" not in node.project.meta
    assert len(calls) == 3  # one canonical sample + two sheets, no rewrite/retry.
    assert calls[0][0].endswith("/images/generations")
    assert len(list(node.spec["path"].parent.glob(f"*.retry-{nonce}.attempt.json"))) == 1
    reference_bytes = node.spec["path"].read_bytes()
    for url, payload in calls[1:]:
        assert url.endswith("/images/edits")
        data = payload["data"]
        assert data["model"] == "gpt-image-2.6-sunburst"
        assert data["size"] == "2560x1440" and data["quality"] == "high"
        assert "OUTPUT FORMAT" not in data["prompt"] and "2560" not in data["prompt"]
        assert "2x2 grid" in data["prompt"]
        assert "EVERY reference object that falls within that panel's camera view" in data["prompt"]
        assert payload["files"][0][1][1] == reference_bytes
    assert "EMPTY ORIGINAL VIEW 5" in calls[2][1]["data"]["prompt"]
    assert "Repeat PANEL 1 exactly" in calls[2][1]["data"]["prompt"]
    assert node.claim.read_bytes() == node.claim_bytes
    assert node.artifact.read_bytes() == source_before
    entities = (await node.session.execute(select(Entity).where(Entity.project_id == node.project.id))).scalars().all()
    assert len(entities) == 1 and entities[0].attrs == node.attrs
    assert len((await node.session.execute(select(Artifact))).scalars().all()) == 3
    hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (node.project.data_dir / "backgrounds").rglob("*.png")}
    await generate_backgrounds.run(node.session, node.project)
    assert len(calls) == 3  # same complete node is idempotent.
    assert all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in hashes.items())


@pytest.mark.asyncio
async def test_auto_mode_cannot_retry_old_f18_claim_or_fake_success(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    ref.set_reference_retry_run(node.project, explicit_ui_start=False)
    node.project.meta = {**node.project.meta, "auto_mode": True}
    with pytest.raises(RuntimeError, match="Фоны не завершены"):
        await generate_backgrounds.run(node.session, node.project)
    assert not calls
    assert node.project.status == ProjectStatus.enrich_1_ready
    assert node.project.meta["background_render_failures"]["codes"] == ["f18", "f18-s02"]
    assert node.claim.read_bytes() == node.claim_bytes


@pytest.mark.asyncio
async def test_failed_reference_one_post_per_manual_click_not_per_sheet(node, monkeypatch):
    calls = mock_transport(monkeypatch, reject_reference=True)
    ref.set_reference_retry_run(node.project, explicit_ui_start=True)
    run_id = node.project.meta["background_reference_retry_run"]
    for _ in range(2):
        await render.render_missing(node.session, node.project, reference_retry_run=run_id)
    assert len(calls) == 1
    assert node.project.meta["background_render_failures"]["codes"] == ["f18", "f18-s02"]
    ref.set_reference_retry_run(node.project, explicit_ui_start=True)
    await render.render_missing(node.session, node.project,
        reference_retry_run=node.project.meta["background_reference_retry_run"])
    assert len(calls) == 2
    assert node.claim.read_bytes() == node.claim_bytes


@pytest.mark.asyncio
async def test_fresh_reference_failure_does_not_get_second_post_for_same_click(node, monkeypatch):
    assert node.claim.resolve().parent == node.spec["path"].resolve().parent
    node.claim.unlink()  # Only the temporary fixture's seeded claim.
    calls = mock_transport(monkeypatch, reject_reference=True)
    ref.set_reference_retry_run(node.project, explicit_ui_start=True)
    run_id = node.project.meta["background_reference_retry_run"]
    for _ in range(2):
        await render.render_missing(node.session, node.project, reference_retry_run=run_id)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_same_click_cannot_retry_after_media_change(node, monkeypatch):
    import copy

    calls = mock_transport(monkeypatch, reject_reference=True)
    ref.set_reference_retry_run(node.project, explicit_ui_start=True)
    run_id = node.project.meta["background_reference_retry_run"]
    await render.render_missing(node.session, node.project, reference_retry_run=run_id)
    meta = copy.deepcopy(node.project.meta)
    meta["canvas_graph"]["nodes"][0]["data"]["imageQuality"] = "low"
    node.project.meta = meta
    await render.render_missing(node.session, node.project, reference_retry_run=run_id)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_explicit_human_click_allows_retry_even_with_auto_toggle_on(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    node.project.meta = {**node.project.meta, "auto_mode": True}
    ref.set_reference_retry_run(node.project, explicit_ui_start=True)
    await generate_backgrounds.run(node.session, node.project)
    assert len(calls) == 3
    assert node.project.status == ProjectStatus.backgrounds_ready


@pytest.mark.asyncio
async def test_real_manual_start_arms_one_reference_run_without_provider_calls(node, monkeypatch):
    from app.services import (
        mass_factory,
        pipeline_worker,
        project_control,
        run_sync,
        sidebar_layout,
        step_cancel,
        xlsx_flow_locks,
    )
    calls = mock_transport(monkeypatch)
    monkeypatch.setattr(mass_factory, "assert_not_factory_template_for_generation", lambda *a: None)
    monkeypatch.setattr(mass_factory, "mass_parent_id", lambda *a: None)
    monkeypatch.setattr(project_control, "clear_user_stop_gate", lambda *a, **k: None)
    monkeypatch.setattr(project_control, "clear_auto_await_manual_start", lambda *a: None)
    monkeypatch.setattr(sidebar_layout, "clear_gen_queue_halted", lambda **k: None)
    monkeypatch.setattr(step_cancel, "kill_active_generation", lambda *a, **k: None)
    monkeypatch.setattr(xlsx_flow_locks, "clear_xlsx_flow_locks", lambda *a: None)
    monkeypatch.setattr(project_steps, "clear_stop", lambda *a: None)
    monkeypatch.setattr(project_steps, "clear_step_outputs_for_rerun", AsyncMock(return_value={}))
    monkeypatch.setattr(run_sync, "prepare_node_for_step_start", AsyncMock())
    monkeypatch.setattr(pipeline_worker, "wake_worker", lambda: None)
    await project_steps.start_step(node.session, node.project, "bg", node_key="n_backgrounds", explicit_ui_start=True)
    assert len(node.project.meta["background_reference_retry_run"]) == 32
    assert not calls
    await generate_backgrounds.run(node.session, node.project)
    assert len(calls) == 3 and node.project.status == ProjectStatus.backgrounds_ready
