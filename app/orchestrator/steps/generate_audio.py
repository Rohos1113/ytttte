"""Шаг 10: озвучка — VO из БД (Frame.voiceover_text).

Готовый mp3 на диске → только Whisper (без 11Labs).
Иначе: TTS по ячейкам → voice_full → Whisper внутри synthesize_per_frame_audio.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bots.browser import browser_session
from app.bots.elevenlabs import ElevenLabsBot
from app.bots.elevenlabs_api import ElevenLabsApi, elevenlabs_api_configured
from app.models import (
    Artifact,
    ArtifactKind,
    Frame,
    Project,
    ProjectStatus,
)
from app.services.artifact_recovery import (
    recover_audio_from_disk,
    recover_scene_videos_from_disk,
    recover_whisper_from_disk,
)
from app.services.asr import active_asr_backend
from app.services.frame_audio import (
    FrameAudioClip,
    align_existing_voice_full,
    find_voice_full_on_disk,
    synthesize_per_frame_audio,
)
from app.services.mapper import extract_local_frame_words
from app.services.media_probe import probe_duration
from app.services.whisper import WordTS, dump_words_json
from app.settings import settings


async def _latest_artifact(
    session: AsyncSession,
    project_id: int,
    kind: ArtifactKind,
) -> Artifact | None:
    return (
        await session.execute(
            select(Artifact)
            .where(
                Artifact.project_id == project_id,
                Artifact.kind == kind,
            )
            .order_by(Artifact.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def _bounded(value: Any, minimum: float, maximum: float, default: float) -> float:
    """Паузы диалоговой озвучки: значение из UI в разумных пределах."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return min(maximum, max(minimum, number))


async def _persist_audio_results(
    session: AsyncSession,
    project: Project,
    frames: list[Frame],
    clips: list[FrameAudioClip],
    full_audio_path: Path,
    words: list[WordTS],
    audio_dir: Path,
    *,
    source: str,
    cells: list[tuple[int, str]] | None = None,
    extra_meta: dict[str, Any] | None = None,
) -> None:
    for fr in frames:
        clip = next(c for c in clips if c.frame_number == fr.number)
        fr.start_ts = clip.start_ts
        fr.end_ts = clip.end_ts
        fr.duration_seconds = clip.duration

    audio_duration = await probe_duration(full_audio_path)
    expected = clips[-1].end_ts if clips else 0.0
    if abs(audio_duration - expected) > 0.15:
        logger.warning(
            "[#{}] voice_full duration {:.2f}s != sum clips {:.2f}s",
            project.id,
            audio_duration,
            expected,
        )

    clip_meta = [
        {
            "frame_number": c.frame_number,
            "start_ts": c.start_ts,
            "end_ts": c.end_ts,
            "duration": c.duration,
            "text": c.text,
        }
        for c in clips
    ]
    session.add(
        Artifact(
            project_id=project.id,
            kind=ArtifactKind.audio,
            uuid=uuid.uuid4().hex,
            path=str(full_audio_path),
            meta={
                "mode": "disk_whisper" if source == "disk_whisper" else "per_frame",
                "source": source,
                "clip_count": len(clips),
                "clips": clip_meta,
                **(extra_meta or {}),
            },
        )
    )
    await session.flush()

    frame_segments = [
        {
            "frame_number": clip.frame_number,
            "start_ts": clip.start_ts,
            "end_ts": clip.end_ts,
            "text": clip.text,
            "words": [
                {
                    "word": w.word,
                    "start": w.start,
                    "end": w.end,
                    "prob": w.prob,
                }
                for w in extract_local_frame_words(words, clip.start_ts, clip.end_ts)
            ],
        }
        for clip in clips
    ]
    words_path = audio_dir / f"words_{uuid.uuid4().hex[:8]}.json"
    dump_words_json(words, words_path, frames=frame_segments)
    whisper_meta: dict[str, str] = {}
    if cells:
        from app.services.frame_timeline_sync import _r49_content_hash

        whisper_meta["r49_hash"] = _r49_content_hash(cells)
    art_uuid = uuid.uuid4().hex
    session.add(
        Artifact(
            project_id=project.id,
            kind=ArtifactKind.whisper_words,
            uuid=art_uuid,
            path=str(words_path),
            meta=whisper_meta or None,
        )
    )
    from app.services.asr import active_asr_backend
    from app.services.asr_words_store import replace_project_asr_words

    await replace_project_asr_words(
        session,
        project.id,
        words,
        backend=active_asr_backend(),
        artifact_uuid=art_uuid,
        frame_segments=frame_segments,
    )

    logger.info(
        "[#{}] generate_audio done: {} frames, {:.2f}s total, {} whisper words ({})",
        project.id,
        len(clips),
        clips[-1].end_ts if clips else 0.0,
        len(words),
        source,
    )


