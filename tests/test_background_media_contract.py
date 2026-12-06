import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.services import outsee_retry
from app.services.plan_cinema import background_reference as ref
from app.services.plan_cinema import backgrounds_render as render


def project_reference(tmp_path, monkeypatch):
    project = SimpleNamespace(id=4, data_dir=tmp_path)
    attrs = {"id": "f16", "location_id": "house", "source_key": "accepted"}
    path = tmp_path / "excel_gpt_uploads/n_excel_gpt_pk_backgrounds/backgrounds-v2.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"локации": [{"фон": "f16", "location_id": "house",
        "source_key": "accepted", "паспорт": {"id": "house", "description": "Fixed room"},
        "result": {"локация": {"промт": "Same fixed room"}}}]}), encoding="utf-8")
    cfg = {"model_slug": "gpt-image-2", "aspect_slug": "3:2", "resolution_slug": "2K", "quality_slug": "medium"}
    monkeypatch.setattr(render, "project_style", lambda p: ("same", "same style", "test"))
    monkeypatch.setattr(render, "_background_media_settings", lambda p: dict(cfg))
    return project, attrs, cfg


@pytest.mark.asyncio
async def test_switch_model_aspect_quality_reuses_canonical_reference(tmp_path, monkeypatch):
    project, attrs, cfg = project_reference(tmp_path, monkeypatch)
    spec = ref.reference_spec(project, attrs)
    spec["path"].parent.mkdir(parents=True)
    Image.new("RGB", (64, 48), "brown").save(spec["path"])
    digest = hashlib.sha256(spec["path"].read_bytes()).hexdigest()
    saved = {k: v for k, v in spec.items() if k not in {"path", "manifest"}}
    saved["image_sha256"] = digest
    spec["manifest"].write_text(json.dumps(saved), encoding="utf-8")
    cfg.update(model_slug="gpt-image-2.6-sunburst", aspect_slug="16:9", quality_slug="high")
    assert ref.reference_spec(project, attrs)["key"] != spec["key"]
    draw = AsyncMock(side_effect=AssertionError("No new paid reference"))
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", draw)
    result = await ref.ensure_reference(None, project, attrs)
    assert result["ready"] and result["key"] == spec["key"]
    assert result["sha256"] == digest
    assert result["path"] == str(spec["path"])
    draw.assert_not_awaited()


@pytest.mark.asyncio
async def test_switch_media_does_not_retry_failed_reference(tmp_path, monkeypatch):
    project, attrs, cfg = project_reference(tmp_path, monkeypatch)
    spec = ref.reference_spec(project, attrs)
    spec["path"].parent.mkdir(parents=True)
    spec["path"].with_suffix(".attempt.json").write_text(json.dumps({
        "prompt_sha256": spec["topdown_prompt_sha256"], "status": "submitted_once"}), encoding="utf-8")
    cfg.update(model_slug="gpt-image-2.6-sunburst", aspect_slug="16:9")
    draw = AsyncMock(side_effect=AssertionError("No hidden retry"))
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", draw)
    with pytest.raises(ValueError, match="ручное ▶"):
        await ref.ensure_reference(None, project, attrs)
    draw.assert_not_awaited()


@pytest.mark.parametrize("key,value", [("model_slug", "other-model"), ("aspect_slug", "9:16"),
    ("resolution_slug", "1K"), ("quality_slug", "high")])
def test_all_media_settings_participate_in_fingerprint(key, value):
    cfg = {"model_slug": "gpt-image-2.6-sunburst", "aspect_slug": "16:9", "resolution_slug": "2K", "quality_slug": "medium"}
    before = render.prompt_fingerprint("same prompt", "same style", {"sha256": "same"}, cfg)
    assert before != render.prompt_fingerprint("same prompt", "same style", {"sha256": "same"}, {**cfg, key: value})


@pytest.mark.asyncio
async def test_changed_quality_redraws_then_skips_without_losing_cards(tmp_path, monkeypatch):
    from app.services.plan_cinema import apply

    project = SimpleNamespace(id=4, data_dir=tmp_path, meta={})
    cfg = {"model_slug": "gpt-image-2.6-sunburst", "aspect_slug": "16:9", "resolution_slug": "2K", "quality_slug": "medium"}
    attrs = {"background_plan_version": 2, "виды": [{"id": "v01", "промт": "original view"}], "место": "House"}
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={"f16": attrs}))
    monkeypatch.setattr(render, "project_style", lambda p: ("", "", ""))
    monkeypatch.setattr(render, "_background_media_settings", lambda p: dict(cfg))
    artifacts = []
    async def record(session, project, *, code, path, extra):
        artifacts[:] = [SimpleNamespace(meta={"background": code, **extra})]
    async def draw(session, project, *, code, **kwargs):
        path = render.background_path(project, code)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"image" * 20)
        return path
    mocked_draw = AsyncMock(side_effect=draw)
    monkeypatch.setattr(render, "record_artifact", record)
    monkeypatch.setattr(render, "render_one", mocked_draw)
    session = SimpleNamespace(execute=AsyncMock(side_effect=lambda query: SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: list(artifacts)))))
    assert await render.render_missing(session, project) == (1, 0)
    assert await render.render_missing(session, project) == (0, 1)
    cfg["quality_slug"] = "high"
    assert await render.render_missing(session, project) == (1, 0)
    assert await render.render_missing(session, project) == (0, 1)
    assert mocked_draw.await_count == 2
    assert artifacts[0].meta["media_settings"]["quality_slug"] == "high"
    assert attrs["виды"] == [{"id": "v01", "промт": "original view"}]
