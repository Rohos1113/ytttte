"""Детерминированная тех-сверка реестров и слоёв plan_cinema."""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base, Entity, Frame, Project
from app.services.plan_cinema import integrity_tech


@pytest.fixture
async def tech_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as session:
        yield session
    await engine.dispose()


def _project() -> Project:
    return Project(slug=f"tech-{uuid.uuid4().hex[:8]}", topic="t", meta={})


def _character(code: str, name: str, rules: str = "", sort: float = 1.0) -> Entity:
    attrs = {"правила": rules} if rules else {}
    return Entity(
        type="character", code=code, name=name, attrs=attrs, sort_key=sort
    )


def _item(code: str, name: str, description: str, sort: float = 1.0) -> Entity:
    return Entity(
        type="prop",
        code=code,
        name=name,
        attrs={"описание": description, "description": description},
        sort_key=sort,
    )


def _logic(units: list[dict], location: str = "") -> dict:
    scene = {"единицы": units}
    if location:
        scene["код_локации"] = location
    return {"сцены": [scene]}


def _unit(
    order: int, code: str, name: str, text: str, items: list[dict] | None = None
) -> dict:
    return {
        "порядок": order,
        "кто_код": code,
        "кто": name,
        "слова": {"кто": name, "код": code, "текст": text},
        "предметы": list(items or []),
    }


def _speech(*lines: tuple[str, str]) -> dict:
    return {"реплики": [{"кто": code, "текст": text} for code, text in lines]}


@pytest.mark.asyncio
async def test_scan_reports_missing_and_unused_with_one_scene(tech_session) -> None:
    session = tech_session
    project = _project()
    session.add(project)
    await session.flush()
    for entity in (
        _character("c01", "Первый", sort=1),
        _character("c02", "Лишний", sort=2),
        _item("p01", "Болтер", "оружие", sort=1),
        _item("p02", "Лишний предмет", "хлам", sort=2),
    ):
        entity.project_id = project.id
        session.add(entity)
    frame = Frame(
        project_id=project.id,
        number=1,
        uuid="f1",
        voiceover_text="",
        attrs={
            "источник": "pk",
            "персонажи": ["c01"],
            "предметы": ["Болтер"],
            "логика_сцены": _logic(
                [
                    _unit(
                        1,
                        "c01",
                        "Первый",
                        "Привет",
                        [{"код": "p01", "название": "Болтер"}],
                    ),
                    _unit(
                        2,
                        "c99",
                        "Новый",
                        "Есть",
                        [{"код": "p03", "название": "Новинка"}],
                    ),
                ]
            ),
            "речь": _speech(("c01", "Привет"), ("c99", "Пропала")),
            "кадры": [
                {
                    "id": "s1",
                    "реплики_ids": [1],
                    "реплики": [{"кто": "c01", "текст": "Привет"}],
                }
            ],
        },
    )
    session.add(frame)
    await session.flush()

    result = await integrity_tech.scan(session, project)
    codes = {row["код"] for row in result["problems"]}

    assert "INT_Персонажи_лишний_персонаж_c02" in codes
    assert "INT_Персонажи_отсутствующий_персонаж_c99" in codes
    assert "INT_Предметы_лишний_предмет_p02" in codes
    assert "INT_Предметы_пропущенный_предмет_p03" in codes
    assert "INT_Персонажи_пропущен_в_сцене_1" in codes
    assert "INT_Предметы_пропущен_в_сцене_1" in codes
    assert "INT_Логика_не_адресована_реплика_1" in codes
    assert "INT_Шоты_реплики_расходятся_1" in codes

    fix = result["fix"]
    assert fix["characters_to_add"]["c99"]["имя"] == "Новый"
    assert fix["characters_unused"] == ["c02"]
    assert [row["code"] for row in fix["items_to_add"]] == ["p03"]
    assert fix["items_to_add"][0]["name"] == "Новинка"
    assert fix["items_tail_removable"] == ["p02"]
    assert fix["cast_deltas"][1]["add"] == ["c99"]
    assert fix["item_deltas"][1]["add"] == ["Новинка"]
    assert result["fixable"] is True


