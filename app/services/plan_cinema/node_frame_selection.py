"""Pure, source-anchored choice of representative pictures from verified candidates.

For an ordinary frame ``contract.start`` is the primary picture slot, NOT a public
START assertion. ``image_selection.source_phase`` binds it to its original source.
"""
from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from typing import Any

VISUAL_BUDGET = 150
SELECTION_INSTRUCTION = (
    "Выбери смысловой момент КАДРА, не автоматически START. Отсутствие точности не означает пару. "
    "Обычно нужен один КАДР: выбери начало или конец из проверенных кандидатов по действию и задаче. "
    "Непрерывная ходьба/речь и само отличие состояний не требуют пары. Пара разрешена только при исходной "
    "точности старт/конец и обосновании: что важного в начале уже не будет видно в середине/конце. "
    "Для пары укажи важное_начало и почему_не_видно_позже; иначе тип кадр. "
    "Верни выбор={тип:кадр|старт/конец,момент:начало|конец,причина:...,цитата:точная цитата источника}. "
    "Напиши визуальная_постановка (до 150 символов) и опоры_постановки (точные цитаты из камеры/задачи "
    "выбранного кандидата). Объясни конкретный ракурс главного участника, крупность, экранное место и "
    "видимое окружение только по источнику. Профиль — боковая сторона лица, НЕ анфас и НЕ 3/4; "
    "если ракурс неприменим, не изобретай положение лица. Не назначай главного участника без исходного указания. "
    "Предметы в кадре подтверждай направлением/окружением; фокус не доказывает видимость нового предмета. "
    "Не включай описание локации и её паспорт. Не перечисляй отсутствующих людей и не пиши, что их нет в кадре. "
    "Описывай только видимых персонажей; предметное окружение и ориентацию референса сохрани. "
    "Не добавляй предметы, стиль или новую камеру. "
    "промт_картинки — полный авторский текст с заголовком КАДР:, визуальной постановкой и ВСЕМИ обязательными "
    "фрагментами выбранного кандидата дословно, сохраняя роли полей. Это НЕ команда скопировать основу: "
    "постановка должна раскрыть конкретный кадр. Итог с референсами <=4900, ничего не обрезать. "
    "Для кадра ключ промт_картинки_конец запрещён даже пустой. Только для разрешённой пары верни также "
    "промт_картинки_конец, визуальная_постановка_конец и опоры_постановки_конец; заголовки СТАРТ: и КОНЕЦ:."
)


def uses_selection(card: Mapping[str, Any]) -> bool:
    return isinstance(((card.get("image_prompt") or {}).get("start") or {}).get("shot_data"), Mapping)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def _pair_allowed(card: Mapping[str, Any]) -> bool:
    filming = card.get("съемка") or {}
    return filming.get("точность") == "старт/конец" and isinstance(filming.get("причина_пары"), str) and bool(filming["причина_пары"].strip())


def selection_quote_sources(card: Mapping[str, Any], phase: str) -> list[str]:
    """Exact model-visible evidence for choosing this phase, not optical anchors."""
    state = (card.get("image_prompt") or {}).get(phase) or {}
    data = state.get("shot_data") or {}
    return list(dict.fromkeys(text for text in [
        str(card.get("действие") or ""), str((card.get("съемка") or {}).get("задача") or ""),
        *[str(data.get(key) or "") for key in ("задача", "оптика_шота", "кто_где", "позы", "эмоции")],
    ] if text.strip()))


def candidate_input(card: dict[str, Any]) -> dict[str, Any]:
    from app.services.plan_cinema.direct_prompt_node import LIMIT, _prompt_basis, finalize

    candidates = {}
    for phase, name in (("start", "начало"), ("end", "конец")):
        state = card["image_prompt"].get(phase)
        if not isinstance(state, dict):
            continue
        basis = _prompt_basis(state, "frame")
        # This is an advisory budget for the model, not a deterministic prompt.
        # Only the actual model-authored final prompt is subject to the limit.
        overhead = len(finalize("x", {"visible_characters": state.get("visible_characters", [])}, card, "")) - 1
        remaining = LIMIT - len(basis) - overhead - 1
        public_data = copy.deepcopy(state.get("shot_data"))
        if isinstance(public_data, dict) and public_data.get("positive_frame_only"):
            # Raw camera remains in the signed contract for source validation;
            # its complete, sanitized, labelled optics is the model-facing view.
            public_data.pop("камера", None)
            public_data.pop("исключения", None)
            public_data.pop("геометрия_локации", None)
        candidates[name] = {"основа": basis, "обязательные_фрагменты": copy.deepcopy(state.get("required_text", [])),
                            "источники_цитаты_выбора": selection_quote_sources(card, phase),
                            "данные": public_data, "бюджет_постановки": VISUAL_BUDGET}
    return {"допустимые_типы": ["кадр", "старт/конец"] if _pair_allowed(card) else ["кадр"],
            "действие": card.get("действие", ""), "задача": (card.get("съемка") or {}).get("задача", ""),
            "причина_пары_источник": (card.get("съемка") or {}).get("причина_пары"), "кандидаты": candidates}


