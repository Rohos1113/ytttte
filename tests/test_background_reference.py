import base64
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image

from app.services.plan_cinema import background_reference as ref
from app.services.plan_cinema import backgrounds_render as render


def setup(tmp_path, monkeypatch):
    project = SimpleNamespace(id=4, data_dir=tmp_path)
    attrs = {'id': 'f16', 'location_code': 'f16', 'location_id': 'house', 'source_key': 'accepted',
             'background_sheet_version': 1, 'location_topdown_required': True, 'промт': 'FOUR FULL VIEWS'}
    payload = {'локации': [{'фон': 'f16', 'location_id': 'house', 'source_key': 'accepted',
                'паспорт': {'id': 'house', 'description': 'North table with four chairs; east sink.'},
                'result': {'локация': {'промт': 'A fixed table, four chairs and a sink.'}}}]}
    artifact = tmp_path / 'excel_gpt_uploads/n_excel_gpt_pk_backgrounds/backgrounds-v2.json'
    artifact.parent.mkdir(parents=True)
    artifact.write_text(json.dumps(payload), encoding='utf-8')
    monkeypatch.setattr(render, 'project_style', lambda p: ('test', 'same style', 'test'))
    monkeypatch.setattr(render, '_background_media_settings', lambda p: dict(model_slug='gpt-image-2', aspect_slug='3:2', resolution_slug='2K', quality_slug='medium'))
    monkeypatch.setattr(render, 'record_artifact', AsyncMock())
    from app.services.plan_cinema import location_artifacts

    monkeypatch.setattr(location_artifacts, 'record_location_artifact', AsyncMock())
    return project, attrs, artifact


@pytest.mark.asyncio
async def test_one_sample_reused_same_bytes_and_not_keyed_by_view_source(tmp_path, monkeypatch):
    from app.services import outsee_retry

    project, attrs, artifact = setup(tmp_path, monkeypatch)
    async def generate(*args, **kwargs):
        assert kwargs['preserve_prompt'] and kwargs['max_attempts_per_prompt'] == 1
        assert 'reference_image' not in kwargs
        assert 'EXACTLY TWO horizontal frames' in kwargs['prompt']
        assert 'UPPER: camera at the south end looking north' in kwargs['prompt']
        assert 'real colours, materials, textures' in kwargs['prompt']
        Image.new('RGB', (64, 48), 'brown').save(kwargs['out_path'], format='PNG')
    draw = AsyncMock(side_effect=generate)
    monkeypatch.setattr(outsee_retry, 'generate_image_with_retries', draw)
    one = await ref.ensure_reference(None, project, attrs)
    two = await ref.ensure_reference(None, project, {**attrs, 'промт': 'other views'})
    assert one == two and draw.await_count == 1
    payload = json.loads(artifact.read_text())
    payload['локации'][0]['source_key'] = 'new-master-view-key'
    artifact.write_text(json.dumps(payload), encoding='utf-8')
    three = ref.reference_info(project, {**attrs, 'source_key': 'new-master-view-key'})
    assert three['key'] == one['key'] and three['sha256'] == one['sha256']
    prompt = render.build_background_prompt(project, {**attrs, 'source_key': 'new-master-view-key'})
    assert 'ATTACHED IMAGE 1' in prompt['prompt'] and prompt['layout_reference']['sha256'] == one['sha256']
    assert not prompt['trimmed'] and 'FOUR FULL VIEWS' in prompt['prompt']
    assert 'whole original location reference' in prompt['prompt']
    assert 'Preserve the actual colours, materials, textures' in prompt['prompt']
    assert 'do not crop out a panel' in prompt['prompt']
    assert prompt['style'] == '' and prompt['style_chars'] == 0
    assert 'same style' not in prompt['prompt']
    assert 'placeholder' not in prompt['prompt']


def test_grid_reference_instruction_does_not_change_sample_or_media(tmp_path, monkeypatch):
    project, attrs, _ = setup(tmp_path, monkeypatch)
    before = ref.reference_spec(project, attrs)
    monkeypatch.setattr(ref, 'REFERENCE_INSTRUCTION', ref.REFERENCE_INSTRUCTION + ' Different grid instruction.')
    after = ref.reference_spec(project, attrs)
    assert before['key'] == after['key'] and before['path'] == after['path']
    assert before['prompt'] == after['prompt']
    assert before['media'] == after['media']
    assert after['media']['quality_slug'] == 'medium'


