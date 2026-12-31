"""Диалоговая озвучка: отдельный файл на реплику и общий таймлайн."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models import Frame
from app.services.dialogue_audio import (
    DEFAULT_LINE_GAP_S,
    _line_settings,
    clear_line_audio,
    lines_dir,
    split_by_frame,
    synthesize_dialogue_audio,
)
from app.services.voice_cast import collect_dialogue_lines

ffmpeg_available = shutil.which("ffmpeg") is not None
pytestmark = pytest.mark.skipif(not ffmpeg_available, reason="нужен ffmpeg")


async def _tone(path: Path, seconds: float = 0.4) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=44100:duration={seconds}",
        "-ac",
        "1",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "128k",
        str(path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await proc.communicate()
    assert proc.returncode == 0


class FakeTts:
    """11Labs-совместимый клиент: пишет тон вместо обращения в сеть."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def tts(
        self,
        text: str,
        out_path: Path,
        *,
        timeout: float = 300,
        voice_id: str | None = None,
        project_id: int | None = None,
        voice_settings: dict[str, float] | None = None,
        audio_tag: str | None = None,
    ) -> Path:
        self.calls.append(
            {
                "text": text,
                "voice_id": voice_id,
                "voice_settings": voice_settings,
                "audio_tag": audio_tag,
            }
        )
        await _tone(out_path)
        return out_path


def _frames() -> list[Frame]:
    return [
        Frame(number=1, project_id=1, attrs={"речь": {"тип": "диалог", "реплики": [
            {"кто": "c01", "текст": "Здравствуй, Амира.", "эмоция": "приветливо"},
            {"кто": "c02", "текст": "Здравствуйте, миссис Битти.", "эмоция": "вежливо"},
        ]}}),
        Frame(number=2, project_id=1, attrs={"речь": {"тип": "нет", "реплики": []}}),
        Frame(number=3, project_id=1, attrs={"речь": {"тип": "монолог", "реплики": [
            {"кто": "c01", "текст": "Я приеду.", "эмоция": "тихо, решительно"},
        ]}}),
    ]


def test_line_settings_returns_emotion_voice_settings() -> None:
    settings = _line_settings("тихо, решительно")
    assert settings["voice_settings"] == {"stability": 0.75, "style": 0.35}
    assert settings["audio_tag"] is None  # v2-модель по умолчанию — тег не нужен


def test_split_by_frame_groups_and_sorts() -> None:
    lines = collect_dialogue_lines(_frames())
    grouped = split_by_frame(lines)
    assert sorted(grouped) == [1, 3]
    assert [line.order for line in grouped[1]] == [1, 2]


async def test_dialogue_synthesis_saves_each_line_and_full_timeline(tmp_path: Path) -> None:
    audio_dir = tmp_path / "audio"
    frames = _frames()
    lines = collect_dialogue_lines(frames)
    characters = {
        "c01": {"code": "c01", "name": "Амира", "voice_id": "voice-amira", "approved": True},
        "c02": {"code": "c02", "name": "Миссис Битти", "voice_id": "voice-beattie", "approved": True},
    }
    project = SimpleNamespace(id=5, data_dir=tmp_path)
    api = FakeTts()

    result = await synthesize_dialogue_audio(
        api,
        project=project,
        frames=frames,
        lines=lines,
        characters=characters,
        audio_dir=audio_dir,
        line_gap_s=DEFAULT_LINE_GAP_S,
    )

    assert [clip.frame_number for clip in result.clips] == [1, 2, 3]
    assert result.duration > 0
    assert len(result.lines) == 3
    # Каждая реплика — отдельный файл на диске, голос и эмоция из сцены.
    for line in result.lines:
        assert line.path.is_file()
        assert line.path.parent == lines_dir(audio_dir)
        assert line.voice_id in {"voice-amira", "voice-beattie"}
    assert result.full_path.is_file()
    assert result.words, "пропорциональные таймкоды нужны для субтитров"
    # Голос кадра 2 (без речи) — тишина, но кадр в таймлайне присутствует.
    assert result.clips[1].start_ts >= result.clips[0].end_ts
    assert result.clips[-1].end_ts == pytest.approx(result.duration, abs=0.05)
    assert [call["voice_id"] for call in api.calls] == ["voice-amira", "voice-beattie", "voice-amira"]
    assert api.calls[2]["voice_settings"] == {"stability": 0.75, "style": 0.35}


async def test_dialogue_synthesis_requires_voice(tmp_path: Path) -> None:
    frames = _frames()
    lines = collect_dialogue_lines(frames)
    with pytest.raises(RuntimeError, match="голос не выбран"):
        await synthesize_dialogue_audio(
            FakeTts(),
            project=SimpleNamespace(id=5, data_dir=tmp_path),
            frames=frames,
            lines=lines,
            characters={"c01": {"code": "c01", "voice_id": ""}, "c02": {"code": "c02", "voice_id": ""}},
            audio_dir=tmp_path / "audio",
        )


async def test_clear_line_audio_removes_old_files(tmp_path: Path) -> None:
    folder = lines_dir(tmp_path / "audio")
    await _tone(folder / "001_01_c01.mp3")
    assert clear_line_audio(tmp_path / "audio") == 1
    assert not (folder / "001_01_c01.mp3").exists()
