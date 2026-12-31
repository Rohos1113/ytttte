"""Озвучка по персонажам: сбор реплик, реестр голосов и утверждение.

Источник реплик — ``Frame.attrs["речь"]`` (CONTRACT.md §3):
``{"тип": "нет|монолог|диалог", "реплики": [{"кто", "текст", "эмоция"}]}``.
Здесь живёт всё, что не требует TTS:

* ``collect_dialogue_lines`` — плоский список реплик по порядку кадров;
* ``speaker_cards`` — карточки персонажей (имя из Entity, число реплик,
  собранные описания эмоций, утверждённый голос);
* ``cast_status`` — готов ли проект к озвучке (у каждого говорящего есть
  утверждённый голос);
* ``save_assignments`` — запись голоса и факта утверждения в
  ``Entity.attrs`` (``voice_id`` / ``voice_name`` / ``voice_approved``);
* ``emotion_profile`` — перевод русской эмоции в настройки 11Labs.

Голос персонажа хранится в реестре персонажей, а не в ``Project.meta``:
персонаж живёт в Entity и переиспользуется между проектами; выбор голоса
не должен теряться при переносе канваса.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Entity, Frame, Project

SPEECH_TYPES = ("нет", "монолог", "диалог")

#: Ключи записи голоса в Entity.attrs.
VOICE_ID_KEY = "voice_id"
VOICE_NAME_KEY = "voice_name"
VOICE_APPROVED_KEY = "voice_approved"
VOICE_APPROVED_AT_KEY = "voice_approved_at"

#: Сколько реплик на сцену допускает контракт (см. plan_cinema/apply.py).
MAX_REPLICAS_PER_SCENE = 6


@dataclass(frozen=True)
class DialogueLine:
    """Одна реплика сцены, готовая к озвучке."""

    frame_number: int
    order: int
    speaker: str
    text: str
    emotion: str


@dataclass
class SpeakerCard:
    """Карточка говорящего для панели утверждения голоса."""

    code: str
    name: str
    look: str
    lines_count: int
    emotions: list[str] = field(default_factory=list)
    voice_id: str = ""
    voice_name: str = ""
    approved: bool = False
    sample_url: str = ""
    image_url: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "look": self.look,
            "lines_count": self.lines_count,
            "emotions": list(self.emotions),
            "voice_id": self.voice_id,
            "voice_name": self.voice_name,
            "approved": self.approved,
            "sample_url": self.sample_url,
            "image_url": self.image_url,
        }


@dataclass
class CastStatus:
    """Готовность проекта к диалоговой озвучке."""

    total: int
    approved: int
    missing: list[str]
    unapproved: list[str]

    @property
    def ready(self) -> bool:
        return self.total > 0 and not self.missing and not self.unapproved

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "approved": self.approved,
            "missing": list(self.missing),
            "unapproved": list(self.unapproved),
            "ready": self.ready,
        }


def _as_mapping(value: Any) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, Mapping) else None
    return None


def scene_speech(attrs: Any) -> dict[str, Any] | None:
    """Разобрать ``attrs["речь"]``; вернуть только валидную форму контракта."""
    if not isinstance(attrs, Mapping):
        return None
    speech = _as_mapping(attrs.get("речь"))
    if not speech:
        return None
    if str(speech.get("тип") or "") not in SPEECH_TYPES:
        return None
    replicas = speech.get("реплики")
    if not isinstance(replicas, list):
        replicas = []
    clean: list[dict[str, str]] = []
    for item in replicas:
        if not isinstance(item, Mapping):
            continue
        who = str(item.get("кто") or "").strip()
        text = str(item.get("текст") or "").strip()
        emotion = str(item.get("эмоция") or "").strip()
        if who and text:
            clean.append({"кто": who, "текст": text, "эмоция": emotion})
    if not clean:
        return None
    return {"тип": str(speech.get("тип")), "реплики": clean}


def collect_dialogue_lines(frames: Sequence[Frame]) -> list[DialogueLine]:
    """Реплики всех сцен по порядку кадров и порядку реплик внутри сцены."""
    lines: list[DialogueLine] = []
    for frame in sorted(frames, key=lambda f: int(f.number or 0)):
        speech = scene_speech(getattr(frame, "attrs", None))
        if not speech:
            continue
        for idx, replica in enumerate(speech["реплики"], start=1):
            lines.append(
                DialogueLine(
                    frame_number=int(frame.number or 0),
                    order=idx,
                    speaker=replica["кто"],
                    text=replica["текст"],
                    emotion=replica["эмоция"],
                )
            )
    return lines


def _entity_voice(entity: Any) -> tuple[str, str, bool]:
    attrs = getattr(entity, "attrs", None)
    if not isinstance(attrs, Mapping):
        attrs = {}
    voice_id = str(attrs.get(VOICE_ID_KEY) or getattr(entity, "voice_id", "") or "").strip()
    voice_name = str(attrs.get(VOICE_NAME_KEY) or "").strip()
    approved = bool(attrs.get(VOICE_APPROVED_KEY))
    return voice_id, voice_name, approved


async def load_characters(session: AsyncSession, project: Project) -> dict[str, dict[str, Any]]:
    """Активные персонажи проекта ``c01…``: код → карточка реестра."""
    from app.services.db_v2 import entity_is_archived

    rows = list(
        (
            await session.execute(
                select(Entity).where(Entity.project_id == project.id, Entity.type == "character")
            )
        ).scalars()
    )
    by_code: dict[str, dict[str, Any]] = {}
    for entity in rows:
        code = str(entity.code or "").strip()
        if not code or entity_is_archived(entity):
            continue
        attrs = entity.attrs if isinstance(entity.attrs, Mapping) else {}
        voice_id, voice_name, approved = _entity_voice(entity)
        by_code[code] = {
            "code": code,
            "name": str(entity.name or attrs.get("имя") or "").strip(),
            "look": str(attrs.get("внешность") or attrs.get("look") or "").strip(),
            "char": str(attrs.get("характер") or attrs.get("char") or "").strip(),
            "voice_prompt": str(attrs.get("voice_prompt") or "").strip(),
            "voice_id": voice_id,
            "voice_name": voice_name,
            "approved": approved,
        }
    return by_code


def speaker_cards(
    lines: Sequence[DialogueLine],
    characters: Mapping[str, Mapping[str, Any]],
    images: Mapping[str, str] | None = None,
) -> list[SpeakerCard]:
    """Собрать карточки говорящих в порядке первого появления.

    ``images`` — ``{код: URL}`` референса персонажа (``hero_reference``),
    чтобы в панели рядом с выбором голоса был портрет.
    """
    images = images or {}
    by_speaker: dict[str, SpeakerCard] = {}
    for line in lines:
        card = by_speaker.get(line.speaker)
        if card is None:
            char = characters.get(line.speaker) or {}
            card = SpeakerCard(
                code=line.speaker,
                name=str(char.get("name") or line.speaker),
                look=str(char.get("look") or ""),
                lines_count=0,
                voice_id=str(char.get("voice_id") or ""),
                voice_name=str(char.get("voice_name") or ""),
                approved=bool(char.get("approved")),
                sample_url=str(char.get("sample_url") or ""),
                image_url=str(images.get(line.speaker) or ""),
            )
            by_speaker[line.speaker] = card
        card.lines_count += 1
        emotion = line.emotion.strip()
        if emotion and emotion not in card.emotions:
            card.emotions.append(emotion)
    return list(by_speaker.values())


async def character_images(session: AsyncSession, project: Project) -> dict[str, str]:
    """URL референса персонажа: ``{код c01: /api/artifacts/<uuid>/file}``.

    Берём самый свежий ``hero_reference`` с ``meta.excel_id == c0N``: именно
    эта картинка показывается в реестре персонажей и на канвасе. Отдаётся
    существующий файл, иначе портрет в панели останется заглушкой.
    """
    from app.models import Artifact, ArtifactKind

    rows = list(
        (
            await session.execute(
                select(Artifact)
                .where(
                    Artifact.project_id == project.id,
                    Artifact.kind == ArtifactKind.hero_reference,
                )
                .order_by(Artifact.id.desc())
            )
        )
        .scalars()
        .all()
    )
    urls: dict[str, str] = {}
    for art in rows:
        meta = art.meta if isinstance(art.meta, Mapping) else {}
        code = str(meta.get("excel_id") or "").strip()
        if not code:
            stem = Path(str(art.path or "")).stem
            code = stem if stem.startswith("c") else ""
        if not code or not art.uuid or code in urls:
            continue
        urls[code] = f"/api/artifacts/{art.uuid}/file?thumb=1"
    return urls


def cast_status(
    cards: Sequence[SpeakerCard],
    *,
    characters: Mapping[str, Mapping[str, Any]] | None = None,
) -> CastStatus:
    """Готовность: у каждого говорящего есть голос и утверждение."""
    characters = characters or {}
    missing: list[str] = []
    unapproved: list[str] = []
    approved = 0
    for card in cards:
        voice_id = card.voice_id or str((characters.get(card.code) or {}).get("voice_id") or "")
        if not voice_id:
            missing.append(card.code)
            continue
        is_approved = card.approved or bool((characters.get(card.code) or {}).get("approved"))
        if not is_approved:
            unapproved.append(card.code)
            continue
        approved += 1
    return CastStatus(
        total=len(cards),
        approved=approved,
        missing=missing,
        unapproved=unapproved,
    )


def validate_voice_id(voice_id: str) -> bool:
    """Известный стандартный/русский голос или произвольный длинный id."""
    from app.services.elevenlabs_voices import ELEVENLABS_VOICES

    vid = (voice_id or "").strip()
    if not vid:
        return False
    if any(v["id"] == vid for v in ELEVENLABS_VOICES):
        return True
    from app.services.ru_voices import get_ru_voice_by_id

    if get_ru_voice_by_id(vid):
        return True
    return len(vid) >= 15


async def save_assignments(
    session: AsyncSession,
    project: Project,
    updates: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Записать голос и утверждение в Entity.attrs говорящего.

    ``updates``: ``{code: {"voice_id": str, "voice_name": str, "approved": bool}}``.
    Коды, которых нет в реестре персонажей, отклоняются — иначе голос
    «повиснет» без карточки и озвучка упадёт позже.
    """
    characters = await load_characters(session, project)
    unknown = sorted(set(updates) - set(characters))
    if unknown:
        raise ValueError(f"нет персонажей с кодами {unknown} в проекте #{project.id}")
    rows = {
        str(entity.code): entity
        for entity in (
            await session.execute(
                select(Entity).where(Entity.project_id == project.id, Entity.type == "character")
            )
        )
        .scalars()
        .all()
    }
    applied = 0
    for code, patch in updates.items():
        entity = rows.get(code)
        if entity is None:
            continue
        attrs: dict[str, Any] = dict(entity.attrs or {})
        if "voice_id" in patch:
            voice_id = str(patch.get("voice_id") or "").strip()
            if voice_id and not validate_voice_id(voice_id):
                raise ValueError(f"голос {voice_id!r} не найден в каталоге")
            if not voice_id:
                attrs.pop(VOICE_ID_KEY, None)
                attrs.pop(VOICE_NAME_KEY, None)
                attrs.pop(VOICE_APPROVED_KEY, None)
                attrs.pop(VOICE_APPROVED_AT_KEY, None)
                entity.attrs = attrs
                applied += 1
                continue
            attrs[VOICE_ID_KEY] = voice_id
            attrs[VOICE_NAME_KEY] = str(patch.get("voice_name") or "").strip()
            # Смена голоса снимает прежнее утверждение: утверждать нужно заново.
            attrs[VOICE_APPROVED_KEY] = bool(patch.get("approved"))
            attrs[VOICE_APPROVED_AT_KEY] = (
                datetime.now(UTC).isoformat() if patch.get("approved") else ""
            )
        elif "approved" in patch:
            if not attrs.get(VOICE_ID_KEY):
                raise ValueError(f"персонаж {code}: сначала выбери голос, потом утверждай")
            attrs[VOICE_APPROVED_KEY] = bool(patch.get("approved"))
            attrs[VOICE_APPROVED_AT_KEY] = (
                datetime.now(UTC).isoformat() if patch.get("approved") else ""
            )
        entity.attrs = attrs
        applied += 1
    await session.flush()
    return {"applied": applied, "characters": await load_characters(session, project)}


