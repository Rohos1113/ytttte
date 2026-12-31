"""Code-owned suffix blocks for assembled image prompts.

These blocks are appended after the semantic body. The shortening pass sees
only the body, so the background lock and reference notes cannot be
paraphrased or dropped by the model.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.plan_cinema.direct_prompt_node import _LOCK, _references

# Текст пользователя сохранён дословно (с префиксом «Фон:»); менять его нельзя.
BACKGROUND_LOCK = (
    "Фон: детали фона; все элементы локации зафиксированы. Сохраняются архитектура, планировка, "
    "стены, двери, окна, лестницы, мебель, покрытия, материалы, цвета, число и расположение "
    "неподвижных объектов. Генерация не может их менять, добавлять, удалять, переставлять "
    "или зеркалить. Но может поворачивать только камеру относительно фона."
)
START_NOTE = (
    "если не указано отдельно не меняй детали фона и не двигай предметы "
    "как на референсе {name}"
)
PREVIOUS_NOTE = (
    "Референс {name} прошлый кадр, ориентируйся на него как на прошлое отображение "
    "персонажей предметов их позиции на фоне"
)
PREVIOUS_NOTE_OPPOSITE = (
    "Референс {name} — прошлый кадр той же сцены с обратной стороны оси (±180°). "
    "Используй его только для внешности, реквизита и света; фон, расположение и "
    "экранные стороны строй по текущему кадру и референсу локации, не копируй фон."
)


def chain_from_state(state: Mapping[str, Any]) -> Mapping[str, Any]:
    data = state.get("shot_data")
    chain = data.get("reference_chain") if isinstance(data, Mapping) else None
    return chain if isinstance(chain, Mapping) else {}


def prompt_suffix(state: Mapping[str, Any], card: Mapping[str, Any]) -> str:
    chain = chain_from_state(state)
    raw_previous = chain.get("previous")
    previous: Mapping[str, Any] = raw_previous if isinstance(raw_previous, Mapping) else {}
    name = str(previous.get("name") or "").strip()
    details = state.get("reference_descriptions")
    if isinstance(details, list):
        described = [str(item).strip() for item in details if str(item).strip()]
    else:
        described = []
    lines = []
    location_block = str(state.get("location_block") or "").strip()
    if location_block:
        lines.extend(["", location_block, ""])
    if described:
        lines.extend(["РЕФЕРЕНСЫ", *described])
    else:
        lines.append(_references(dict(state), dict(card)))
    if chain.get("start_fixed") is True and name:
        lines.append(START_NOTE.format(name=name))
    lines.append(BACKGROUND_LOCK)
    if name:
        note = PREVIOUS_NOTE_OPPOSITE if chain.get("relation") == "opposite" else PREVIOUS_NOTE
        lines.append(note.format(name=name))
    lines.append(_LOCK)
    return "\n".join(lines)


def normalize_prompt_text(prompt: str, state: Mapping[str, Any], card: Mapping[str, Any]) -> str:
    """Новый текст пользователя с сохранением code-owned хвоста.

    Если у промта уже был служебный хвост (фон/референсы/запреты), применяем
    правку только к смысловой части и заново приклеиваем актуальный хвост.
    Так замена всего текста в UI не ломает проверку резолвера.
    """
    text = str(prompt or "").strip()
    try:
        suffix = prompt_suffix(state, card)
    except (KeyError, TypeError, ValueError):
        return text
    old = str(state.get("prompt") or "")
    if not old.endswith(suffix):
        return text
    if text.endswith("\n" + suffix):
        body = text[: -(len(suffix) + 1)].rstrip("\n")
    elif text.endswith(suffix):
        body = text[: -len(suffix)].rstrip("\n")
    elif text == suffix:
        body = ""
    else:
        body = text
    body = body.strip()
    return f"{body}\n{suffix}" if body else suffix


def prompt_body(prompt: str, state: Mapping[str, Any], card: Mapping[str, Any]) -> str | None:
    """Return the semantic body, or None when the code-owned suffix is absent."""
    suffix = prompt_suffix(state, card)
    if prompt == suffix:
        return ""
    if prompt.endswith("\n" + suffix):
        return prompt[: -len(suffix) - 1].rstrip("\n")
    if prompt.endswith(suffix):
        return prompt[: -len(suffix)].rstrip("\n")
    return None