@pytest.mark.asyncio
async def test_repair_manifest_does_not_duplicate_existing_items(tech_session) -> None:
    from app.services.plan_cinema.integrity_repair import build_repair_manifest

    session = tech_session
    project = _project()
    session.add(project)
    await session.flush()
    for entity in (
        _item("p26", "контрольный прибор резервного канала", "прибор", sort=260),
        _item("p27", "переговорная трубка вокс-терминала", "трубка", sort=270),
    ):
        entity.project_id = project.id
        session.add(entity)
    await session.flush()

    manifest = await build_repair_manifest(
        session,
        project,
        {
            "проблемы": [],
            "добавления": {"персонажи": [], "предметы": [], "сцены": []},
        },
    )
    operations = [
        op
        for patch in manifest.get("patches") or []
        for op in patch.get("operations") or []
    ]
    assert not [op for op in operations if op.get("op") == "item_add"]


@pytest.mark.asyncio
async def test_reconcile_archives_unused_and_removes_tail_item(tech_session) -> None:
    session = tech_session
    project = _project()
    session.add(project)
    await session.flush()
    for entity in (
        _character("c01", "Первый", sort=1),
        _character("c02", "Лишний", sort=2),
        _item("p01", "Болтер", "оружие", sort=1),
        _item("p02", "Лишний предмет", "хлам", sort=2),
    ):
        entity.project_id = project.id
        session.add(entity)
    project.item_descriptions = [
        "Болтер — оружие",
        "Лишний предмет — хлам",
    ]
    frame = Frame(
        project_id=project.id,
        number=1,
        uuid="f1",
        voiceover_text="",
        attrs={
            "источник": "pk",
            "персонажи": ["c01"],
            "предметы": ["Болтер"],
            "логика_сцены": _logic(
                [_unit(1, "c01", "Первый", "Привет", [{"код": "p01", "название": "Болтер"}])]
            ),
            "речь": _speech(("c01", "Привет")),
        },
    )
    session.add(frame)
    await session.flush()

    report = await integrity_tech.reconcile(session, project)
    await session.flush()

    assert report["архивировано_персонажей"] == 1
    assert report["архивировано_предметов"] == ["p02"]
    assert report["осталось_проблем"] == 0
    assert project.item_descriptions == ["Болтер — оружие"]
    rows = {
        (row.type, row.code): row
        for row in (
            await session.execute(select(Entity).where(Entity.project_id == project.id))
        ).scalars()
    }
    assert rows[("character", "c02")].attrs.get("archived") is True
    assert rows[("prop", "p02")].attrs.get("archived") is True
    assert not rows[("character", "c01")].attrs.get("archived")


@pytest.mark.asyncio
async def test_reconcile_adds_missing_records_and_syncs_scene(tech_session) -> None:
    session = tech_session
    project = _project()
    session.add(project)
    await session.flush()
    for entity in (
        _character("c01", "Первый", sort=1),
        _character("c02", "Лишний", sort=2),
        _item("p01", "Болтер", "оружие", sort=1),
    ):
        entity.project_id = project.id
        session.add(entity)
    frame = Frame(
        project_id=project.id,
        number=1,
        uuid="f1",
        voiceover_text="",
        attrs={
            "источник": "pk",
            "персонажи": ["c01"],
            "предметы": ["Болтер"],
            "логика_сцены": _logic(
                [
                    _unit(
                        1,
                        "c01",
                        "Первый",
                        "Привет",
                        [{"код": "p01", "название": "Болтер"}],
                    ),
                    _unit(
                        2,
                        "c99",
                        "Новый",
                        "Есть",
                        [{"код": "p02", "название": "Новинка"}],
                    ),
                ]
            ),
            "речь": _speech(("c01", "Привет"), ("c99", "Есть")),
        },
    )
    session.add(frame)
    await session.flush()

    report = await integrity_tech.reconcile(session, project)
    await session.flush()
    await session.refresh(frame)

    assert report["добавлено_персонажей"] == ["c99"]
    assert report["добавлено_предметов"] == ["p02"]
    assert report["осталось_проблем"] == 0
    assert frame.attrs["персонажи"] == ["c01", "c99"]
    assert frame.attrs["предметы"] == ["Болтер", "Новинка"]

    rows = {
        (row.type, row.code): row
        for row in (
            await session.execute(select(Entity).where(Entity.project_id == project.id))
        ).scalars()
    }
    assert rows[("character", "c99")].name == "Новый"
    assert rows[("prop", "p02")].name == "Новинка"
    assert rows[("character", "c02")].attrs.get("archived") is True
    assert rows[("character", "c01")].attrs.get("archived") is None