async def _finalize_audio_ready(
    session: AsyncSession,
    project: Project,
) -> bool:
    from app.services.post_step_validate import finalize_or_retry

    if not await finalize_or_retry(
        session,
        project,
        step="audio",
        ready_status=ProjectStatus.audio_ready,
        running_status=ProjectStatus.generating_audio,
    ):
        return False

    project.status = ProjectStatus.audio_ready
    await session.flush()
    return True


async def run(
    session: AsyncSession,
    project: Project,
    bot: Any = None,
    *,
    force_full_asr: bool = False,
) -> None:
    if project.status is not ProjectStatus.generating_audio:
        return
    logger.info("[#{}] generate_audio starting (per-frame TTS, VO from DB)", project.id)

    await recover_scene_videos_from_disk(session, project)
    await recover_audio_from_disk(session, project)
    if force_full_asr:
        logger.info(
            "[#{}] generate_audio: remount — полный ASR по voice_full, stale words.json игнорируем",
            project.id,
        )
    else:
        await recover_whisper_from_disk(session, project)

    from app.services.db_v2 import live_frames

    # Архив прежнего разбиения по плану (1000xx) не озвучиваем.
    frames = live_frames(
        list(
            (
                await session.execute(
                    select(Frame).where(Frame.project_id == project.id).order_by(Frame.number)
                )
            )
            .scalars()
            .all()
        )
    )
    if not frames:
        raise RuntimeError("нет кадров")

    # Диалоговая озвучка: у каждой реплики свой персонаж, голос и эмоция.
    # Включается сама, когда в сценах есть речь. Без утверждённых голосов
    # шаг не стартует: иначе платный синтез уйдёт «голосом по умолчанию»
    # и персонажи заговорят одним голосом.
    from app.services.dialogue_audio import synthesize_dialogue_audio
    from app.services.voice_cast import (
        cast_status,
        collect_dialogue_lines,
        load_characters,
        speaker_cards,
    )

    dialogue_lines = collect_dialogue_lines(frames)
    if dialogue_lines:
        characters = await load_characters(session, project)
        status = cast_status(speaker_cards(dialogue_lines, characters), characters=characters)
        if not status.ready:
            raise RuntimeError(
                "в сценах есть реплики, но голоса не утверждены: "
                f"не выбран голос у {status.missing or '—'}, "
                f"не утверждён у {status.unapproved or '—'} — "
                "открой ноду «Озвучка» и утверди голос каждого персонажа"
            )
        if settings.elevenlabs_use_cdp or not elevenlabs_api_configured():
            raise RuntimeError(
                "диалоговая озвучка идёт только через API 11Labs/ WaveSpeed "
                "(ELEVENLABS_API_KEY): CDP-путь не умеет менять голос на каждой реплике"
            )
        params = (project.meta or {}).get("node_step_params") if isinstance(project.meta, dict) else None
        audio_params = (params or {}).get("audio") if isinstance(params, dict) else None
        audio_params = audio_params if isinstance(audio_params, dict) else {}
        audio_dir = project.data_dir / "audio"
        result = await synthesize_dialogue_audio(
            ElevenLabsApi(),
            project=project,
            frames=frames,
            lines=dialogue_lines,
            characters=characters,
            audio_dir=audio_dir,
            line_gap_s=_bounded(audio_params.get("dialogue_line_gap_s"), 0.05, 1.2, 0.25),
            frame_gap_s=_bounded(audio_params.get("dialogue_frame_gap_s"), 0.1, 3.0, 0.55),
            silent_frame_s=_bounded(audio_params.get("dialogue_silent_frame_s"), 0.2, 10.0, 1.0),
        )
        line_meta = [
            {
                "frame_number": item.frame_number,
                "order": item.order,
                "speaker": item.speaker,
                "speaker_name": item.speaker_name,
                "text": item.text,
                "emotion": item.emotion,
                "voice_id": item.voice_id,
                "file": str(item.path),
                "start_ts": item.start_ts,
                "end_ts": item.end_ts,
            }
            for item in result.lines
        ]
        await _persist_audio_results(
            session,
            project,
            frames,
            result.clips,
            result.full_path,
            result.words,
            audio_dir,
            source="dialogue",
            extra_meta={
                "mode": "dialogue_lines",
                "line_count": len(line_meta),
                "lines": line_meta,
            },
        )
        await _finalize_audio_ready(session, project)
        return

    # Живость выбранного голоса — до списаний: протухший id даёт понятную
    # ошибку сразу, а не молчание/откат после платного прогона.
    from app.services.elevenlabs_voices import probe_live_voice_ids, resolve_elevenlabs_voice_id

    voice_id = resolve_elevenlabs_voice_id(project)
    live_ids = await probe_live_voice_ids()
    if live_ids is not None and voice_id not in live_ids:
        raise RuntimeError(
            f"голос {voice_id} недоступен в ElevenLabs "
            f"(GET /v1/voices его не вернул) — выбери другой в настройках ноды"
        )

    audio_dir = project.data_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    voice_path = find_voice_full_on_disk(
        project.data_dir,
        meta=project.meta if isinstance(project.meta, dict) else None,
    )
    if voice_path is None:
        audio_art = await _latest_artifact(session, project.id, ArtifactKind.audio)
        if audio_art is not None and audio_art.path and Path(audio_art.path).is_file():
            voice_path = Path(audio_art.path)
    if voice_path is not None:
        logger.info(
            "[#{}] generate_audio: озвучка на диске → {}",
            project.id,
            voice_path,
        )
    else:
        logger.warning(
            "[#{}] generate_audio: файла озвучки нет в {} — {}",
            project.id,
            project.data_dir / "audio",
            "online TTS (WaveSpeed/11Labs)"
            if (settings.audio_use_elevenlabs_fallback or elevenlabs_api_configured())
            else "ошибка (TTS выкл.)",
        )

    from app.services.frame_timeline_sync import timeline_frames_and_cells

    timeline_frames, cells = timeline_frames_and_cells(project, frames)
    if not timeline_frames:
        raise RuntimeError(
            "нет закадрового текста в БД (Frame.voiceover_text) — сделай split или заполни базу"
        )

    if voice_path is not None and voice_path.is_file():
        logger.warning(
            "[#{}] generate_audio: озвучка уже на диске ({}) — выбранный голос "
            "({}) НЕ используется, только align + субтитры",
            project.id,
            voice_path,
            voice_id,
        )
        logger.info(
            "[#{}] generate_audio: озвучка на диске → {} — {} + align R49",
            project.id,
            voice_path,
            active_asr_backend(),
        )
        cached_words: list[WordTS] | None = None
        if not force_full_asr:
            whisper_art = await _latest_artifact(session, project.id, ArtifactKind.whisper_words)
            if whisper_art is not None and whisper_art.path:
                wp = Path(whisper_art.path)
                from app.services.whisper import load_words_json, whisper_words_fresh_for_audio

                if wp.is_file() and whisper_words_fresh_for_audio(whisper_art, voice_path):
                    cached_words = load_words_json(wp)
                    if cached_words:
                        logger.info(
                            "[#{}] generate_audio: words.json актуален — ASR пропущен",
                            project.id,
                        )
        clips, full_audio_path, words = await align_existing_voice_full(
            project,
            timeline_frames,
            cells,
            voice_path,
            audio_dir,
            whisper_model=settings.whisper_model,
            existing_words=cached_words,
        )
        await _persist_audio_results(
            session,
            project,
            timeline_frames,
            clips,
            full_audio_path,
            words,
            audio_dir,
            source="disk_whisper",
            cells=cells,
        )
        await _finalize_audio_ready(session, project)
        return

    if not any(text.strip() for _, text in cells):
        raise RuntimeError(
            "нет закадрового текста (строка 49 / voiceover.txt / script_text) — "
            "положите готовый mp3/wav в audio/ или заполните текст"
        )

    if not settings.audio_use_elevenlabs_fallback and not elevenlabs_api_configured():
        audio_hint = project.data_dir / "audio"
        raise RuntimeError(
            f"[#{project.id}] нет озвучки в {audio_hint} — положите voice.mp3 или "
            f"voice_full_*.wav (проект «{project.slug}»). "
            "TTS отключён: задайте WAVESPEED_API_KEY / ELEVENLABS_API_KEY или включите AUDIO_USE_ELEVENLABS_FALLBACK=1"
        )

    # П.25: озвучка по HTTP API — браузер не нужен, конвейер работает
    # headless. Chrome остаётся только как legacy-путь (ELEVENLABS_USE_CDP).

    use_cdp = bool(settings.elevenlabs_use_cdp) or not elevenlabs_api_configured()
    if use_cdp and not elevenlabs_api_configured():
        logger.warning(
            "[#{}] generate_audio: ELEVENLABS_API_KEY пуст — откат на озвучку "
            "через Chrome CDP (нужно окно браузера, залогиненное в 11Labs)",
            project.id,
        )

    if use_cdp:
        async with browser_session() as bs:
            el = ElevenLabsBot(bs)
            clips, full_audio_path, words = await synthesize_per_frame_audio(
                el,
                project=project,
                frames=timeline_frames,
                cells=cells,
                audio_dir=audio_dir,
                whisper_model=settings.whisper_model,
            )
    else:
        clips, full_audio_path, words = await synthesize_per_frame_audio(
            ElevenLabsApi(),
            project=project,
            frames=timeline_frames,
            cells=cells,
            audio_dir=audio_dir,
            whisper_model=settings.whisper_model,
        )

    await _persist_audio_results(
        session,
        project,
        timeline_frames,
        clips,
        full_audio_path,
        words,
        audio_dir,
        source="elevenlabs",
        cells=cells,
    )
    await _finalize_audio_ready(session, project)
