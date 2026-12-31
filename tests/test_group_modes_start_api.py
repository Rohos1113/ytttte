"""Механики групп и стартовая группа при создании проекта (API).

Контракт: `GET /api/node-groups?pipeline_mode=` режет каталог до v1/v2 + both;
вставка несовместимой группы — 409; `POST /api/projects` принимает
`start_group_id` (или camelCase `startGroupId`) и вшивает совместимую группу,
не оставляя проект-сироту при 400/409.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, Workflow
from app.services import node_groups as ng
from app.settings import settings
from app.web.api import create_app
from app.web.deps import get_session

_KINDS = ["topic", "plan", "script", "split", "hero"]


def _wrap() -> dict:
    return {
        "group_id": "mode_both",
        "title": "Для обеих",
        "default_after_type": "script",
        "nodes": [
            {
                "local_key": "g",
                "node_type": "excel_gpt",
                "label": "G",
                "prompt_variant": "sd_world",
            }
        ],
        "pipeline_mode": "both",
    }


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "allow_unisolated_tenants", True)
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    folder = tmp_path / "data" / "node_groups"
    monkeypatch.setattr(ng, "custom_groups_dir", lambda: folder)
    monkeypatch.setattr(ng, "custom_groups_dirs", lambda: [folder])
    for gid, mode in (("mode_v1", "v1"), ("mode_v2", "v2"), ("mode_both", "both")):
        raw = _wrap()
        raw["group_id"] = gid
        raw["title"] = gid
        raw["pipeline_mode"] = mode
        ng.save_custom_group(raw)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'modes.db'}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    nodes = [
        {"id": f"n_{k}", "type": k, "position": {"x": 80.0 + i * 290.0, "y": 200.0}, "data": {"label": k}}
        for i, k in enumerate(_KINDS)
    ]
    edges = [
        {"id": f"e_{i}", "source": f"n_{a}", "target": f"n_{b}"}
        for i, (a, b) in enumerate(zip(_KINDS, _KINDS[1:], strict=False))
    ]
    async with factory() as s:
        s.add(Workflow(name="default-test", is_default=True, nodes=nodes, edges=edges))
        await s.commit()

    async def _gen():
        async with factory() as s:
            yield s

    app = create_app()
    app.dependency_overrides[get_session] = _gen
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await engine.dispose()


async def _create(client: AsyncClient, title: str, mode: str, group: str | None = None, **extra):
    body: dict = {"title": title, "pipeline_mode": mode, "auto_mode": False}
    if group is not None:
        body["start_group_id"] = group
    body.update(extra)
    return await client.post("/api/projects", json=body)


def _grouped_nodes(project: dict) -> list[dict]:
    nodes = (project.get("meta") or {}).get("canvas_graph", {}).get("nodes") or []
    return [n for n in nodes if (n.get("data") or {}).get("groupId")]


async def test_groups_filter_and_mode_badge_data(client) -> None:
    all_groups = (await client.get("/api/node-groups")).json()
    assert {"mode_v1", "mode_v2", "mode_both"} <= {g["id"] for g in all_groups}
    assert all(g.get("pipeline_mode") in ("v1", "v2", "both") for g in all_groups)

    v1 = (await client.get("/api/node-groups", params={"pipeline_mode": "v1"})).json()
    ids_v1 = {g["id"] for g in v1}
    assert "mode_v1" in ids_v1 and "mode_both" in ids_v1
    assert "mode_v2" not in ids_v1
    assert all(g["pipeline_mode"] in ("v1", "both") for g in v1)

    v2 = (await client.get("/api/node-groups", params={"pipeline_mode": "v2"})).json()
    ids_v2 = {g["id"] for g in v2}
    assert "mode_v2" in ids_v2 and "mode_both" in ids_v2
    assert "mode_v1" not in ids_v2
    assert all(g["pipeline_mode"] in ("v2", "both") for g in v2)

    bad = await client.get("/api/node-groups", params={"pipeline_mode": "v3"})
    assert bad.status_code == 400


async def test_insert_incompatible_group_returns_409(client) -> None:
    res = await _create(client, "Классика", "v1")
    assert res.status_code == 201, res.text
    pid = res.json()["id"]

    conflict = await client.post(f"/api/projects/{pid}/canvas/groups/mode_v2", json={})
    assert conflict.status_code == 409, conflict.text
    detail = str(conflict.json().get("detail") or "")
    assert "mode_v2" in detail and "v1" in detail

    ok = await client.post(f"/api/projects/{pid}/canvas/groups/mode_both", json={})
    assert ok.status_code == 200, ok.text

    after = (await client.get(f"/api/projects/{pid}")).json()
    stamped = _grouped_nodes(after)
    assert stamped and all(n["data"]["groupId"] == "mode_both" for n in stamped)

    # v2-проект: v1-группа отвергается, v2-группа вставляется.
    v2 = (await _create(client, "Режиссёр", "v2")).json()
    bad = await client.post(f"/api/projects/{v2['id']}/canvas/groups/mode_v1", json={})
    assert bad.status_code == 409
    good = await client.post(f"/api/projects/{v2['id']}/canvas/groups/mode_v2", json={})
    assert good.status_code == 200, good.text


async def test_create_with_start_group(client) -> None:
    before = {p["id"] for p in (await client.get("/api/projects")).json()}

    # Несовместимая группа: 409 и проект не создан.
    bad = await _create(client, "Сирота-409", "v1", "mode_v2")
    assert bad.status_code == 409, bad.text
    # Неизвестная группа: 400 и проект не создан.
    unknown = await _create(client, "Сирота-400", "v1", "no_such_group")
    assert unknown.status_code == 400, unknown.text
    after_fail = {p["id"] for p in (await client.get("/api/projects")).json()}
    assert after_fail == before

    # Совместимая стартовая группа вшивается сразу при создании (camelCase-алиас).
    created = await _create(client, "Старт v2", "v2", None, startGroupId="mode_v2")
    assert created.status_code == 201, created.text
    project = created.json()
    assert project["pipeline_mode"] == "v2"
    stamped = _grouped_nodes(project)
    assert stamped and all(n["data"]["groupId"] == "mode_v2" for n in stamped)
    assert any(
        (n.get("data") or {}).get("groupId") == "mode_v2"
        for n in project["meta"]["canvas_graph"]["nodes"]
    )

    # «Без группы» — проект создаётся с базовым канвасом, без штампов группы.
    plain = await _create(client, "Без группы", "v1")
    assert plain.status_code == 201, plain.text
    assert _grouped_nodes(plain.json()) == []

    # both-группа совместима с любой механикой.
    both = await _create(client, "Обе", "v1", "mode_both")
    assert both.status_code == 201, both.text
    assert all(
        n["data"]["groupId"] == "mode_both" for n in _grouped_nodes(both.json())
    )