@pytest.mark.asyncio
async def test_reconcile_adds_and_removes_locations(tech_session) -> None:
    from pathlib import Path

    session = tech_session
    project = _project()
    session.add(project)
    await session.flush()
    frame = Frame(
        project_id=project.id,
        number=1,
        uuid="f1",
        voiceover_text="",
        attrs={
            "источник": "pk",
            "место": "Новый зал",
            "логика_сцены": _logic([], location="loc_new"),
        },
    )
    session.add(frame)
    await session.flush()

    plan_path = Path(project.data_dir) / "spatial-layout-v1.json"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(
        json.dumps(
            {
                "source_key": "test",
                "plan": {
                    "locations": {
                        "loc_used": {
                            "id": "loc_used",
                            "revision": 1,
                            "description": "Старый зал",
                        },
                        "loc_unused": {
                            "id": "loc_unused",
                            "revision": 1,
                            "description": "Лишний зал",
                        },
                    },
                    "scenes": {
                        "1": {"location_id": "loc_used", "initial_state": {}}
                    },
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    report = await integrity_tech.reconcile(session, project)
    await session.flush()

    assert report["пространственный_план_изменён"] is True
    assert report["осталось_проблем"] == 0
    saved = json.loads(plan_path.read_text(encoding="utf-8"))["plan"]
    assert set(saved["locations"]) == {"loc_used", "loc_new"}
    assert saved["locations"]["loc_new"]["description"] == "Новый зал"
    assert saved["scenes"]["1"]["location_id"] == "loc_used"


@pytest.mark.asyncio
async def test_reconcile_remaps_alias_and_closes_item_code_gap(tech_session) -> None:
    session = tech_session
    project = _project()
    session.add(project)
    await session.flush()
    for entity in (
        _character("c01", "Первый", sort=1),
        _item("p01", "Экран", "экран", sort=1),
        _item("p02", "Болтер", "оружие", sort=2),
    ):
        entity.project_id = project.id
        session.add(entity)
    project.item_descriptions = ["Экран — экран", "Болтер — оружие"]
    frame = Frame(
        project_id=project.id,
        number=1,
        uuid="f1",
        voiceover_text="",
        attrs={
            "источник": "pk",
            "персонажи": ["c01"],
            "примечание": "Экран p03, новый p04, ещё p05",
            "речь": _speech(("c01", "Экран"), ("c01", "Новый"), ("c01", "Ещё")),
            "логика_сцены": _logic(
                [
                    _unit(
                        1,
                        "c01",
                        "Первый",
                        "Экран",
                        [
                            {"код": "p03", "название": "Экран"},
                            {"код": "p02", "название": "Болтер"},
                        ],
                    ),
                    _unit(2, "c01", "Первый", "Новый", [{"код": "p04", "название": "Новый"}]),
                    _unit(3, "c01", "Первый", "Ещё", [{"код": "p05", "название": "Ещё новый"}]),
                ]
            ),
        },
    )
    session.add(frame)
    await session.flush()

    report = await integrity_tech.reconcile(session, project)
    await session.flush()
    await session.refresh(frame)

    assert report["переназначено_кодов_предметов"] == {
        "p03": "p01",
        "p04": "p03",
        "p05": "p04",
    }
    assert report["добавлено_предметов"] == ["p03", "p04"]
    assert report["осталось_проблем"] == 0
    assert frame.attrs["примечание"] == "Экран p01, новый p03, ещё p04"
    units = frame.attrs["логика_сцены"]["сцены"][0]["единицы"]
    assert [unit["предметы"][0]["код"] for unit in units] == ["p01", "p03", "p04"]
    assert len(project.item_descriptions) == 4
    rows = {
        (row.type, row.code): row.name
        for row in (
            await session.execute(select(Entity).where(Entity.project_id == project.id))
        ).scalars()
    }
    assert rows[("prop", "p03")] == "Новый"
    assert rows[("prop", "p04")] == "Ещё новый"


@pytest.mark.asyncio
async def test_apply_item_code_remap_updates_space_artifact(tech_session) -> None:
    from app.services.plan_cinema import apply, nodes

    session = tech_session
    project = _project()
    session.add(project)
    await session.flush()
    frame = Frame(
        project_id=project.id,
        number=1,
        uuid="f1",
        voiceover_text="",
        attrs={
            "источник": "pk",
            "персонажи": [],
            "примечание": "виден p04",
        },
    )
    session.add(frame)
    await session.flush()
    space_path = apply.artifact_path(
        project, nodes._BY_KIND["space"].node_id, "space_frames.json"
    )
    space_path.parent.mkdir(parents=True, exist_ok=True)
    space_path.write_text(
        json.dumps(
            {"сцены": {"1": {"кадры": [{"до": {"предметы": [{"код": "p04", "название": "Болтер"}]}}]}}},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    frames_changed, space_changed = await integrity_tech._apply_item_code_remap(
        session, project, {"p04": "p03"}
    )
    await session.flush()
    await session.refresh(frame)

    assert frames_changed == 1
    assert space_changed is True
    assert frame.attrs["примечание"] == "виден p03"
    assert "p03" in space_path.read_text(encoding="utf-8")
    assert "p04" not in space_path.read_text(encoding="utf-8")
    assert space_path.with_name(space_path.name + ".before_remap").is_file()


@pytest.mark.asyncio
async def test_additions_only_manifest_has_no_legacy_operations(tech_session) -> None:
    from app.services.plan_cinema.integrity_repair import build_deep_repair_manifest

    session = tech_session
    project = _project()
    session.add(project)
    await session.flush()
    report = {
        "проблемы": [{"код": "INT_Шоты_другое_26"}],
        "добавления": {
            "персонажи": [
                {
                    "временный_ключ": "new_one",
                    "вид": "новый",
                    "имя": "Новый",
                    "внешность": "Кратко",
                    "одежда": "Кратко",
                    "характер": "Кратко",
                    "правила": "",
                    "голос": "",
                    "сцены": [1],
                }
            ],
            "предметы": [
                {
                    "временный_ключ": "new_item",
                    "название": "Новый предмет",
                    "описание": "Описание",
                    "кадры": [],
                    "сцены": [1],
                }
            ],
            "сцены": [
                {
                    "номер": 1,
                    "добавить_персонажей": ["new_one"],
                    "добавить_предметы": ["new_item"],
                }
            ],
        },
    }

    manifest = await build_deep_repair_manifest(
        session, project, report, additions_only=True
    )
    patches = manifest.get("patches") or []
    operations = [
        op for patch in patches for op in (patch.get("operations") or [])
    ]

    assert {patch.get("id") for patch in patches} == {
        "DEEP-new-cards",
        "DEEP-scene-cast",
        "DEEP-scene-items",
    }
    assert operations
    assert all(
        op.get("op")
        in {"character_add", "item_add", "scene_character_add", "scene_item_add"}
        for op in operations
    )
