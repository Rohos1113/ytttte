import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import backgrounds_render as render
from app.services.plan_cinema.background_sheets import expand_sheets, location_sheets


def card(n=8):
    return {"background_plan_version": 2, "место": "Дом", "source_key": "accepted",
            "виды": [{"id": f"v{i:02}", "промт": f"Explicit empty view {i}. " + "detail " * 180 + f"END_VIEW_{i}"}
                      for i in range(1, n + 1)]}


def test_eight_views_two_sheets_keep_source_and_all_prompt_tails(monkeypatch):
    attrs = card()
    before = copy.deepcopy(attrs)
    rows = location_sheets("f16", attrs)
    assert [row["code"] for row in rows] == ["f16", "f16-s02"]
    assert rows[1]["attrs"]["source_view_ids"] == ["v05", "v06", "v07", "v08"]
    assert attrs == before
    monkeypatch.setattr(render, "project_style", lambda p: ("test", "same selected visual style", "test"))
    for idx, row in enumerate(rows):
        info = render.build_background_prompt(SimpleNamespace(), row["attrs"])
        assert not info["trimmed"] and info["preserve_prompt"]
        for i in range(1 + idx * 4, 5 + idx * 4):
            # Every accepted view's full prompt survives into its sheet panel.
            assert f"view v{i:02d}" in info["prompt"]
            assert f"Explicit empty view {i}." in info["prompt"]
            assert f"END_VIEW_{i}" in info["prompt"]
        assert "standing figures" not in info["prompt"]
        assert "same light and time" not in info["prompt"]


@pytest.mark.parametrize("n", [1, 2, 3, 5, 6, 7, 9])
def test_short_sheet_repeats_last_real_view_only(n):
    rows = location_sheets("f16", card(n))
    assert len(rows) == (n + 3) // 4
    panels = rows[-1]["attrs"]["sheet_panels"]
    assert len(panels) == 4 and panels[-1]["view_id"] == f"v{n:02}"
    assert sum(p["repeated_padding"] for p in panels) == (4 - n % 4) % 4


def test_legacy_and_invalid_views():
    assert expand_sheets({"f01": {"промт": "legacy"}}) == {"f01": {"промт": "legacy"}}
    with pytest.raises(ValueError):
        location_sheets("f16", {"background_plan_version": 2, "виды": []})


@pytest.mark.asyncio
async def test_sheet_transport_preserves_long_prompt_without_compression(monkeypatch, tmp_path):
    from app.bots import pay52_images
    from app.bots.outsee import GenerationResult
    from app.services import media_route, outsee_retry

    sent = AsyncMock(return_value=GenerationResult(file_path=tmp_path / "sheet.png", gen_id=None, raw_url=""))
    monkeypatch.setattr(media_route, "image_provider_for", lambda slug: "pay52")
    monkeypatch.setattr(pay52_images, "generate_image", sent)
    compress = AsyncMock(side_effect=AssertionError("sheet must not be truncated"))
    monkeypatch.setattr(outsee_retry, "_prepare_prompt_for_outsee", compress)
    prompt = "FULL_PANEL_DETAILS " * 1000
    await outsee_retry.generate_image_with_retries(None, None, prompt=prompt,
        out_path=tmp_path / "sheet.png", max_attempts_per_prompt=1,
        gpt_rewrite=False, preserve_prompt=True, model_slug="gpt-image-2")
    assert sent.await_args.args[0] == prompt
    assert sent.await_args.kwargs["moderation_retry"] is False
    compress.assert_not_awaited()


@pytest.mark.asyncio
async def test_provider_moderation_does_not_resend_sheet(monkeypatch, tmp_path):
    from app.bots import pay52_images

    post = AsyncMock(return_value=(b"", ""))
    monkeypatch.setattr(pay52_images, "_post_once", post)
    with pytest.raises(RuntimeError, match="модерация отклонила промт"):
        await pay52_images.generate_image("exact full sheet", tmp_path / "sheet.png", moderation_retry=False)
    assert post.await_count == 1