def validate_selection(card: Mapping[str, Any], choice: Any) -> dict[str, str]:
    if not isinstance(choice, Mapping):
        raise ValueError("Нужен явный выбор смыслового кадра с цитатой источника")
    kind, moment = choice.get("тип"), choice.get("момент")
    reason, quote = choice.get("причина"), choice.get("цитата")
    if kind not in ("кадр", "старт/конец") or moment not in ("начало", "конец"):
        raise ValueError("Неверный тип или момент кадра")
    if not isinstance(reason, str) or not reason.strip() or not isinstance(quote, str) or not quote.strip():
        raise ValueError("Выбор требует причину и точную цитату")
    phase = "start" if moment == "начало" else "end"
    state = (card.get("image_prompt") or {}).get(phase)
    if not isinstance(state, Mapping):
        raise ValueError("Выбранный момент не подтверждён кандидатом")
    data = state.get("shot_data") or {}
    sources = selection_quote_sources(card, phase)
    if not any(quote in source for source in sources):
        raise ValueError("Цитата выбора не найдена в переданных источниках выбранного момента: " + str(quote)
                         + "; допустимые источники: " + repr(sources))
    if kind == "старт/конец":
        if not _pair_allowed(card) or moment != "начало":
            raise ValueError("Пара без явного исходного обоснования важного начала запрещена")
        if any(not isinstance(choice.get(key), str) or not choice[key].strip() for key in ("важное_начало", "почему_не_видно_позже")):
            raise ValueError("Пара требует важное начало и причину его невидимости позже")
        if not isinstance((card.get("image_prompt") or {}).get("end"), Mapping):
            raise ValueError("Конец пары не подтверждён")
    marker = {"kind": "frame" if kind == "кадр" else "pair", "source_phase": phase if kind == "кадр" else "both",
              "reason": reason, "source_quote": quote}
    if kind == "старт/конец":
        marker.update(важное_начало=choice["важное_начало"], почему_не_видно_позже=choice["почему_не_видно_позже"])
    return marker


def _validate_visual(row: Mapping[str, Any], state: Mapping[str, Any], *, end: bool = False, frame: bool = True, enforce_length: bool = True) -> None:
    from app.services.plan_cinema.direct_prompt_node import finalize

    suffix = "_конец" if end else ""
    visual, anchors = row.get("визуальная_постановка" + suffix), row.get("опоры_постановки" + suffix)
    body = row.get("промт_картинки" + suffix)
    if not isinstance(visual, str) or not visual.strip():
        raise ValueError("Нужна непустая визуальная постановка")
    if not isinstance(body, str) or visual not in body:
        raise ValueError("Полный промпт обязан содержать авторскую визуальную постановку")
    expected_header = "КАДР:" if frame else ("КОНЕЦ:" if end else "СТАРТ:")
    if not body.startswith(expected_header) or (frame and re.search(r"(?m)^(?:START|END|СТАРТ|КОНЕЦ)\s*:", body)):
        raise ValueError("Обычный кадр не должен называться START/END")
    data = state.get("shot_data") or {}
    sources = [data.get("задача", ""), data.get("оптика_шота", ""), *_strings(data.get("камера"))]
    if not isinstance(anchors, list) or not anchors or any(not isinstance(anchor, str) or not anchor.strip() or not any(anchor in source for source in sources) for anchor in anchors):
        raise ValueError("Опоры постановки должны быть точными фрагментами выбранной камеры/задачи")
    codes = set(re.findall(r"\bc\d{2,}\b", visual, re.IGNORECASE))
    if codes - {person["code"] for person in state.get("visible_characters", [])}:
        raise ValueError("Постановка добавляет невидимого персонажа")
    finalize(body, dict(state), {}, "", enforce_length=enforce_length)  # Required optical roles and physical facts must still be exact.


def apply_selection(card: dict[str, Any], row: Mapping[str, Any], *, enforce_length: bool = True) -> dict[str, Any]:
    """Return an isolated publication candidate; never mutate raw Shots or source candidates."""
    marker = validate_selection(card, row.get("выбор"))
    selected = copy.deepcopy(card)
    contract = selected["image_prompt"]
    if marker["kind"] == "frame":
        if "промт_картинки_конец" in row:
            raise ValueError("КАДР: неожиданный END запрещён")
        state = contract[marker["source_phase"]]
        _validate_visual(row, state, enforce_length=enforce_length)
        contract["start"], contract["end"] = state, None
        selected["промт_картинки_конец"] = ""
    else:
        _validate_visual(row, contract["start"], frame=False, enforce_length=enforce_length)
        _validate_visual(row, contract["end"], end=True, frame=False, enforce_length=enforce_length)
    contract["image_selection"] = marker
    for phase, suffix in (("start", ""), ("end", "_конец")):
        state = contract.get(phase)
        if isinstance(state, dict):
            state["shot_data"]["визуальная_постановка"] = row["визуальная_постановка" + suffix]
            state["shot_data"]["опоры_постановки"] = copy.deepcopy(row["опоры_постановки" + suffix])
    return selected