@pytest.mark.asyncio
async def test_tampered_reference_never_draws_sheet(tmp_path, monkeypatch):
    from app.services import outsee_retry

    project, attrs, _ = setup(tmp_path, monkeypatch)
    async def generate(*args, **kwargs):
        Image.new('RGB', (64, 48)).save(kwargs['out_path'], format='PNG')
    monkeypatch.setattr(outsee_retry, 'generate_image_with_retries', AsyncMock(side_effect=generate))
    sample = await ref.ensure_reference(None, project, attrs)
    from pathlib import Path
    Path(sample['path']).write_bytes(b'changed')
    draw = AsyncMock()
    monkeypatch.setattr(outsee_retry, 'generate_image_with_retries', draw)
    with pytest.raises(ValueError, match='изменён'):
        await render.render_one(None, project, code='f16', prompt='x', force=True, preserve_prompt=True, layout_reference=sample)
    draw.assert_not_awaited()
    with pytest.raises(ValueError, match='изменён'):
        ref.reference_info(project, attrs)


@pytest.mark.asyncio
async def test_sheet_passes_path_and_fingerprint_tracks_reference(tmp_path, monkeypatch):
    from app.services import outsee_retry

    project, attrs, _ = setup(tmp_path, monkeypatch)
    sample_path = tmp_path / 'sample.png'
    Image.new('RGB', (64, 48)).save(sample_path)
    sample = {'ready': True, 'path': str(sample_path), 'sha256': hashlib.sha256(sample_path.read_bytes()).hexdigest()}
    async def generate(*args, **kwargs):
        assert kwargs['reference_image'] == sample_path
        Image.new('RGB', (64, 48)).save(kwargs['out_path'], format='PNG')
        return SimpleNamespace(file_path=kwargs['out_path'])
    monkeypatch.setattr(outsee_retry, 'generate_image_with_retries', AsyncMock(side_effect=generate))
    await render.render_one(None, project, code='f16', prompt='four panels', force=True, preserve_prompt=True, layout_reference=sample)
    saved = render.record_artifact.await_args.kwargs['extra']
    assert saved['layout_reference'] == sample
    assert saved['fingerprint'] != render.prompt_fingerprint('four panels', '', {**sample, 'sha256': 'different'})


@pytest.mark.asyncio
async def test_pay52_attaches_exact_png_bytes_to_edits(tmp_path, monkeypatch):
    from app.bots import pay52_images
    from app.settings import settings

    # Explicit multipart fallback coverage; hosting path is tested separately.
    monkeypatch.setattr(settings, 'pay52_refs_via_hosting', False)
    image_path = tmp_path / 'canonical.png'
    Image.new('RGB', (64, 48), 'red').save(image_path)
    raw = image_path.read_bytes()
    captured = []
    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def post(self, url, **kwargs):
            captured.append((url, kwargs))
            return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(raw).decode()}]})
    monkeypatch.setattr(pay52_images.httpx, 'AsyncClient', Client)
    monkeypatch.setattr(pay52_images, '_headers', lambda **kwargs: {})
    result, _ = await pay52_images._post_once(prompt='sample fixed; four views', payload_size='1536x1024', model_slug='gpt-image-2', quality='medium', refs=[image_path], timeout=60)
    assert result == raw
    assert len(captured) == 1 and captured[0][0].endswith('/images/edits')
    assert captured[0][1]['files'] == [('image[]', ('canonical.png', raw, 'image/png'))]


def test_opposite_views_preserve_colours_and_do_not_read_project_style(tmp_path, monkeypatch):
    project, attrs, source = setup(tmp_path, monkeypatch)
    before = source.read_bytes()
    def forbidden_style(project):
        raise AssertionError('Technical proxy must not read project STYLE')
    monkeypatch.setattr(render, 'project_style', forbidden_style)
    spec = ref.reference_spec(project, attrs)
    assert spec['version'] == 2
    assert spec['reference_contract'] == 'location_opposite_views_v1'
    assert spec['layout'] == 'two_views_9x16'
    assert spec['view_orientations'] == {'upper': 'north', 'lower': 'south'}
    assert spec['style'] == spec['style_block'] == ''
    assert 'TWO OPPOSITE VIEWPOINTS' in spec['prompt']
    assert 'standing eye level' in spec['prompt']
    assert 'real colours, materials, textures, finishes' in spec['prompt']
    assert 'No global style or independent appearance override' in spec['prompt']
    assert 'orthographic' not in spec['prompt'].lower()
    assert 'clay' not in spec['prompt'].lower()
    assert 'same style' not in spec['prompt']
    assert 'North table with four chairs; east sink.' in spec['prompt']
    assert 'A fixed table, four chairs and a sink.' in spec['prompt']
    assert source.read_bytes() == before


def test_changed_project_style_does_not_change_opposite_view_reference_fingerprint(tmp_path, monkeypatch):
    project, attrs, _ = setup(tmp_path, monkeypatch)
    before = ref.reference_spec(project, attrs)
    monkeypatch.setattr(render, 'project_style', lambda p: ('other', 'ORANGE CINEMATIC GLOSS', 'test'))
    after = ref.reference_spec(project, attrs)
    assert before['key'] == after['key'] and before['prompt'] == after['prompt']
    assert before['path'] == after['path']
    assert 'ORANGE CINEMATIC GLOSS' not in after['prompt']


