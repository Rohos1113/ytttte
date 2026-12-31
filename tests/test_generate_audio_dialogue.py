"""Шаг «Озвучка» целиком: реплики → отдельные файлы → артефакт → audio_ready."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Artifact, ArtifactKind, Entity, Frame, Project, ProjectStatus
from app.orchestrator.steps import generate_audio

ffmpeg_available = shutil.which("ffmpeg") is not None
pytestmark = pytest.mark.skipif(not ffmpeg_available, reason="нужен ffmpeg")


async def _tone(path: Path, seconds: float = 0.45) -> None:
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


class FakeElevenLabs:
    """TTS-клиент без сети: тон вместо голоса, сигнатура как у ElevenLabsApi."""

    calls: list[dict]

    def __init__(self) -> None:
        self.calls = []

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


async def test_generate_audio_dialogue_step_saves_each_line(monkeypatch) -> None:
    from app.db import SessionLocal

    fake = FakeElevenLabs()
    monkeypatch.setattr(generate_audio, "ElevenLabsApi", lambda: fake)
    monkeypatch.setattr(generate_audio, "elevenlabs_api_configured", lambda: True)

    async with SessionLocal() as session:
        project = Project(
            title="dialogue-audio",
            slug="dialogue-audio",
            topic="t",
            status=ProjectStatus.generating_audio,
        )
        session.add(project)
        await session.flush()

        session.add_all(
            [
                Entity(
                    project_id=project.id,
                    type="character",
                    code="c01",
                    name="Амира",
                    attrs={"voice_id": "voice-amira", "voice_approved": True},
                ),
                Entity(
                    project_id=project.id,
                    type="character",
                    code="c02",
                    name="Миссис Битти",
                    attrs={"voice_id": "voice-beattie", "voice_approved": True},
                ),
            ]
        )
        session.add_all(
            [
                Frame(
                    project_id=project.id,
                    number=1,
                    voiceover_text="",
                    attrs={"речь": {"тип": "диалог", "реплики": [
                        {"кто": "c01", "текст": "Здравствуйте.", "эмоция": "приветливо"},
                        {"кто": "c02", "текст": "Добрый день.", "эмоция": "мягко"},
                    ]}},
                ),
                Frame(
                    project_id=project.id,
                    number=2,
                    voiceover_text="",
                    attrs={"речь": {"тип": "нет", "реплики": []}},
                ),
                Frame(
                    project_id=project.id,
                    number=3,
                    voiceover_text="",
                    attrs={"речь": {"тип": "монолог", "реплики": [
                        {"кто": "c01", "текст": "Я приеду.", "эмоция": "тихо, решительно"},
                    ]}},
                ),
            ]
        )
        await session.commit()

        project_id = project.id
        await generate_audio.run(session, project)
        await session.commit()

        project = await session.get(Project, project_id)
        assert project is not None
        assert project.status is ProjectStatus.audio_ready

        artifact = (
            await session.execute(
                select(Artifact)
                .where(Artifact.project_id == project_id, Artifact.kind == ArtifactKind.audio)
                .order_by(Artifact.id.desc())
                .limit(1)
            )
        ).scalar_one()
        meta = artifact.meta or {}
        assert meta["mode"] == "dialogue_lines"
        lines = meta["lines"]
        assert len(lines) == 3
        assert [line["speaker"] for line in lines] == ["c01", "c02", "c01"]
        assert [line["voice_id"] for line in lines] == ["voice-amira", "voice-beattie", "voice-amira"]
        assert [call["voice_id"] for call in fake.calls] == ["voice-amira", "voice-beattie", "voice-amira"]
        assert fake.calls[2]["voice_settings"] == {"stability": 0.75, "style": 0.35}

        # Каждая реплика — отдельный mp3, кадр и общий таймлайн — тоже файлы.
        audio_dir = project.data_dir / "audio"
        for line in lines:
            path = Path(line["file"])
            assert path.is_file(), path
        assert (audio_dir / "voice_full_placeholder").parent.is_dir()
        assert list(audio_dir.glob("voice_full_*.mp3"))
        assert all((audio_dir / f"frame_{n:03d}.mp3").is_file() for n in (1, 2, 3))

        frames = (
            (await session.execute(select(Frame).where(Frame.project_id == project_id)))
            .scalars()
            .all()
        )
        assert all(frame.duration_seconds and frame.duration_seconds > 0 for frame in frames)