@pytest.mark.asyncio
async def test_render_only_two_sheets_then_skip_unchanged(monkeypatch, tmp_path):
    from app.services.plan_cinema import apply

    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={"f16": card()}))
    monkeypatch.setattr(render, "project_style", lambda p: ("", "", ""))
    artifacts = []
    async def record(session, project, *, code, path, extra):
        artifacts.append(SimpleNamespace(meta={"background": code, **extra}))
    monkeypatch.setattr(render, "record_artifact", record)
    async def draw(session, project, *, code, prompt, **kwargs):
        assert kwargs["preserve_prompt"]
        path = render.background_path(project, code)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"image" * 20)
        return path
    draw_mock = AsyncMock(side_effect=draw)
    monkeypatch.setattr(render, "render_one", draw_mock)
    class Session:
        commit = AsyncMock()

        async def execute(self, query):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: artifacts))
    project = SimpleNamespace(id=4, data_dir=tmp_path, meta={})
    assert await render.render_missing(Session(), project, only=["f16", "f16-s02"]) == (2, 0)
    assert await render.render_missing(Session(), project, only=["f16", "f16-s02"]) == (0, 2)
    assert draw_mock.await_count == 2
    assert [a.meta["background"] for a in artifacts] == ["f16", "f16-s02"]


@pytest.mark.asyncio
async def test_api_list_and_prompt_resolve_second_sheet(monkeypatch, tmp_path):
    from fastapi import HTTPException

    from app.services.plan_cinema import apply
    from app.web.routers import project_ops

    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={"f16": card()}))
    monkeypatch.setattr(render, "project_style", lambda p: ("", "", ""))
    monkeypatch.setattr(render, "style_state", lambda p: {})
    project = SimpleNamespace(id=4, data_dir=tmp_path, meta={})
    session = SimpleNamespace(get=AsyncMock(return_value=project))
    result = await project_ops.list_background_images(4, session=session)
    assert [i["code"] for i in result["items"]] == ["f16", "f16-s02"]
    assert result["items"][1]["sheet_panels"][0]["view_id"] == "v05"
    prompt = await project_ops.preview_background_prompt(4, "f16-s02", session=session)
    assert "view v08" in prompt["final_prompt"] and not prompt["final_prompt_trimmed"]
    with pytest.raises(HTTPException) as exc:
        await project_ops.preview_background_prompt(4, "f16-s99", session=session)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_regenerate_failure_keeps_previous_sheet(monkeypatch, tmp_path):
    from app.services.plan_cinema import apply
    from app.web.routers import project_ops

    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={"f16": card()}))
    monkeypatch.setattr(render, "project_style", lambda p: ("", "", ""))
    draw = AsyncMock(side_effect=RuntimeError("provider failed"))
    monkeypatch.setattr(render, "render_one", draw)
    project = SimpleNamespace(id=4, data_dir=tmp_path, meta={})
    session = SimpleNamespace(get=AsyncMock(return_value=project))
    path = render.background_path(project, "f16-s02")
    path.parent.mkdir()
    path.write_bytes(b"previous valid image" * 10)
    with pytest.raises(RuntimeError, match="provider failed"):
        await project_ops.regenerate_background_image(4, "f16-s02", body=None, session=session)
    assert path.read_bytes() == b"previous valid image" * 10
    assert draw.await_args.kwargs["preserve_prompt"] is True


@pytest.mark.asyncio
async def test_load_backgrounds_keeps_full_accepted_views(monkeypatch):
    from app.services.plan_cinema import apply

    original = card()
    entity = SimpleNamespace(code="f16", name="Дом", attrs=original)
    result = SimpleNamespace(scalars=lambda: [entity])
    session = SimpleNamespace(execute=AsyncMock(return_value=result))
    loaded = await apply.load_backgrounds(session, SimpleNamespace(id=4))
    assert loaded["f16"]["виды"] == original["виды"]
    loaded["f16"]["виды"][0]["промт"] = "changed copy"
    assert original["виды"][0]["промт"].endswith("END_VIEW_1")
