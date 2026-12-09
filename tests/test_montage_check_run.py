"""Интеграционный тест прогона проверки картинок: notify и auto-режим.

LLM не зовём — подменяем ``_ask_sheet``; генерацию не зовём — подменяем
``_regen_frame``. Проверяем то, что видит UI: прогресс в meta, вердикты по
кадрам, запись в историю и лимиты перегенераций.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import Frame, Project
from app.services import montage_check_images as mci
from app.services.montage_check_meta import read_history, read_job, read_results, write_settings


def _png(path: Path, color: tuple[int, int, int] = (90, 120, 160)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1080, 1920), color).save(path)
    return path


async def _seed_project(slug: str = "run-check") -> tuple[int, Path]:
    """Проект с 4 кадрами и картинками (одна сцена)."""
    async with session_scope() as session:
        project = Project(id=901, slug=slug, topic="t", hero_mode="auto")
        session.add(project)
        await session.flush()
        for number in range(1, 5):
            session.add(
                Frame(
                    project_id=project.id,
                    number=number,
                    sort_key=float(number * 10),
                    voiceover_text=f"vo {number}",
                    image_prompt=f"промт кадра {number}",
                )
            )
        await session.flush()
        data_dir = Path(project.data_dir)
    scenes = data_dir / "scenes"
    for number in range(1, 5):
        _png(scenes / f"frame_{number:03d}_seed.png", color=(40 * number, 90, 90))
    return 901, data_dir


def _pass_cells(count: int) -> str:
    cells = ",".join(
        f'{{"frame":{i},"verdict":"pass","score":0.9,"prompt_match":true,"problems":[]}}'
        for i in range(1, count + 1)
    )
    return f'{{"cells":[{cells}],"summary":"ok"}}'


@pytest.mark.asyncio
async def test_notify_mode_writes_verdicts_and_done_job(monkeypatch: pytest.MonkeyPatch) -> None:
    project_id, _data_dir = await _seed_project("run-notify")
    asked: list[str] = []

    async def fake_ask(project_id: int, prompt: str, sheet) -> object:
        asked.append(sheet.path.name)
        from app.contracts.montage_check import MONTAGE_CHECK

        return MONTAGE_CHECK.parse(_pass_cells(len(sheet.cells))).payload

    async def fake_regen(*_args, **_kwargs) -> Path:  # pragma: no cover - не должен зваться
        raise AssertionError("notify-режим не перегенерирует кадры")

    monkeypatch.setattr(mci, "_ask_sheet", fake_ask)
    monkeypatch.setattr(mci, "_regen_frame", fake_regen)

    result = await mci.run_image_check(project_id)

    assert result["error"] is None
    assert result["pass"] == 4
    assert result["fail"] == 0
    assert result["sheets"] == 1
    assert result["regenerated"] == 0
    assert asked == ["sheet_001_01.png"]

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        job = read_job(project)
        results = read_results(project)
        history = read_history(project)
    assert job["status"] == "done"
    assert job["total"] == 1 and job["done"] == 1
    assert results["1"]["verdict"] == "pass"
    assert results["1"]["sheet"] == "sheet_001_01.png"
    assert results["1"]["cell"] == 1
    # правило: pass → пропускаем, кадров «на решение» нет
    assert results["1"]["action"] == mci.ACTION_SKIP
    assert result["wait"] == 0 and result["wait_frames"] == []
    assert "model" in result
    # каждая версия картинки попала в историю и активна
    active = [h for h in history if h["active"]]
    assert {h["frame_number"] for h in active} == {1, 2, 3, 4}


@pytest.mark.asyncio
async def test_auto_mode_regenerates_failed_frame_and_rechecks(monkeypatch: pytest.MonkeyPatch) -> None:
    project_id, data_dir = await _seed_project("run-auto")
    calls = {"ask": 0, "regen": 0}

    async def fake_ask(project_id: int, prompt: str, sheet) -> object:
        from app.contracts.montage_check import MONTAGE_CHECK

        calls["ask"] += 1
        if calls["ask"] == 1:
            # первый прогон: первый кадр не соответствует промту
            body = (
                '{"cells":[{"frame":1,"verdict":"fail","score":0.3,"prompt_match":false,'
                '"problems":["не тот фон"]},'
                + ",".join(
                    f'{{"frame":{i},"verdict":"pass","score":0.9,"prompt_match":true,"problems":[]}}'
                    for i in range(2, len(sheet.cells) + 1)
                )
                + '],"summary":"один плохой"}'
            )
            return MONTAGE_CHECK.parse(body).payload
        return MONTAGE_CHECK.parse(_pass_cells(len(sheet.cells))).payload

    async def fake_regen(project_id: int, number: int, *, new_prompt: str | None = None) -> Path:
        calls["regen"] += 1
        return _png(data_dir / "scenes" / f"frame_{number:03d}_{uuid.uuid4().hex[:8]}.png", color=(10, 200, 10))

    monkeypatch.setattr(mci, "_ask_sheet", fake_ask)
    monkeypatch.setattr(mci, "_regen_frame", fake_regen)

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        write_settings(project, {"mode": "auto", "max_regens": 1, "max_rechecks": 1})

    result = await mci.run_image_check(project_id)

    assert result["error"] is None
    assert calls["regen"] == 1
    assert result["regenerated"] == 1
    assert result["rechecks"] == 1
    assert result["fail"] == 0
    assert result["pass"] == 4
    # первый ответ (fail) + перепроверка после регена (pass)
    assert calls["ask"] == 2

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        results = read_results(project)
        history = read_history(project)
        job = read_job(project)
    assert results["1"]["verdict"] == "pass"
    assert results["1"]["regen_round"] == 1
    # правило: переделали и прошло → кадр принят, человеку решать нечего
    assert results["1"]["action"] == mci.ACTION_REGENERATED
    assert result["wait"] == 0
    frame1_versions = [h for h in history if h["frame_number"] == 1]
    assert len(frame1_versions) >= 2
    assert any(h["source"] == "regen" for h in frame1_versions)
    assert job["status"] == "done"
    assert job["result"]["regenerated"] == 1


@pytest.mark.asyncio
async def test_run_marks_frames_without_images_as_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    project_id, data_dir = await _seed_project("run-skip")
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        session.add(
            Frame(
                project_id=project.id,
                number=5,
                sort_key=50.0,
                voiceover_text="vo 5",
                image_prompt="промт кадра 5",
            )
        )
        await session.flush()
    # кадр 5 без картинки; кадр 3 лишаем картинки → сцена 4 кадра: 1,2,4 + пусто
    for path in (data_dir / "scenes").glob("frame_003_*.png"):
        path.unlink()

    async def fake_ask(project_id: int, prompt: str, sheet) -> object:
        from app.contracts.montage_check import MONTAGE_CHECK

        return MONTAGE_CHECK.parse(_pass_cells(len(sheet.cells))).payload

    monkeypatch.setattr(mci, "_ask_sheet", fake_ask)
    result = await mci.run_image_check(project_id)

    assert result["skip"] == 2  # кадр 3 (нет картинки) + кадр 5 (одиночка)
    assert result["pass"] == 3

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        results = read_results(project)
    assert results["3"]["problems"] == ["нет картинки кадра"]
    assert results["5"]["problems"] == ["нет картинки кадра"]
    assert (await _frames_count(project_id)) == 5


@pytest.mark.asyncio
async def test_notify_mode_marks_bad_frames_as_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """notify: брак не чиним — кадр уходит в ``wait_frames`` и ждёт команды человека."""
    project_id, _data_dir = await _seed_project("run-wait")

    async def fake_ask(project_id: int, prompt: str, sheet) -> object:
        import json

        from app.contracts.montage_check import MONTAGE_CHECK

        cells = []
        for idx in range(1, len(sheet.cells) + 1):
            bad = idx == 2
            cells.append(
                {
                    "frame": idx,
                    "verdict": "fail" if bad else "pass",
                    "score": 0.5,
                    "prompt_match": not bad,
                    "problems": ["нет героя в кадре"] if bad else [],
                }
            )
        body = json.dumps({"cells": cells, "summary": "один плохой"}, ensure_ascii=False)
        return MONTAGE_CHECK.parse(body).payload

    monkeypatch.setattr(mci, "_ask_sheet", fake_ask)

    result = await mci.run_image_check(project_id)

    assert result["fail"] == 1
    assert result["wait"] == 1
    assert result["wait_frames"] == [2]

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        job = read_job(project)
        results = read_results(project)
    assert job["result"]["wait_frames"] == [2]
    assert results["2"]["action"] == mci.ACTION_WAIT
    assert results["2"]["problems"] == ["нет героя в кадре"]
    assert results["1"]["action"] == mci.ACTION_SKIP


@pytest.mark.asyncio
async def test_run_records_check_model_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Модель проверки из настроек видна в результате прогона (а не «как получилось»)."""
    project_id, _data_dir = await _seed_project("run-model")

    async def fake_ask(project_id: int, prompt: str, sheet) -> object:
        from app.contracts.montage_check import MONTAGE_CHECK

        return MONTAGE_CHECK.parse(_pass_cells(len(sheet.cells))).payload

    monkeypatch.setattr(mci, "_ask_sheet", fake_ask)
    from app.settings import settings

    monkeypatch.setattr(settings, "image_check_provider", "52pay")
    monkeypatch.setattr(settings, "image_check_model", "qwen3.8-flash")
    monkeypatch.setattr(settings, "pay52_qwen_key", "test-qwen-key")

    result = await mci.run_image_check(project_id)
    assert result["model"] == "52pay qwen3.8-flash"

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        job = read_job(project)
    assert job["result"]["model"] == "52pay qwen3.8-flash"


