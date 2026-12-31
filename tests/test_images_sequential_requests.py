"""Image requests run in parallel up to the configured image limit."""
from types import SimpleNamespace

import pytest

from app.services.plan_cinema import shots_render


@pytest.mark.asyncio
async def test_requests_run_in_parallel_up_to_limit(tmp_path, monkeypatch):
    events = []
    project = SimpleNamespace(id=6, data_dir=str(tmp_path), meta={})
    frame = SimpleNamespace(number=1, attrs={"кадры": [
        {"id": "S1-K1", "промт_картинки": "first"},
        {"id": "S1-K2", "промт_картинки": "second"},
    ]})

    class Session:
        async def flush(self):
            pass

    async def render(session, project, *, shot_id, **kwargs):
        import asyncio
        events.append(("request", shot_id))
        await asyncio.sleep(0)
        path = shots_render.shot_path(project, shot_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 64)
        events.append(("saved", shot_id))

    async def record(session, project, *, shot_id, path, **kwargs):
        assert path.is_file()
        events.append(("record", shot_id))

    async def commit(session):
        events.append(("commit", None))

    monkeypatch.setenv("SHOTS_CONCURRENCY", "10")
    monkeypatch.setattr(shots_render, "render_one", render)
    monkeypatch.setattr(shots_render, "_record", record)
    monkeypatch.setattr(shots_render, "_commit_progress", commit)
    assert await shots_render.render_missing(Session(), project, [frame], concurrency=10) == (2, 0)
    assert sorted(event for event in events if event[0] == "request") == [
        ("request", "S1-K1"), ("request", "S1-K2")
    ]
    assert sorted(event for event in events if event[0] == "saved") == [
        ("saved", "S1-K1"), ("saved", "S1-K2")
    ]
    assert sorted(event for event in events if event[0] == "record") == [
        ("record", "S1-K1"), ("record", "S1-K2")
    ]
    assert events.index(("request", "S1-K1")) < events.index(("saved", "S1-K1"))
    assert events.index(("request", "S1-K2")) < events.index(("saved", "S1-K2"))
