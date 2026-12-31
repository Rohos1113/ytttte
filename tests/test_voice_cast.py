"""Нода «Озвучка»: сбор реплик по персонажам и утверждение голосов."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models import Entity, Frame, Project
from app.services.voice_cast import (
    cast_status,
    collect_dialogue_lines,
    emotion_profile,
    save_assignments,
    scene_speech,
    speaker_cards,
    validate_voice_id,
)


def _frame(number: int, speech: dict | None) -> Frame:
    attrs = {"речь": speech} if speech is not None else {}
    return Frame(number=number, attrs=attrs, project_id=1)


def test_collect_lines_keeps_scene_order_and_skips_silent_scenes() -> None:
    frames = [
        _frame(3, {"тип": "диалог", "реплики": [
            {"кто": "c01", "текст": "Раз", "эмоция": "тихо"},
            {"кто": "c02", "текст": "Два", "эмоция": "мягко"},
        ]}),
        _frame(1, {"тип": "нет", "реплики": []}),
        _frame(2, {"тип": "монолог", "реплики": [
            {"кто": "c03", "текст": "Три", "эмоция": "деловито"},
        ]}),
    ]
    lines = collect_dialogue_lines(frames)
    assert [(line.frame_number, line.order, line.speaker, line.text) for line in lines] == [
        (2, 1, "c03", "Три"),
        (3, 1, "c01", "Раз"),
        (3, 2, "c02", "Два"),
    ]


def test_scene_speech_rejects_broken_shapes() -> None:
    assert scene_speech({"речь": {"тип": "диалог"}}) is None
    assert scene_speech({"речь": {"тип": "диалог", "реплики": [{"кто": "", "текст": "x"}]}}) is None
    assert scene_speech({"речь": "не json"}) is None
    assert scene_speech({"речь": {"тип": "диалог", "реплики": [{"кто": "c01", "текст": "ok"}]}}) == {
        "тип": "диалог",
        "реплики": [{"кто": "c01", "текст": "ok", "эмоция": ""}],
    }


def test_speaker_cards_take_names_from_registry_and_collect_emotions() -> None:
    lines = collect_dialogue_lines(
        [
            _frame(1, {"тип": "диалог", "реплики": [
                {"кто": "c01", "текст": "А", "эмоция": "приветливо"},
                {"кто": "c02", "текст": "Б", "эмоция": "тихо, участливо"},
                {"кто": "c01", "текст": "В", "эмоция": "приветливо"},
            ]}),
        ]
    )
    characters = {
        "c01": {"code": "c01", "name": "Амира", "look": "женщина", "voice_id": "", "approved": False},
        "c02": {"code": "c02", "name": "Миссис Битти", "voice_id": "abc", "approved": True},
    }
    cards = speaker_cards(lines, characters)
    assert [card.code for card in cards] == ["c01", "c02"]
    assert cards[0].name == "Амира"
    assert cards[0].lines_count == 2
    assert cards[0].emotions == ["приветливо"]
    assert cards[1].emotions == ["тихо, участливо"]


def test_cast_status_missing_and_unapproved() -> None:
    lines = collect_dialogue_lines(
        [_frame(1, {"тип": "диалог", "реплики": [
            {"кто": "c01", "текст": "А", "эмоция": ""},
            {"кто": "c02", "текст": "Б", "эмоция": ""},
            {"кто": "c03", "текст": "В", "эмоция": ""},
        ]})]
    )
    characters = {
        "c01": {"code": "c01", "name": "А", "voice_id": "voice-1", "approved": True},
        "c02": {"code": "c02", "name": "Б", "voice_id": "voice-2", "approved": False},
        "c03": {"code": "c03", "name": "В", "voice_id": "", "approved": False},
    }
    status = cast_status(speaker_cards(lines, characters), characters=characters)
    assert status.total == 3
    assert status.approved == 1
    assert status.missing == ["c03"]
    assert status.unapproved == ["c02"]
    assert status.ready is False

    characters["c02"]["approved"] = True
    characters["c03"].update(voice_id="voice-3", approved=True)
    status = cast_status(speaker_cards(lines, characters), characters=characters)
    assert status.ready is True


def test_validate_voice_id_accepts_catalog_and_long_ids() -> None:
    assert validate_voice_id("pNInz6obpgDQGcFmaJgB") is True
    assert validate_voice_id("short") is False
    assert validate_voice_id("ру-голос-с-длинным-ид") is True


@pytest.mark.parametrize(
    ("emotion", "stability", "style"),
    [
        ("тихо, участливо", 0.75, 0.35),
        ("мягко", 0.55, 0.45),
        ("деловито", 0.45, 0.40),
        ("срывающимся голосом", 0.25, 0.70),
    ],
)
def test_emotion_profile_maps_russian_emotion(emotion: str, stability: float, style: float) -> None:
    profile = emotion_profile(emotion)
    assert profile["stability"] == stability
    assert profile["style"] == style


def test_emotion_profile_unknown_is_empty() -> None:
    assert emotion_profile("неописуемо") == {}
    assert emotion_profile("") == {}


async def test_save_assignments_updates_entity_attrs() -> None:
    from app.db import SessionLocal

    async with SessionLocal() as session:
        project = Project(title="vo-cast", slug="vo-cast", topic="t")
        session.add(project)
        await session.flush()
        entity = Entity(
            project_id=project.id,
            type="character",
            code="c01",
            name="Амира",
            attrs={"внешность": "женщина"},
        )
        session.add(entity)
        await session.commit()
        project_id, entity_id = project.id, entity.id

    async with SessionLocal() as session:
        project = await session.get(Project, project_id)
        assert project is not None
        with pytest.raises(ValueError, match="сначала выбери голос"):
            await save_assignments(session, project, {"c01": {"approved": True}})
        await session.rollback()

        project = await session.get(Project, project_id)
        assert project is not None
        result = await save_assignments(
            session,
            project,
            {"c01": {"voice_id": "pNInz6obpgDQGcFmaJgB", "voice_name": "Адам", "approved": True}},
        )
        assert result["applied"] == 1
        fresh = await session.get(Entity, entity_id)
        assert fresh is not None
        assert fresh.attrs["voice_id"] == "pNInz6obpgDQGcFmaJgB"
        assert fresh.attrs["voice_approved"] is True
        with pytest.raises(ValueError, match="нет персонажей"):
            await save_assignments(session, project, {"c99": {"approved": True}})
