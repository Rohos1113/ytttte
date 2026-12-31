"""Озвучка реплик по персонажам: отдельный mp3 на реплику и общий таймлайн.

Отличие от ``frame_audio.synthesize_per_frame_audio``: там один голос читает
весь закадровый текст, а границы кадров добывает Whisper. Здесь каждая
реплика ``Frame.attrs["речь"]`` озвучивается своим голосом и своей эмоцией,
поэтому длительности известны точно (ffprobe), а ASR нужен только для
субтитров — слова раскладываются пропорционально известному тексту.

Файлы:
* ``audio/lines/<кадр>_<порядок>_<персонаж>.mp3`` — одна реплика (сохраняется
  на диск, её видно в панели ноды);
* ``audio/frame_NNN.mp3`` — кадр целиком (реплики + паузы), тем же именем,
  что и у обычной per-frame озвучки;
* ``audio/voice_full_<uuid>.mp3`` — весь ролик по кадрам.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from app.models import Frame, Project
from app.services.frame_audio import (
    FrameAudioClip,
    delete_frame_audio_files,
    frame_audio_path,
)
from app.services.media_probe import probe_audio_silence, probe_duration
from app.services.voice_cast import DialogueLine, emotion_profile
from app.services.whisper import WordTS

#: Пауза между репликами одной сцены.
DEFAULT_LINE_GAP_S = 0.25
#: Пауза между сценами.
DEFAULT_FRAME_GAP_S = 0.55
#: Тишина на сцене без реплик, чтобы таймлайн не рвался.
DEFAULT_SILENT_FRAME_S = 1.0
#: Потолок одного запроса TTS.
LINE_TTS_TIMEOUT_S = 180.0

FFMPEG_TIMEOUT_S = 180.0
_LINES_DIRNAME = "lines"


@dataclass
class DialogueLineAudio:
    """Результат озвучки одной реплики."""

    frame_number: int
    order: int
    speaker: str
    speaker_name: str
    text: str
    emotion: str
    voice_id: str
    path: Path
    duration: float
    start_ts: float = 0.0
    end_ts: float = 0.0


@dataclass
class DialogueAudioResult:
    clips: list[FrameAudioClip]
    full_path: Path
    words: list[WordTS]
    lines: list[DialogueLineAudio]
    duration: float


def lines_dir(audio_dir: Path) -> Path:
    return audio_dir / _LINES_DIRNAME


def _safe_speaker(speaker: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in speaker.strip())
    return (cleaned or "voice")[:24]


async def _run_ffmpeg(cmd: list[str], timeout: float = FFMPEG_TIMEOUT_S) -> None:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        with contextlib.suppress(OSError, ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise TimeoutError(f"ffmpeg timed out after {timeout}s") from None
    if proc.returncode != 0:
        raise RuntimeError(
            (stderr.decode(errors="ignore") or stdout.decode(errors="ignore"))[:800]
        )


async def _make_silence(path: Path, seconds: float) -> Path:
    """Короткий mp3 тишины в том же формате, что и ответ 11Labs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    await _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=stereo",
            "-t",
            f"{max(0.05, seconds):.3f}",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(path),
        ]
    )
    return path


async def _concat_mp3(paths: Sequence[Path], out_path: Path) -> Path:
    """Склейка mp3 с перекодировкой: части от 11Labs и наша тишина.

    Потоковое копирование (concat demuxer + ``-c copy``) ломается, если у
    кусков разные параметры (битрейт/каналы ответа TTS). Фильтр concat
    перекодирует и гарантирует один непрерывный файл.
    """
    if not paths:
        raise ValueError("нечего склеивать: нет mp3-фрагментов")
    if len(paths) == 1:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(paths[0].read_bytes())
        return out_path
    inputs: list[str] = []
    for path in paths:
        inputs.extend(["-i", str(path)])
    filter_inputs = "".join(f"[{i}:a]" for i in range(len(paths)))
    filter_spec = f"{filter_inputs}concat=n={len(paths)}:v=0:a=1[out]"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    await _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            *inputs,
            "-filter_complex",
            filter_spec,
            "-map",
            "[out]",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(out_path),
        ]
    )
    return out_path


def _line_path(audio_dir: Path, line: DialogueLine) -> Path:
    name = f"{line.frame_number:03d}_{line.order:02d}_{_safe_speaker(line.speaker)}.mp3"
    return lines_dir(audio_dir) / name


