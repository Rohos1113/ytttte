"""Контракт ответа агента проверки сгенерированных картинок по нодам.

Отличается от ``vp.montage_check.v1`` только ключом клетки: там позиция листа
(``frame`` 1..4), здесь — стабильный ключ единицы (``loc:f16``, ``hero:c03``,
``bg:f22``). Ключ приходит в промте и обязан вернуться как есть: вердикт
привязывается к артефакту, а не к порядку картинок в запросе.

Один запрос — один набор картинок (до 8 вложений), ответ — ``cells`` по
единицам этого набора. Битый ответ проверки ≠ вердикт fail: мусор от модели не
должен запускать платную перегенерацию.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.contracts.base import LlmContract

#: Максимум единиц в одном запросе (лист 2×2 или 4 карточки).
MAX_CELLS = 8
#: Потолок длины промта единицы в запросе: 20k символов на единицу — это
#: дорого и медленно, проверке хватает формата, паспорта и ключевых условий.
MAX_UNIT_PROMPT_CHARS = 6000


class MechanicScore(BaseModel):
    id: str
    score: float = Field(ge=0, le=100, strict=True)
    reason: str


class NodeCheckCell(BaseModel):
    """Вердикт по одной единице проверки."""

    unit: str = Field(description="Ключ единицы ровно как в промте: loc:f16, hero:c03, bg:f22")
    verdict: Literal["pass", "fail"]
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    score_percent: float | None = Field(default=None, ge=0.0, le=100.0)
    mechanic_scores: list[MechanicScore] = Field(default_factory=list)
    prompt_match: bool = Field(
        default=True,
        description="Соответствует ли картинка промту, по которому её генерировали",
    )
    problems: list[str] = Field(
        default_factory=list,
        description="Короткие фразы по-русски: что именно не так",
    )
    #: Полный новый промт для перегенерации (не список ошибок); null — технический брак.
    regen_prompt: str | None = Field(
        default=None,
        description=(
            "Полный исправленный промт на языке исходного промта, если брак исправим промтом. "
            "При pass или техническом браке — null."
        ),
    )

    @field_validator("regen_prompt")
    @classmethod
    def _clean_regen_prompt(cls, value: str | None) -> str | None:
        text = (value or "").strip()
        return text or None


class NodeCheckReport(BaseModel):
    """Ответ проверки одного набора картинок."""

    cells: list[NodeCheckCell]
    summary: str = ""

    @field_validator("cells")
    @classmethod
    def _cells_bounds(cls, value: list[NodeCheckCell]) -> list[NodeCheckCell]:
        if not value:
            raise ValueError("cells пуст — нужен вердикт хотя бы по одной единице")
        if len(value) > MAX_CELLS:
            raise ValueError(f"cells: {len(value)} > {MAX_CELLS} единиц в одном запросе")
        return value


NODE_SHEET_CHECK = LlmContract(name="vp.node_sheet_check.v1", model=NodeCheckReport)
