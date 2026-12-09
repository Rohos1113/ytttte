"""Тесты ядра проверки картинок монтажа: склейка листов, контракт, настройки, история.

Здесь только то, что не требует HTTP: сборка листа, промт, разбор ответа агента,
настройки в meta, индекс истории версий и «сделать активной».
Эндпоинты/фон-джобу проверяет ``tests/test_montage_check_api.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.contracts.errors import LlmContractError
from app.contracts.montage_check import MONTAGE_CHECK
from app.models import Base, Frame, Project
from app.services import db_v2
from app.services.montage_check_images import (
    FrameCtx,
    Sheet,
    _map_report,
    _split_sheets,
    apply_history_image,
    build_sheet_prompt,
    compose_sheet,
    list_frame_history,
)
from app.services.montage_check_meta import (
    DEFAULT_SETTINGS,
    append_history,
    list_agents,
    load_agent_prompt,
    read_history,
    read_results,
    read_settings,
    summary_of,
    write_results,
    write_settings,
)


def _png(path: Path, size: tuple[int, int] = (1080, 1920), color: tuple[int, int, int] = (90, 120, 160)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


# --------------------------------------------------------------------- листы


def test_compose_sheet_four_cells_glues_native_2x2(tmp_path: Path) -> None:
    cells = [(_png(tmp_path / f"f{i}.png", color=(20 * i, 90, 90)), f"{i} · кадр #{i}") for i in range(1, 5)]
    out = compose_sheet(cells, tmp_path / "sheet.png")

    with Image.open(out) as img:
        width, height = img.size
    # родной размер клетки 1080×1920 + разделитель 8: 2×2 = 2168×3848, без апскейла
    assert (width, height) == (2168, 3848)


def test_compose_sheet_two_cells_stacks_vertically(tmp_path: Path) -> None:
    cells = [(_png(tmp_path / "a.png"), "1 · кадр #1"), (_png(tmp_path / "b.png"), "2 · кадр #2")]
    out = compose_sheet(cells, tmp_path / "sheet2.png")

    with Image.open(out) as img:
        width, height = img.size
    assert (width, height) == (1080, 3848)


def test_compose_sheet_blank_cell_does_not_crash(tmp_path: Path) -> None:
    cells = [(_png(tmp_path / "a.png"), "1 · кадр #1"), (None, ""), (None, "")]
    out = compose_sheet(cells, tmp_path / "sheet3.png")
    assert out.is_file()


def test_compose_sheet_does_not_upscale(tmp_path: Path) -> None:
    cells = [(_png(tmp_path / f"small{i}.png", size=(540, 960)), f"{i} · кадр #{i}") for i in range(1, 5)]
    out = compose_sheet(cells, tmp_path / "small.png")
    with Image.open(out) as img:
        assert img.size == (1088, 1928)


# ------------------------------------------------------------------ контракт


def test_contract_parses_cells() -> None:
    parsed = MONTAGE_CHECK.parse(
        '{"cells":[{"frame":1,"verdict":"fail","score":0.2,"prompt_match":false,'
        '"problems":["не тот герой"]}],"summary":"одна ошибка"}'
    )
    assert parsed.payload.cells[0].verdict == "fail"
    assert parsed.payload.summary == "одна ошибка"


def test_contract_rejects_empty_cells() -> None:
    with pytest.raises(LlmContractError):
        MONTAGE_CHECK.parse('{"cells":[],"summary":"пусто"}')


def test_map_report_missing_cell_is_fail() -> None:
    sheet = Sheet(
        scene_no=1,
        index=1,
        path=Path("sheet_01_01.png"),
        cells=[
            FrameCtx(number=7, frame_id=1, scene_no=1, prompt="p1", image=None),
            FrameCtx(number=8, frame_id=2, scene_no=1, prompt="p2", image=None),
        ],
    )
    report = MONTAGE_CHECK.parse(
        '{"cells":[{"frame":1,"verdict":"pass","score":0.9,"prompt_match":true,"problems":[]}]}'
    ).payload
    verdicts = _map_report(sheet, report)
    assert verdicts[7]["verdict"] == "pass"
    assert verdicts[8]["verdict"] == "fail"
    assert "не вернул вердикт" in verdicts[8]["problems"][0]


def test_map_report_prompt_mismatch_forces_fail() -> None:
    sheet = Sheet(
        scene_no=2,
        index=1,
        path=Path("sheet_02_01.png"),
        cells=[FrameCtx(number=9, frame_id=3, scene_no=2, prompt="p", image=None)],
    )
    report = MONTAGE_CHECK.parse(
        '{"cells":[{"frame":1,"verdict":"pass","score":0.8,"prompt_match":false,"problems":[]}]}'
    ).payload
    verdict = _map_report(sheet, report)[9]
    assert verdict["verdict"] == "fail"
    assert any("промт" in p for p in verdict["problems"])


def test_build_sheet_prompt_lists_cells_and_prompts(tmp_path: Path) -> None:
    sheet = Sheet(
        scene_no=3,
        index=1,
        path=tmp_path / "s.png",
        cells=[
            FrameCtx(number=7, frame_id=1, scene_no=3, prompt="девушка у окна", image=None),
            FrameCtx(number=8, frame_id=2, scene_no=3, prompt="девушка уходит", image=None),
        ],
    )
    prompt = build_sheet_prompt("ТЕЛО ПРОМТА", task="строгая проверка", sheet=sheet)
    assert "ТЕЛО ПРОМТА" in prompt
    assert "строгая проверка" in prompt
    assert "клетка 1: кадр #7" in prompt
    assert "девушка уходит" in prompt
    assert "#8" in prompt  # номер кадра проекта должен быть в промте


# --------------------------------------------------------------- настройки


def test_settings_defaults(project: Project) -> None:
    settings = read_settings(project)
    assert settings == DEFAULT_SETTINGS
    assert [a["id"] for a in list_agents()] == ["default", "soft", "strict"]
    assert load_agent_prompt("strict").startswith("Ты — строгий арт-директор")


def test_settings_validation_and_clamp(project: Project) -> None:
    saved = write_settings(project, {"mode": "auto", "max_regens": 99, "task": " x "})
    assert saved["mode"] == "auto"
    assert saved["max_regens"] == 5
    assert saved["task"] == "x"

    with pytest.raises(ValueError):
        write_settings(project, {"mode": "как-нибудь"})
    with pytest.raises(ValueError):
        write_settings(project, {"kind": "video"})
    with pytest.raises(ValueError):
        write_settings(project, {"agent": "нет-такого"})
    with pytest.raises(ValueError):
        write_settings(project, {"mode": "auto", "лишнее": 1})


def test_results_and_summary(project: Project) -> None:
    write_results(project, {"7": {"verdict": "pass"}, "8": {"verdict": "fail"}, "9": {"verdict": "skip"}})
    results = read_results(project)
    assert summary_of(results) == {
        "total": 3,
        "pass": 1,
        "fail": 1,
        "skip": 1,
        "wait": 0,
        "regenerated": 0,
    }
    # action из правил прогона: fail ждёт команды, переделанный кадр считается отдельно.
    write_results(
        project,
        {
            "10": {"verdict": "fail", "action": "wait"},
            "11": {"verdict": "pass", "action": "regenerated"},
        },
    )
    summary = summary_of(read_results(project))
    assert summary["wait"] == 1
    assert summary["regenerated"] == 1


def test_history_keeps_one_active_version_per_frame(project: Project) -> None:
    append_history(project, [{"frame_number": 7, "file": "a.png", "path": "/x/a.png", "source": "generated"}])
    append_history(project, [{"frame_number": 7, "file": "b.png", "path": "/x/b.png", "source": "regen"}])
    history = read_history(project)
    assert [h["file"] for h in history[:2]] == ["b.png", "a.png"]
    active = [h for h in history if h["active"]]
    assert len(active) == 1 and active[0]["file"] == "b.png"


# ---------------------------------------------------- сцены → листы (чистая)


def test_split_sheets_groups_frames_by_scene(tmp_path: Path) -> None:
    image = _png(tmp_path / "scenes" / "frame_007_abcd.png")
    frames = {}
    for number in range(1, 7):
        frames[number] = FrameCtx(
            number=number,
            frame_id=number,
            scene_no=1 if number <= 5 else 2,
            prompt=f"p{number}",
            image=image,
        )
    sheets, skipped = _split_sheets(tmp_path, frames)

    # Сцена 1: 5 кадров → лист 4 + одиночка skip; сцена 2: 1 кадр → skip.
    assert len(sheets) == 1
    assert [c.number for c in sheets[0].cells] == [1, 2, 3, 4]
    assert skipped[5]["problems"] == ["мало картинок для листа"]
    assert skipped[6]["problems"] == ["мало картинок для листа"]


def test_split_sheets_marks_frames_without_image(tmp_path: Path) -> None:
    frames = {
        1: FrameCtx(number=1, frame_id=1, scene_no=1, prompt="p1", image=None),
        2: FrameCtx(number=2, frame_id=2, scene_no=1, prompt="p2", image=_png(tmp_path / "scenes" / "frame_002_a.png")),
        3: FrameCtx(number=3, frame_id=3, scene_no=1, prompt="p3", image=_png(tmp_path / "scenes" / "frame_003_a.png")),
    }
    sheets, skipped = _split_sheets(tmp_path, frames)
    assert skipped[1]["problems"] == ["нет картинки кадра"]
    assert len(sheets) == 1
    assert [c.number for c in sheets[0].cells] == [2, 3]


# ------------------------------------------------------------ история версий


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    data_root = tmp_path / "data"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("app.settings.settings.data_dir", str(data_root))
    return Project(id=71, slug="check-api", topic="t", hero_mode="auto")


@pytest.fixture
async def session(tmp_path: Path) -> AsyncSession:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'check.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await db_v2.migrate_db_v2_schema(conn)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        yield s
    await engine.dispose()


def test_list_frame_history_merges_current_and_archive(project: Project) -> None:
    scenes = project.data_dir / "scenes"
    old = project.data_dir / "old" / "scenes"
    current = _png(scenes / "frame_007_new.png")
    archived = _png(old / "20260101_120000_frame_007_old.png")

    items = list_frame_history(project, 7)
    by_file = {item["file"]: item for item in items}
    assert by_file[current.name]["active"] is True
    assert by_file[archived.name]["source"] == "archive"
    assert by_file[archived.name]["url"].startswith("/api/files?path=")


@pytest.mark.asyncio
async def test_apply_history_image_switches_active(session: AsyncSession, project: Project) -> None:
    session.add(project)
    session.add(Frame(project_id=project.id, number=7, voiceover_text="v", image_prompt="p"))
    await session.flush()

    scenes = project.data_dir / "scenes"
    old = project.data_dir / "old" / "scenes"
    _png(scenes / "frame_007_current.png")
    chosen = _png(old / "20260101_000000_frame_007_pick.png")

    result = await apply_history_image(session, project, 7, chosen.name)
    await session.flush()

    assert result["ok"] is True
    assert result["image_url"].startswith("/api/files?path=")
    active = [
        p for p in scenes.glob("frame_007_*.png") if "_s2_" not in p.name and "parent" not in p.name
    ]
    assert len(active) == 1
    assert active[0].read_bytes() == chosen.read_bytes()
    # прежняя активная уехала в архив
    assert any("frame_007_current" in p.name for p in old.rglob("*.png"))
    history = read_history(project)
    assert history[0]["frame_number"] == 7 and history[0]["active"] is True