#: Эмоция → настройки 11Labs: (шаблон, stability, style, audio-tag для v3).
_EMOTION_RULES: tuple[tuple[str, float, float, str], ...] = (
    (r"шёпот|шепот|тихо|вполголос", 0.75, 0.35, "[whispers]"),
    (r"крик|громко|ярост|зл|агресс|гнев", 0.20, 0.85, "[shouting]"),
    (r"груст|печал|плач|слез|уныл|тоск", 0.35, 0.65, "[sad]"),
    (r"радост|весел|смех|улыб|восторг", 0.30, 0.70, "[laughs]"),
    (r"испуг|страх|тревог|нерв|паник", 0.25, 0.75, "[nervous]"),
    (r"мягк|тепло|нежн|участлив|приветлив", 0.55, 0.45, ""),
    (r"деловит|уверен|решительн|спокойн|сдержан", 0.45, 0.40, ""),
    (r"удивл|изумл", 0.30, 0.65, "[surprised]"),
    (r"насмеш|ирон|сарказ", 0.35, 0.60, ""),
    (r"срыв|дрож|взволн", 0.25, 0.70, ""),
)

_EMOTION_RE = tuple((re.compile(pattern, re.IGNORECASE), stability, style, tag) for pattern, stability, style, tag in _EMOTION_RULES)


def emotion_profile(emotion: str) -> dict[str, Any]:
    """Настройки TTS под описание эмоции.

    Возвращает ``{"stability", "style", "audio_tag"}``; пустой dict —
    эмоция не распознана, действуют настройки из ``.env``. Тег ставится
    только для моделей v3: в v2 он был бы прочитан как текст.
    """
    text = (emotion or "").strip()
    if not text:
        return {}
    for pattern, stability, style, tag in _EMOTION_RE:
        if pattern.search(text):
            profile: dict[str, Any] = {"stability": stability, "style": style}
            from app.settings import settings

            model = str(settings.elevenlabs_tts_model or "")
            if tag and ("v3" in model or model.startswith("eleven_v3")):
                profile["audio_tag"] = tag
            return profile
    return {}