@pytest.mark.asyncio
async def test_old_selected_publication_rejected_without_generation_or_overwrite(tmp_path, monkeypatch):
    from app.services import outsee_retry

    project, attrs, source = setup(tmp_path, monkeypatch)
    spec = ref.reference_spec(project, attrs)
    old_prompt = 'LEGACY TEXTURED TOPDOWN: real brown wood and dramatic daylight.'
    key = hashlib.sha256(old_prompt.encode()).hexdigest()
    path = spec['path'].parent / f"f16-{key[:16]}.png"
    path.parent.mkdir(parents=True)
    Image.new('RGB', (64, 48), 'brown').save(path)
    old = {k: v for k, v in spec.items() if k not in {'path', 'manifest', 'reference_contract', 'layout', 'view_orientations'}}
    old.update(version=1, key=key, prompt=old_prompt, style='legacy', style_block='OLD SELECTED STYLE',
               topdown_prompt_sha256=hashlib.sha256(old_prompt.encode()).hexdigest(),
               image_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    manifest = path.with_suffix('.json')
    manifest.write_text(json.dumps(old), encoding='utf-8')
    originals = {p: p.read_bytes() for p in (path, manifest, source)}
    project.meta = {'published_location_references': {'f16': {
        'key': key, 'manifest': str(manifest), 'sha256': old['image_sha256'], 'passport_sha256': old['passport_sha256']}}}
    draw = AsyncMock(side_effect=AssertionError('Old published reference must not trigger generation'))
    monkeypatch.setattr(outsee_retry, 'generate_image_with_retries', draw)
    with pytest.raises(ValueError, match='старый контракт'):
        ref.reference_info(project, attrs)
    with pytest.raises(ValueError, match='старый контракт'):
        await ref.ensure_reference(None, project, attrs, retry_run='a' * 32)
    draw.assert_not_awaited()
    assert all(p.read_bytes() == raw for p, raw in originals.items())


def test_single_view_uses_one_original_prompt_and_existing_reference(tmp_path, monkeypatch):
    project, attrs, _ = setup(tmp_path, monkeypatch)
    attrs['виды'] = [{'id': 'v09', 'промт': 'FULL ORIGINAL CAMERA VIEW NINE'},
                    {'id': 'v10', 'промт': 'OTHER CAMERA MUST NOT LEAK'}]
    existing = {'ready': True, 'path': 'fixed.png', 'sha256': 'unchanged',
                'location_code': 'f16', 'instruction': ref.REFERENCE_INSTRUCTION}
    monkeypatch.setattr(ref, 'reference_info', lambda p, a, **kwargs: existing)
    info = ref.single_view_prompt(project, attrs, 'v09')
    assert info['layout_reference'] is existing
    assert info['view_prompt'] == attrs['виды'][0]['промт']
    assert 'FULL ORIGINAL CAMERA VIEW NINE' in info['prompt']
    assert 'OTHER CAMERA MUST NOT LEAK' not in info['prompt']
    assert 'the four specified camera' not in info['prompt']
    assert 'all four panels' not in info['prompt']
    assert 'ONE full-frame image of ONE camera view' in info['prompt']
    assert 'whole original location reference' in info['prompt']
    assert 'Preserve the actual colours, materials, textures' in info['prompt']
    assert 'do not crop out a panel' in info['prompt']
    assert 'placeholder' not in info['prompt']
    assert 'INDEPENDENT MATERIAL' not in info['prompt']
    assert 'same style' not in info['prompt']
    assert 'FOUR FULL VIEWS' not in info['prompt']
    assert info['preserve_prompt'] and info['style'] == ''
    with pytest.raises(ValueError, match='принятого вида'):
        ref.single_view_prompt(project, attrs, 'v99')
    unready = {'ready': False, 'stale': True, 'location_code': 'f16'}
    monkeypatch.setattr(ref, 'reference_info', lambda p, a, **kwargs: unready)
    with pytest.raises(ValueError, match='уже готовый'):
        ref.single_view_prompt(project, attrs, 'v09')
    preview = ref.single_view_prompt(project, attrs, 'v09', require_reference_ready=False)
    assert preview['layout_reference'] is unready and not preview['layout_reference']['ready']
    assert preview['view_prompt'] == attrs['виды'][0]['промт']
    assert 'Preserve the actual colours, materials, textures' in preview['prompt']
    assert 'do not crop out a panel' in preview['prompt']
    assert 'INDEPENDENT MATERIAL' not in preview['prompt']
    assert 'the four specified camera' not in preview['prompt']
