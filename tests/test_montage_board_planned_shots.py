"""Доска отдаёт запланированные шоты кадра (`attrs["кадры"]`) — колонка на шот."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base, Frame, Project
from app.services.montage_board import _planned_shots_payload, build_montage_board

SHOT_1 = {
    "id": "S1-K1",
    "parent_id": None,
    "порядок": 1,
    "сцена": 1,
    "действие": "Аделфус входит во двор и оглядывается",
    "фон": "двор у трактира",
    "фон_код": "f01",
    "кто": "Аделфус (c01)",
    "где": "у ворот",
    "место": "двор",
    "план": "средний",
    "старт": "0.0",
    "конец": "2.5",
    "длительность": 2.5,
    "закадр": "Аделфус вошёл во двор.",
    "предметы": ["i01"],
}

SHOT_2 = {
    "id": "S1-K2",
    "parent_id": "S1-K1",
    "порядок": 2,
    "сцена": 1,
    "действие": "Оглядывает двери трактира",
    "фон": "двор у трактира",
    "фон_код": "f01",
    "кто": "Аделфус (c01)",
    "где": "перед дверью",
    "план": "крупный",
    "старт": "2.5",
    "конец": "5.0",
    "длительность": 2.5,
    "закадр": "Двери были заперты.",
    "предметы": [],
}


@pytest.fixture
async def session(tmp_path: Path) -> AsyncSession:
    db_path = tmp_path / "shots.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        yield s
    await engine.dispose()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    data_root = tmp_path / "data"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("app.settings.settings.data_dir", str(data_root))
    p = Project(id=43, slug="shots-test", topic="Тест", hero_mode="auto")
    p.data_dir.mkdir(parents=True, exist_ok=True)
    return p


@pytest.mark.asyncio
async def test_board_frames_carry_planned_shots(
    project: Project,
    session: AsyncSession,
) -> None:
    session.add(project)
    session.add(
        Frame(
            project_id=project.id,
            number=1,
            voiceover_text="Аделфус вошёл во двор. Двери были заперты.",
            attrs={"источник": "pk", "кадры": [SHOT_1, SHOT_2]},
            duration_seconds=5.0,
            status="planned",
        )
    )
    session.add(
        Frame(
            project_id=project.id,
            number=2,
            voiceover_text="Дальше по улице.",
            attrs={"источник": "pk"},
            status="planned",
        )
    )
    await session.flush()

    board = await build_montage_board(session, project)
    rows = board["frames"]

    assert len(rows) == 2
    first = rows[0]["planned_shots"]
    assert [shot["id"] for shot in first] == ["S1-K1", "S1-K2"]
    assert first[0]["действие"] == SHOT_1["действие"]
    assert first[0]["закадр"] == SHOT_1["закадр"]
    assert first[0]["фон_код"] == "f01"
    assert first[0]["parent_id"] is None
    assert first[1]["parent_id"] == "S1-K1"
    # Рефы шота: персонаж из «кто» и предмет из «предметы».
    assert [ref["id"] for ref in first[0]["character_refs"]] == ["c01"]
    assert [ref["id"] for ref in first[0]["item_refs"]] == ["i01"]
    assert first[0]["background_ref"]["code"] == "f01"

    # Кадр без плана шотов — пустой список, доска живёт по-старому.
    assert rows[1]["planned_shots"] == []
    assert board["shots_total"] == 2
    assert board["board_columns"] == 3


def test_planned_shots_image_from_images_dir(tmp_path: Path) -> None:
    """Still шота подхватывается из images/<id>.png, пока файла нет — None."""
    data_dir = tmp_path / "data"
    (data_dir / "images").mkdir(parents=True)
    (data_dir / "images" / "S1-K1.png").write_bytes(b"png")

    from types import SimpleNamespace

    frame = SimpleNamespace(attrs={"кадры": [SHOT_1]})
    payload = _planned_shots_payload(
        frame,
        data_dir=data_dir,
        chars_dir=data_dir / "characters",
        items_dir=data_dir / "items",
        backgrounds_dir=data_dir / "backgrounds",
        char_names={},
        item_names={},
    )
    assert payload[0]["image_url"]
    assert "S1-K1.png" in payload[0]["image_url"]
    assert payload[0]["end_image_url"] is None

    (data_dir / "shots").mkdir()
    (data_dir / "shots" / "S1-K1-END.png").write_bytes(b"png")
    payload = _planned_shots_payload(
        frame,
        data_dir=data_dir,
        chars_dir=data_dir / "characters",
        items_dir=data_dir / "items",
        backgrounds_dir=data_dir / "backgrounds",
        char_names={},
        item_names={},
    )
    assert payload[0]["end_image_url"]
    assert "S1-K1-END.png" in payload[0]["end_image_url"]


@pytest.mark.asyncio
async def test_board_used_refs_are_read_from_prompts_and_include_location(
    project: Project,
    session: AsyncSession,
) -> None:
    """Строка рефов кадра: реальные Image 1…N с локацией, а не только вложения."""
    location_path = project.data_dir / "backgrounds" / "square.png"
    location_path.parent.mkdir(parents=True, exist_ok=True)
    location_path.write_bytes(b"png")
    chars_dir = project.data_dir / "characters"
    items_dir = project.data_dir / "items"
    chars_dir.mkdir(parents=True, exist_ok=True)
    items_dir.mkdir(parents=True, exist_ok=True)
    (chars_dir / "c01.png").write_bytes(b"png")
    (items_dir / "p01.png").write_bytes(b"png")
    location = {
        "location_id": "temple_square",
        "code": "loc_hash",
        "path": str(location_path),
    }
    first = {
        **SHOT_1,
        "id": "S1-K1",
        "предметы": ["p01"],
        "место": "площадь перед храмом",
        "image_prompt": {
            "start": {
                "location": location,
                "reference_descriptions": [
                    "Image 1 — локация целиком: полный исходный лист.",
                    "Image 2 — внешность c01 «Лоргар»: плащ.",
                    "Image 3 — предмет p01 «кадила»: дым.",
                    "Image 4 — прошлый кадр S0-K9 (прошлый кадр той же сцены).",
                ],
                "shot_data": {
                    "reference_chain": {
                        "previous": {"shot_id": "S0-K9", "phase": "start", "name": "S0-K9"}
                    }
                },
            }
        },
    }
    second = {
        **SHOT_2,
        "image_prompt": {
            "start": {
                "location": location,
                "reference_descriptions": [
                    "Image 1 — локация целиком: полный исходный лист.",
                    "Image 2 — внешность c01 «Лоргар»: плащ.",
                ],
            },
            "end": {
                "location": location,
                "reference_descriptions": [
                    "Image 1 — локация целиком: полный исходный лист.",
                    "Image 2 — внешность c01 «Лоргар»: плащ.",
                    "Image 3 — прошлый кадр S1-K2 START (старт этого шота).",
                ],
                "shot_data": {
                    "reference_chain": {
                        "previous": {
                            "shot_id": "S1-K2",
                            "phase": "start",
                            "name": "S1-K2 START",
                        }
                    }
                },
            },
        },
    }
    session.add(project)
    session.add(
        Frame(
            project_id=project.id,
            number=1,
            voiceover_text="Аделфус вошёл во двор.",
            attrs={"кадры": [first, second]},
            status="planned",
        )
    )
    await session.flush()

    board = await build_montage_board(session, project)
    refs = board["frames"][0]["used_refs"]
    assert [ref["kind"] for ref in refs] == [
        "location",
        "character",
        "item",
        "previous",
        "previous",
    ]
    assert refs[0]["code"] == "temple_square"
    assert refs[0]["image_url"]
    assert refs[0]["phases"] == ["start", "end"]
    assert refs[1]["image_url"]
    assert refs[2]["code"] == "p01"
    # p01 не входит в c/i-алиасы, но файл items/p01.png реально есть.
    assert refs[2]["image_url"]
    assert refs[3]["code"] == "S0-K9"
    assert refs[3]["image_url"] is None
    assert refs[4]["code"] == "S1-K2"
    assert refs[4]["image_url"] is None
    # START/END одного и того же рефа — одна карточка, без дубля.
    assert len(refs) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("light_state", ["current", "missing", "unavailable"])
async def test_board_location_preview_matches_current_light_selection(
    project: Project,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    light_state: str,
) -> None:
    from unittest.mock import Mock
    from urllib.parse import parse_qs, urlparse

    base = project.data_dir / "backgrounds" / "square.png"
    lit = project.data_dir / "light_nodes" / "locations" / "square.png"
    for path in (base, lit):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"png")
    location = {"location_id": "temple_square", "path": str(base)}
    state = {
        "location": location,
        "reference_descriptions": ["Image 1 — локация целиком: полный исходный лист."],
    }
    loader = Mock(return_value=(
        {"temple_square": lit} if light_state == "current" else {},
        frozenset({"temple_square"}),
    ))
    if light_state == "unavailable":
        loader.side_effect = OSError("light data unavailable")
    monkeypatch.setattr(
        "app.services.plan_cinema.light_images.current_lit_locations", loader,
    )
    session.add(project)
    for number in (1, 2):
        card = {**SHOT_1, "id": f"S{number}-K1", "image_prompt": {
            "start": state, "end": state,
        }}
        session.add(Frame(
            project_id=project.id, number=number, voiceover_text="Тест.",
            attrs={"кадры": [card]}, status="planned",
        ))
    await session.flush()

    board = await build_montage_board(session, project)

    loader.assert_called_once_with(project)
    expected = lit if light_state == "current" else base
    assert len(board["frames"]) == 2
    for row in board["frames"]:
        for refs in (row["used_refs"], row["planned_shots"][0]["used_refs"]):
            assert len(refs) == 1
            assert refs[0]["phases"] == ["start", "end"]
            path = parse_qs(urlparse(refs[0]["image_url"]).query)["path"][0]
            assert Path(path) == expected