def clear_line_audio(audio_dir: Path) -> int:
    """Удалить прежние реплики: их состав мог измениться."""
    folder = lines_dir(audio_dir)
    if not folder.is_dir():
        return 0
    deleted = 0
    for path in folder.glob("*.mp3"):
        try:
            path.unlink()
            deleted += 1
        except OSError as exc:  # noqa: BLE001 — не валим шаг из-за одного файла
            logger.warning("dialogue_audio: не удалил {}: {}", path, exc)
    return deleted


def split_by_frame(lines: Iterable[DialogueLine]) -> dict[int, list[DialogueLine]]:
    grouped: dict[int, list[DialogueLine]] = {}
    for line in lines:
        grouped.setdefault(line.frame_number, []).append(line)
    for items in grouped.values():
        items.sort(key=lambda item: item.order)
    return grouped


def _line_settings(emotion: str) -> dict[str, Any]:
    profile = emotion_profile(emotion)
    voice_settings: dict[str, float] = {}
    if "stability" in profile:
        voice_settings["stability"] = float(profile["stability"])
    if "style" in profile:
        voice_settings["style"] = float(profile["style"])
    return {
        "voice_settings": voice_settings or None,
        "audio_tag": profile.get("audio_tag") or None,
    }


async def synthesize_dialogue_audio(
    api: Any,
    *,
    project: Project,
    frames: Sequence[Frame],
    lines: Sequence[DialogueLine],
    characters: Mapping[str, Mapping[str, Any]],
    audio_dir: Path,
    line_gap_s: float = DEFAULT_LINE_GAP_S,
    frame_gap_s: float = DEFAULT_FRAME_GAP_S,
    silent_frame_s: float = DEFAULT_SILENT_FRAME_S,
    line_timeout_s: float = LINE_TTS_TIMEOUT_S,
) -> DialogueAudioResult:
    """Озвучить каждую реплику её голосом и собрать общий таймлайн.

    ``characters`` — карточки реестра (``voice_cast.load_characters``):
    у каждого говорящего должен быть утверждённый ``voice_id`` (проверку
    утверждения делает вызывающий код, здесь только техническая проверка).
    """
    if not lines:
        raise RuntimeError("нет реплик в сценах — нечего озвучивать")

    groups = split_by_frame(lines)
    frame_numbers = [int(fr.number or 0) for fr in frames]
    audio_dir.mkdir(parents=True, exist_ok=True)
    clear_line_audio(audio_dir)
    delete_frame_audio_files(audio_dir)

    gap_file = await _make_silence(audio_dir / "_gap_line.mp3", max(0.05, line_gap_s))
    frame_gap_file = await _make_silence(audio_dir / "_gap_frame.mp3", max(0.05, frame_gap_s))
    silence_file = await _make_silence(audio_dir / "_silence_frame.mp3", max(0.05, silent_frame_s))

    line_audio: list[DialogueLineAudio] = []
    for line in lines:
        voice = characters.get(line.speaker) or {}
        voice_id = str(voice.get("voice_id") or "").strip()
        if not voice_id:
            raise RuntimeError(
                f"персонаж {line.speaker}: голос не выбран — утверди голос в ноде «Озвучка»"
            )
        out_path = _line_path(audio_dir, line)
        settings = _line_settings(line.emotion)
        logger.info(
            "[#{}] dialogue line {} сцена {} {}: {} симв, эмоция {!r}, голос {}",
            project.id,
            line.order,
            line.frame_number,
            line.speaker,
            len(line.text),
            line.emotion,
            voice_id,
        )
        await api.tts(
            line.text,
            out_path,
            timeout=line_timeout_s,
            voice_id=voice_id,
            project_id=project.id,
            voice_settings=settings["voice_settings"],
            audio_tag=settings["audio_tag"],
        )
        if not out_path.is_file() or out_path.stat().st_size < 500:
            raise RuntimeError(
                f"реплика {line.frame_number}/{line.order}: TTS не создал файл {out_path.name}"
            )
        duration = await probe_duration(out_path)
        if duration <= 0.05:
            raise RuntimeError(
                f"реплика {line.frame_number}/{line.order}: пустой звук ({duration:.2f} с)"
            )
        line_audio.append(
            DialogueLineAudio(
                frame_number=line.frame_number,
                order=line.order,
                speaker=line.speaker,
                speaker_name=str(voice.get("name") or line.speaker),
                text=line.text,
                emotion=line.emotion,
                voice_id=voice_id,
                path=out_path,
                duration=round(duration, 3),
            )
        )

    # Кадры: реплики с паузами; сцена без реплик — тишина, чтобы таймлайн был полным.
    frame_files: dict[int, Path] = {}
    for number in frame_numbers:
        frame_lines = groups.get(number) or []
        if not frame_lines:
            # Сцена без речи: свой frame_NNN.mp3 с тишиной, иначе валидатор
            # шага считает кадр неозвученным (у него нет frame-файла).
            merged = frame_audio_path(audio_dir, number)
            merged.write_bytes(silence_file.read_bytes())
            frame_files[number] = merged
            continue
        parts: list[Path] = []
        for index, line in enumerate(frame_lines):
            item = next(
                la for la in line_audio if la.frame_number == number and la.order == line.order
            )
            parts.append(item.path)
            if index < len(frame_lines) - 1 and line_gap_s > 0:
                parts.append(gap_file)
        merged = frame_audio_path(audio_dir, number)
        await _concat_mp3(parts, merged)
        frame_files[number] = merged

    full_parts: list[Path] = []
    for index, number in enumerate(frame_numbers):
        full_parts.append(frame_files[number])
        if index < len(frame_numbers) - 1 and frame_gap_s > 0:
            full_parts.append(frame_gap_file)
    full_path = audio_dir / f"voice_full_{uuid.uuid4().hex[:8]}.mp3"
    await _concat_mp3(full_parts, full_path)

    try:
        await probe_audio_silence(full_path)
    except Exception as pe:  # noqa: BLE001 — сообщение уже человеческое
        raise RuntimeError(f"озвучка реплик получилась тихой/битой: {pe}") from pe

    master = await probe_duration(full_path)

    # Клипы: границы кадров по фактическим длительностям; пауза между
    # сценами достаётся предыдущему кадру (видео держит последний план).
    clips: list[FrameAudioClip] = []
    texts = {
        number: " ".join(line.text for line in groups.get(number, [])) for number in frame_numbers
    }
    position = 0.0
    for index, number in enumerate(frame_numbers):
        frame_duration = await probe_duration(frame_files[number])
        end = position + frame_duration
        if index < len(frame_numbers) - 1:
            end += max(0.0, frame_gap_s)
        clips.append(
            FrameAudioClip(
                frame_number=number,
                path=frame_files[number],
                text=texts.get(number, ""),
                start_ts=round(position, 3),
                end_ts=round(end, 3),
                duration=round(end - position, 3),
            )
        )
        position = end
    if clips:
        clips[-1].end_ts = round(master, 3)
        clips[-1].duration = round(clips[-1].end_ts - clips[-1].start_ts, 3)

    # Word-level таймкоды для субтитров: текст известен точно, ASR не нужен.
    from app.services.montage_asr import build_proportional_words_for_cells

    cells = [(number, texts.get(number, "")) for number in frame_numbers]
    words = build_proportional_words_for_cells(cells, master)

    start_by_line: dict[tuple[int, int], tuple[float, float]] = {}
    for clip, number in zip(clips, frame_numbers, strict=True):
        frame_lines = groups.get(number) or []
        cursor = clip.start_ts
        for line in frame_lines:
            item = next(
                la for la in line_audio if la.frame_number == number and la.order == line.order
            )
            start_by_line[(number, line.order)] = (round(cursor, 3), round(cursor + item.duration, 3))
            cursor += item.duration + (line_gap_s if line is not frame_lines[-1] else 0.0)
    for item in line_audio:
        start, end = start_by_line.get((item.frame_number, item.order), (0.0, 0.0))
        item.start_ts = start
        item.end_ts = end

    for tmp in (gap_file, frame_gap_file, silence_file):
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)

    logger.info(
        "[#{}] dialogue audio: {} реплик, {} кадров ({} с репликами), {:.2f} с",
        project.id,
        len(line_audio),
        len(frame_numbers),
        len(groups),
        master,
    )
    return DialogueAudioResult(
        clips=clips,
        full_path=full_path,
        words=words,
        lines=line_audio,
        duration=master,
    )
