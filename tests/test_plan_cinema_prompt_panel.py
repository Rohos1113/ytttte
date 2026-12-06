"""Активный промт ноды группы plan_cinema: панель ноды обязана видеть настоящий файл.

Баг: промты нод ``plan_cinema`` живут в ``templates/node_groups/plan_cinema/``,
а панель ноды спрашивала библиотеку ``05_excel_gpt`` и показывала ``default``.
Здесь проверяется резолвер (слот ноды → шаблон группы) и шаг
``group:plan_cinema`` в ``/api/prompt-files``, на который переключена панель.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, Workflow
from app.services import prompt_library as pl
from app.services.plan_cinema import prompt_resolution as resolver
from app.services.plan_cinema.nodes import plan_cinema_node_spec
from app.web.api import create_app
from app.web.deps import get_session

app = create_app()


def project(meta: dict | None = None, **kwargs) -> SimpleNamespace:
    return SimpleNamespace(meta=meta or {}, topic="TOPIC", tenant_id=None, **kwargs)


# ── резолвер имени ────────────────────────────────────────────────────────────


def test_group_step_id_recognises_only_existing_group_folder() -> None:
    assert pl.group_step_id("group:plan_cinema") == "plan_cinema"
    assert pl.group_step_id("excel_gpt") is None
    assert pl.group_step_id("group:нет_такой") is None
    assert pl.group_step_id("group:../../etc") is None
    assert pl.group_step_id(None) is None


def test_group_prompt_names_skip_readme_and_backups() -> None:
    names = pl.group_prompt_names("plan_cinema")
    assert "plan_to_scenes" in names
    assert "image_prompts_plan_ru" in names
    assert "README" not in names
    assert not [n for n in names if ".bak" in n.lower()]


def test_group_prompt_file_blocks_path_traversal() -> None:
    with pytest.raises(ValueError):
        pl.group_prompt_file("plan_cinema", "../evil")
    with pytest.raises(ValueError):
        pl.group_prompt_file("../../etc", "passwd")


def test_name_without_selection_is_group_template() -> None:
    spec = plan_cinema_node_spec("n_excel_gpt_pk_shots")
    assert spec is not None
    name, source, folder = resolver.resolve_group_prompt_name(
        project(), "n_excel_gpt_pk_shots", spec
    )
    assert (name, source, folder) == (spec.prompt_variant, "group", "group")


def test_name_uses_node_slot_when_selected() -> None:
    meta = {"prompt_slot_variants": {"n_excel_gpt_pk_cast": {"main": "plan_cast"}}}
    name, source, folder = resolver.resolve_group_prompt_name(
        project(meta), "n_excel_gpt_pk_cast", plan_cinema_node_spec("n_excel_gpt_pk_cast")
    )
    assert (name, source, folder) == ("plan_cast", "slot", "group")


def test_name_reports_library_folder_for_library_prompt() -> None:
    meta = {"prompt_slot_variants": {"n_excel_gpt_pk_shots": {"main": "ПРОМТ-сюжетный-план-v3"}}}
    name, source, folder = resolver.resolve_group_prompt_name(
        project(meta), "n_excel_gpt_pk_shots", plan_cinema_node_spec("n_excel_gpt_pk_shots")
    )
    assert (name, source, folder) == ("ПРОМТ-сюжетный-план-v3", "slot", "library")


def test_name_reports_custom_text_without_file() -> None:
    meta = {"custom_prompts": {"n_excel_gpt_pk_shots": {"main": "свой текст"}}}
    name, source, folder = resolver.resolve_group_prompt_name(
        project(meta), "n_excel_gpt_pk_shots", plan_cinema_node_spec("n_excel_gpt_pk_shots")
    )
    assert (name, source, folder) == ("", "custom", "")


def test_canonical_empty_slot_clears_legacy_selection() -> None:
    meta = {
        "canvas_graph": {
            "nodes": [{"id": "n_excel_gpt_pk_shots", "data": {"config": {"promptSlots": {}}}}]
        },
        "prompt_slot_variants": {"n_excel_gpt_pk_shots": {"main": "старый"}},
    }
    spec = plan_cinema_node_spec("n_excel_gpt_pk_shots")
    name, source, _folder = resolver.resolve_group_prompt_name(
        project(meta), "n_excel_gpt_pk_shots", spec
    )
    assert source == "group"
    assert name == spec.prompt_variant


# ── HTTP: шаг group:<group_id> ────────────────────────────────────────────────


@pytest_asyncio.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'grp.db'}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _gen():
        async with factory() as s:
            yield s

    app.dependency_overrides[get_session] = _gen
    async with factory() as session:
        session.add(
            Workflow(name="default", is_default=True, nodes=[], edges=[])
        )
        await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c, factory
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_group_step_lists_group_prompt_files(client) -> None:
    c, _ = client
    r = await c.get("/api/prompt-files/group:plan_cinema")
    assert r.status_code == 200, r.text
    names = {row["name"] for row in r.json()}
    assert {"plan_to_scenes", "image_prompts_plan_ru"} <= names
    assert "README" not in names


@pytest.mark.asyncio
async def test_group_step_returns_real_content(client) -> None:
    c, _ = client
    r = await c.get("/api/prompt-files/group:plan_cinema/image_prompts_plan_ru/content")
    assert r.status_code == 200, r.text
    assert "{{кадры}}" in r.json()["content"]


@pytest.mark.asyncio
async def test_resolve_without_node_key_is_400(client) -> None:
    c, _ = client
    r = await c.get("/api/prompt-files/group:plan_cinema/resolve?project_id=1")
    assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_resolve_returns_group_variant_and_source(client) -> None:
    c, _ = client
    created = await c.post("/api/projects", json={"title": "Промт группы", "hero_mode": "auto"})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    r = await c.get(
        f"/api/prompt-files/group:plan_cinema/resolve?project_id={pid}"
        "&node_key=n_excel_gpt_pk_shots"
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "scenes_to_frames_plan_ru"
    assert body["source"] == "group"
    assert body["source_label"] == "промт группы"
    assert body["folder"] == "group"


@pytest.mark.asyncio
async def test_resolve_prefers_node_slot(client) -> None:
    c, _ = client
    created = await c.post("/api/projects", json={"title": "Слот ноды", "hero_mode": "auto"})
    pid = created.json()["id"]
    await c.patch(
        f"/api/projects/{pid}",
        json={"meta": {"prompt_slot_variants": {"n_excel_gpt_pk_cast": {"main": "plan_cast"}}}},
    )
    r = await c.get(
        f"/api/prompt-files/group:plan_cinema/resolve?project_id={pid}"
        "&node_key=n_excel_gpt_pk_cast"
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "plan_cast"
    assert r.json()["source"] == "slot"
    assert r.json()["folder"] == "group"


@pytest.mark.asyncio
async def test_resolve_slot_from_library_points_panel_to_library(client) -> None:
    c, _ = client
    created = await c.post("/api/projects", json={"title": "Слот библиотеки", "hero_mode": "auto"})
    pid = created.json()["id"]
    await c.patch(
        f"/api/projects/{pid}",
        json={
            "meta": {
                "prompt_slot_variants": {
                    "n_excel_gpt_pk_shots": {"main": "ПРОМТ-сюжетный-план-v3"}
                }
            }
        },
    )
    r = await c.get(
        f"/api/prompt-files/group:plan_cinema/resolve?project_id={pid}"
        "&node_key=n_excel_gpt_pk_shots"
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "ПРОМТ-сюжетный-план-v3"
    assert r.json()["folder"] == "library"


@pytest.mark.asyncio
async def test_resolve_code_only_node_says_code(client) -> None:
    c, _ = client
    created = await c.post("/api/projects", json={"title": "Код", "hero_mode": "auto"})
    pid = created.json()["id"]
    r = await c.get(
        f"/api/prompt-files/group:plan_cinema/resolve?project_id={pid}&node_key=n_excel_gpt_pk_report"
    )
    assert r.status_code == 200, r.text
    assert r.json()["source"] == "code"
    assert r.json()["name"] == ""
