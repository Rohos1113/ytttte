"""Поле «размер» — часть типа данных персонажа (Entity + ExcelCharacter)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.services.db_apply import _normalize_character_card, upsert_characters
from app.services.excel_characters import ExcelCharacter, entity_cards_for_gpt


def test_normalize_character_card_takes_size() -> None:
    card = _normalize_character_card({"id": "c01", "имя": "Лоргар", "размер": "3,5 м"})
    assert card["attrs"]["размер"] == "3,5 м"
    assert card["attrs"]["size"] == "3,5 м"


def test_excel_character_size_roundtrip_and_prompts() -> None:
    ch = ExcelCharacter(id="c01", name="Лоргар", look="гигант", size="3,5 м")
    assert ch.to_dict()["size"] == "3,5 м"
    assert ExcelCharacter.from_dict(ch.to_dict()).size == "3,5 м"
    assert ExcelCharacter.from_dict({"id": "c01", "размер": "3,5 м"}).size == "3,5 м"
    assert "Размер: 3,5 м" in ch.brief_for_gpt()
    assert "Size: 3,5 м" in ch.changes_text_en()


def test_entity_cards_for_gpt_include_size() -> None:
    entity = SimpleNamespace(
        code="c01",
        type="character",
        name="Лоргар",
        sort_key=10.0,
        attrs={"look": "гигант", "размер": "3,5 м"},
    )
    cards = entity_cards_for_gpt([entity])
    assert cards == [
        {
            "id": "c01",
            "имя": "Лоргар",
            "внешность": "гигант",
            "одежда": "",
            "характер": "",
            "правила": "",
            "размер": "3,5 м",
        }
    ]


def test_cast_table_row_preserves_existing_character_fields() -> None:
    """Строка таблицы «Персонажи» (роль/сцены) не стирает внешность, голос и размер."""

    class Result:
        def scalars(self):
            return [existing]

    class Session:
        async def execute(self, *_args, **_kwargs):
            return Result()

        def add(self, _entity):
            return None

        async def flush(self):
            return None

    existing = SimpleNamespace(
        code="c01",
        name="Лоргар",
        type="character",
        sort_key=10.0,
        attrs={
            "look": "гигант",
            "внешность": "гигант",
            "voice_prompt": "низкий голос",
            "голос": "низкий голос",
            "size": "3,5 м",
            "размер": "3,5 м",
        },
    )
    project = SimpleNamespace(id=1, meta={})
    asyncio.run(
        upsert_characters(
            Session(),
            project,
            [{"id": "c01", "имя": "Лоргар", "роль": "Примарх", "размер": ""}],
        )
    )
    assert existing.attrs["look"] == "гигант"
    assert existing.attrs["voice_prompt"] == "низкий голос"
    assert existing.attrs["size"] == "3,5 м"
    assert existing.attrs["размер"] == "3,5 м"