async def _frames_count(project_id: int) -> int:
    async with session_scope() as session:
        rows = (await session.execute(select(Frame).where(Frame.project_id == project_id))).scalars().all()
        return len(rows)


@pytest.mark.asyncio
async def test_auto_mode_regenerates_with_prompt_from_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Агент вернул ``regen_prompt`` — перегенерируем ИМ, а не старым промтом кадра."""
    project_id, data_dir = await _seed_project("run-regen-prompt")
    calls = {"ask": 0, "prompt": None}

    new_prompt = "Тот же маг, но рука с пером не мохнатая и чернильница стоит на столе"

    async def fake_ask(project_id: int, prompt: str, sheet) -> object:
        from app.contracts.montage_check import MONTAGE_CHECK

        calls["ask"] += 1
        if calls["ask"] == 1:
            body = (
                '{"cells":[{"frame":1,"verdict":"fail","score":0.2,"prompt_match":false,'
                '"problems":["рука выглядит как меховая лапа"],'
                f'"regen_prompt":"{new_prompt}"}},'
                + ",".join(
                    f'{{"frame":{i},"verdict":"pass","score":0.9,"prompt_match":true,"problems":[]}}'
                    for i in range(2, len(sheet.cells) + 1)
                )
                + '],"summary":"один плохой"}'
            )
            return MONTAGE_CHECK.parse(body).payload
        return MONTAGE_CHECK.parse(_pass_cells(len(sheet.cells))).payload

    async def fake_regen(project_id: int, number: int, *, new_prompt: str | None = None) -> Path:
        calls["prompt"] = new_prompt
        return _png(
            data_dir / "scenes" / f"frame_{number:03d}_{uuid.uuid4().hex[:8]}.png",
            color=(10, 200, 10),
        )

    monkeypatch.setattr(mci, "_ask_sheet", fake_ask)
    monkeypatch.setattr(mci, "_regen_frame", fake_regen)

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        write_settings(project, {"mode": "auto", "max_regens": 1, "max_rechecks": 1})

    result = await mci.run_image_check(project_id)

    assert calls["prompt"] == new_prompt
    assert result["regen_prompt_frames"] == [1]
    assert result["regenerated"] == 1
    # Свежий pass после перепроверки не теряет промт, которым переделали кадр.
    assert result["frames"][1]["regen_prompt"] == new_prompt
    assert result["frames"][1]["action"] == "regenerated"

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        history = read_history(project)
        job = read_job(project)
    assert job["result"]["regen_prompt_frames"] == [1]
    regen = [h for h in history if h["frame_number"] == 1 and h["source"] == "regen"]
    assert regen and regen[-1]["regen_prompt"] == new_prompt


@pytest.mark.asyncio
async def test_failed_regen_keeps_prompt_and_counts_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    """Генерация провалилась — промт агента остаётся у кадра и попадает в счётчик."""
    project_id, _data_dir = await _seed_project("run-regen-fail")
    new_prompt = "Тот же интерьер, но общий план комнаты без крупной руки"

    async def fake_ask(project_id: int, prompt: str, sheet) -> object:
        import json

        from app.contracts.montage_check import MONTAGE_CHECK

        cells = [
            {
                "frame": idx,
                "verdict": "fail" if idx == 1 else "pass",
                "score": 0.3,
                "prompt_match": idx != 1,
                "problems": ["крупный план вместо общего"] if idx == 1 else [],
                "regen_prompt": new_prompt if idx == 1 else None,
            }
            for idx in range(1, len(sheet.cells) + 1)
        ]
        return MONTAGE_CHECK.parse(
            json.dumps({"cells": cells, "summary": "плохой"}, ensure_ascii=False)
        ).payload

    async def fake_regen(*_args, **_kwargs) -> Path:
        raise RuntimeError("pay52: запрошен 2560x1440, получен 550x2560")

    monkeypatch.setattr(mci, "_ask_sheet", fake_ask)
    monkeypatch.setattr(mci, "_regen_frame", fake_regen)

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        write_settings(project, {"mode": "auto", "max_regens": 1, "max_rechecks": 1})

    result = await mci.run_image_check(project_id)

    frame = result["frames"][1]
    assert frame["verdict"] == "fail"
    assert frame["action"] == mci.ACTION_WAIT
    assert frame["regen_prompt"] == new_prompt
    assert result["regen_prompt_frames"] == [1]
    assert result["regenerated"] == 0
    assert any("перегенерация не удалась" in p for p in frame["problems"])


@pytest.mark.asyncio
async def test_check_only_never_regenerates_in_auto_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """``check_only`` — проверка без генерации: режим auto не переделывает картинки."""
    project_id, _data_dir = await _seed_project("run-check-only")

    async def fake_ask(project_id: int, prompt: str, sheet) -> object:
        import json

        from app.contracts.montage_check import MONTAGE_CHECK

        cells = [
            {
                "frame": idx,
                "verdict": "fail" if idx == 1 else "pass",
                "score": 0.4,
                "prompt_match": idx != 1,
                "problems": ["не тот фон"] if idx == 1 else [],
            }
            for idx in range(1, len(sheet.cells) + 1)
        ]
        return MONTAGE_CHECK.parse(
            json.dumps({"cells": cells, "summary": "плохой"}, ensure_ascii=False)
        ).payload

    async def fake_regen(*_args, **_kwargs) -> Path:  # pragma: no cover - не должен зваться
        raise AssertionError("check_only не перегенерирует кадры")

    monkeypatch.setattr(mci, "_ask_sheet", fake_ask)
    monkeypatch.setattr(mci, "_regen_frame", fake_regen)

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        write_settings(project, {"mode": "auto", "max_regens": 1, "max_rechecks": 1})

    result = await mci.run_image_check(project_id, check_only=True)

    assert result["regenerated"] == 0
    assert result["check_only"] is True
    assert result["mode"] == "notify"
    assert result["wait_frames"] == [1]
    # настройки проекта не переписаны: режим остался auto
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        from app.services.montage_check_meta import read_settings

        assert read_settings(project)["mode"] == "auto"


def test_sheet_prompt_requires_regen_prompt() -> None:
    """Промт листа требует обновлённый промт и объясняет, как его писать."""
    sheet = mci.Sheet(
        scene_no=1,
        index=1,
        path=Path("sheet.png"),
        cells=[
            mci.FrameCtx(number=1, frame_id=1, scene_no=1, prompt="промт кадра 1", image=None),
            mci.FrameCtx(number=2, frame_id=2, scene_no=1, prompt="", image=None),
        ],
    )
    prompt = mci.build_sheet_prompt("правила", task="", sheet=sheet)
    assert "regen_prompt" in prompt
    assert "ПРОМТ ДЛЯ ПЕРЕГЕНЕРАЦИИ" in prompt
    assert "ПОЛНЫЙ" in prompt
    assert "промт кадра 1" in prompt


def test_contract_keeps_regen_prompt_only_for_fail() -> None:
    """regen_prompt чистится от пробелов и не остаётся у принятого кадра."""
    from app.contracts.montage_check import MONTAGE_CHECK

    report = MONTAGE_CHECK.parse(
        '{"cells":[{"frame":1,"verdict":"fail","problems":["x"],"regen_prompt":"  новый промт  "},'
        '{"frame":2,"verdict":"pass","problems":[],"regen_prompt":"мусор"}],"summary":""}'
    ).payload
    assert report.cells[0].regen_prompt == "новый промт"
    assert report.cells[1].regen_prompt == "мусор"  # контракт не режет — режет _map_report
    sheet = mci.Sheet(
        scene_no=1,
        index=1,
        path=Path("sheet.png"),
        cells=[
            mci.FrameCtx(number=1, frame_id=1, scene_no=1, prompt="", image=None),
            mci.FrameCtx(number=2, frame_id=2, scene_no=1, prompt="", image=None),
        ],
    )
    mapped = mci._map_report(sheet, report)
    assert mapped[1]["regen_prompt"] == "новый промт"
    assert mapped[2]["regen_prompt"] is None
