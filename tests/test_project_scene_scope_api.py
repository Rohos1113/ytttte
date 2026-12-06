from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.web.routers import projects


@pytest.mark.asyncio
@pytest.mark.parametrize('kwargs', [
    {'scene_numbers': [1], 'only_node': False, 'node_key': 'n_images_2'},
    {'scene_numbers': [], 'only_node': True, 'node_key': 'n_images_2'},
    {'scene_numbers': [1, 1], 'only_node': True, 'node_key': 'n_images_2'},
    {'scene_numbers': [1], 'only_node': True, 'node_key': 'n_excel_gpt_pk_shots'},
])
async def test_invalid_partial_request_never_starts_or_changes_project(monkeypatch, kwargs):
    project = SimpleNamespace(meta={'untouched': True})
    session = SimpleNamespace(get=AsyncMock(return_value=project))
    start = AsyncMock()
    monkeypatch.setattr(projects, 'start_step', start)
    with pytest.raises(HTTPException) as error:
        await projects.run_project_step(
            project_id=4, step_code='excel_gpt' if 'shots' in kwargs['node_key'] else 'img',
            session=session, **kwargs,
        )
    assert error.value.status_code == 400
    start.assert_not_awaited()
    assert project.meta == {'untouched': True}
