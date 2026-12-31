"""Rolling location provider work is concurrent; shared ORM work is serialized."""
import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import locations_render as renderer


@pytest.mark.asyncio
async def test_four_providers_refill_before_first_finishes_and_serialize_db(monkeypatch):
    project = SimpleNamespace(id=44, meta={})
    session = object()
    events = {str(i): asyncio.Event() for i in range(6)}
    started = []
    published = []
    active = 0
    maximum = 0
    db_active = 0
    db_maximum = 0
    snapshots = []

    async def db_step():
        nonlocal db_active, db_maximum
        db_active += 1
        db_maximum = max(db_maximum, db_active)
        await asyncio.sleep(0)
        db_active -= 1

    async def progress(s, p, value, failures, details, **kw):
        assert s is session
        await db_step()
        snapshots.append(copy.deepcopy(value))

    async def provider(s, p, spec, *, retry_run, defer_db=False):
        nonlocal active, maximum
        assert defer_db, 'concurrent workers must never publish through shared session'
        code = spec['location_code']
        active += 1
        maximum = max(maximum, active)
        started.append(code)
        try:
            await events[code].wait()
            if code == '3':
                raise ValueError('one isolated provider error')
            return code != '0', {'code': code}
        finally:
            active -= 1

    async def publish(s, p, spec, info):
        await db_step()
        published.append(spec['location_code'])

    monkeypatch.setattr(renderer, 'load_locations', AsyncMock(return_value={str(i): {} for i in range(6)}))
    monkeypatch.setattr(renderer, 'media_settings', lambda p: {'model_slug': 'selected-model'})
    monkeypatch.setattr(renderer, 'location_spec', lambda p, a, media: {'location_code': str(len(started)), 'fingerprint': 'f'})
    # Prepare code independently of provider scheduling.
    def spec(p, attrs, media):
        return {'location_code': attrs['code'], 'fingerprint': 'f'}
    monkeypatch.setattr(renderer, 'load_locations', AsyncMock(return_value={str(i): {'code': str(i)} for i in range(6)}))
    monkeypatch.setattr(renderer, 'location_spec', spec)
    monkeypatch.setattr(renderer, '_render_location', provider)
    monkeypatch.setattr(renderer, '_publish_rendered_location', publish)
    monkeypatch.setattr(renderer, '_save_progress', progress)
    monkeypatch.setattr(renderer, '_latest_meta', AsyncMock(side_effect=lambda s, p: dict(p.meta)))
    task = asyncio.create_task(renderer.render_missing(session, project, retry_run='manual-run'))
    try:
        for _ in range(30):
            if len(started) == 4:
                break
            await asyncio.sleep(0)
        assert started == ['0', '1', '2', '3']
        events['1'].set()
        for _ in range(30):
            if '4' in started:
                break
            await asyncio.sleep(0)
        assert '4' in started and not events['0'].is_set()
        for event in events.values():
            event.set()
        assert await task == (4, 1)  # four generated, one reused, one failed
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert maximum == 4
    assert db_maximum == 1
    assert set(published) == {'0', '1', '2', '4', '5'}
    assert snapshots[-1]['state'] == 'error'
    assert snapshots[-1]['items']['3']['state'] == 'error'


@pytest.mark.asyncio
async def test_cancel_drains_all_provider_tasks_and_marks_progress(monkeypatch):
    project = SimpleNamespace(id=44, meta={})
    started = []
    cancelled = []
    snapshots = []
    async def provider(s, p, spec, **kw):
        started.append(spec['location_code'])
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(spec['location_code'])
    async def save(s, p, progress, *args, **kw):
        snapshots.append(copy.deepcopy(progress))
    monkeypatch.setattr(renderer, 'load_locations', AsyncMock(return_value={str(i): {'code': str(i)} for i in range(7)}))
    monkeypatch.setattr(renderer, 'media_settings', lambda p: {})
    monkeypatch.setattr(renderer, 'location_spec', lambda p, a, media: {'location_code': a['code'], 'fingerprint': 'f'})
    monkeypatch.setattr(renderer, '_render_location', provider)
    monkeypatch.setattr(renderer, '_save_progress', save)
    task = asyncio.create_task(renderer.render_missing(None, project))
    for _ in range(30):
        if len(started) == 4:
            break
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(started) == 4 and set(cancelled) == set(started)
    assert snapshots[-1]['state'] == 'cancelled'
    assert all(snapshots[-1]['items'][code]['state'] == 'error' for code in started)


@pytest.mark.asyncio
async def test_deferred_render_persists_files_but_never_touches_orm_or_meta(monkeypatch, tmp_path):
    from PIL import Image

    from app.services import outsee_retry
    from app.services.plan_cinema import location_artifacts

    project = SimpleNamespace(id=44, meta={"ui": "unchanged"})
    spec = {"location_code": "loc", "location_id": "room", "fingerprint": "f" * 64,
            "key": "f" * 64, "path": tmp_path / "loc.png", "manifest": tmp_path / "loc.json",
            "prompt": "exact selected prompt", "media": {"model_slug": "selected-model",
            "aspect_slug": "9_16", "resolution_slug": "2K", "quality_slug": "high"}}
    seen = []
    async def generate(*args, **kw):
        seen.append(kw)
        Image.new('RGB', (16, 32), 'blue').save(kw['out_path'])
        return SimpleNamespace(file_path=kw['out_path'])
    monkeypatch.setattr(outsee_retry, 'generate_image_with_retries', generate)
    monkeypatch.setattr(renderer, '_matching_reference', lambda *a: None)
    monkeypatch.setattr(renderer, '_manifest_info', lambda *a: {'key': 'f' * 64})
    monkeypatch.setattr(renderer, 'abort_if_cancelled', lambda *a: None)
    record = AsyncMock()
    monkeypatch.setattr(location_artifacts, 'record_location_artifact', record)
    made, info = await renderer._render_location(object(), project, spec, retry_run='run', defer_db=True)
    assert made and info['key'] == 'f' * 64
    assert len(seen) == 1 and seen[0]['prompt'] == spec['prompt']
    assert seen[0]['model_slug'] == 'selected-model'
    assert spec['path'].is_file() and spec['manifest'].is_file()
    assert not list(tmp_path.glob('*.part*'))
    record.assert_not_awaited()
    assert project.meta == {"ui": "unchanged"}
