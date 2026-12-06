"""Actual LLM 'Промты картинок' node for unified Shots, without prepared backgrounds."""
from __future__ import annotations

import copy
import os
import re
from pathlib import Path
from typing import Any

from app.services.plan_cinema.direct_shot_images import compile_cards, location_reference
from app.services.plan_cinema.direct_shot_prompts import source_fingerprint
from app.services.plan_cinema.node_frame_selection import (
    SELECTION_INSTRUCTION,
    apply_selection,
    candidate_input,
    uses_selection,
)

LIMIT = 4900
SOURCE_MODE = "shots_direct_node_v1"
DIRECT_MASTER = (
    "ПРЯМОЙ МАСТЕР ПРОМПТОВ ИЗ ЕДИНОЙ СЪЕМКИ. Единственный источник — проверенные данные каждой фазы. "
    "Сохраняй полные физические места, позы и эмоции видимых персонажей, задачу и точную камеру. Не добавляй стиль. "
    "Не включай текстовое описание локации, её паспорт или блок контекста локации в промпт. "
    "Не перечисляй отсутствующих персонажей и не пиши исключения людей, их теней, силуэтов или отражений. "
    "Укажи положительно персонажей в кадре и их видимые части тела. "
    "Не изменяй камеру, не пересчитывай проекцию и экранные стороны. Полный референс локации "
    "используется целиком: не вырезай панели, не рисуй коллаж или сетку. "
    "Сохраняй понятную ориентацию референса словами и предметное окружение именно этого кадра."
)
_METADATA_TEMPLATE = "\n".join("{{" + key + "}}" for key in (
    "кадр_id", "состояние", "камера", "цель", "пространство", "персонажи", "фон", "референсы"))
_LOCK = "Без текста, сеток и панелей."


def _references(state: dict, card: dict) -> str:
    labels = ["Image 1 — локация целиком, не камера/кадрирование."]
    labels.extend(f"Image {index} — внешность {person['code']}."
                  for index, person in enumerate(state["visible_characters"], 2))
    offset = len(labels) + 1
    labels.extend(f"Image {index} — предмет {code}." for index, code in enumerate(card.get("предметы", []), offset))
    return "Рефы: " + " ".join(labels)


def finalize(body: Any, state: dict, card: dict, style: str) -> str:
    if not isinstance(body, str) or not body.strip():
        raise ValueError("Модель не вернула полный промпт")
    required = state.get("required_text", [])
    if not isinstance(required, list) or any(not isinstance(text, str) or not text.strip() for text in required):
        raise ValueError("Некорректные обязательные фрагменты исходного шота")
    missing = [text for text in required if text not in body]
    if missing:
        raise ValueError("Промпт опустил обязательные полные данные шота: " + "; ".join(missing))
    data = state.get("shot_data") or {}
    if isinstance(data, dict) and data.get("positive_frame_only"):
        if re.search(r"КОНТЕКСТ ЛОКАЦИИ|ИСКЛЮЧЕНИЕ ЛЮДЕЙ|ПАСПОРТ ЛОКАЦИИ", body, re.IGNORECASE):
            raise ValueError("Удалённые описание локации и исключения людей не допускаются")
    drawable_text = body
    if isinstance(data, dict) and not data.get("positive_frame_only"):
        for key in ("контекст_мира", "исключения"):
            block = data.get(key)
            if isinstance(block, str) and block:
                drawable_text = drawable_text.replace(block, "")
    allowed = {person["code"] for person in state.get("visible_characters", [])}
    extras = set(re.findall(r"\bc\d{2,}\b", drawable_text, flags=re.IGNORECASE)) - allowed
    if extras:
        raise ValueError("Лишние персонажи вне разрешённого контекста: " + ", ".join(sorted(extras)))
    del style  # Legacy call compatibility only; image prompts never receive style.
    result = "\n\n".join(part for part in (body.strip(), _references(state, card), _LOCK) if part)
    if len(result) > LIMIT:
        raise ValueError(f"Промпт {len(result)} > {LIMIT}; ничего не обрезано")
    return result


def _prompt_basis(state: dict[str, Any], phase: str) -> str:
    required = state.get("required_text", [])
    optics = (state.get("shot_data") or {}).get("оптика_шота")
    if isinstance(optics, str) and optics:
        required = [optics, *[text for text in required if text != optics]]
    maximal = [text for text in required if not any(text != other and text in other for other in required)]
    header = "КАДР" if phase == "frame" else phase.upper()
    return header + ": один неподвижный момент, не монтаж и не коллаж.\n" + "\n".join(dict.fromkeys(maximal))


def prompt_input(card: dict[str, Any]) -> dict[str, Any]:
    contract = card["image_prompt_v2"]
    for phase in ("start", "end"):
        state = contract.get(phase)
        if not isinstance(state, dict):
            continue
        data, location = state.get("shot_data"), state.get("location")
        if isinstance(data, dict) and isinstance(location, dict) and location.get("layout") == "two_views_9x16":
            orientation = data.get("ориентация_локации")
            if not isinstance(orientation, str) or not orientation.strip():
                raise ValueError(f"{card.get('id')} {phase}: отсутствует проверенная ориентация верхнего/нижнего вида локации")
    if uses_selection(card):
        return {"id": card["id"], "точность": (card.get("съемка") or {}).get("точность"),
                "выбор_кадра": candidate_input(card)}
    result = {"id": card["id"], "точность": (card.get("съемка") or {}).get("точность"),
              "начало": contract["start"]["prompt"], "refs_start": _references(contract["start"], card)}
    if isinstance(contract["start"].get("shot_data"), dict):
        result["данные_начала"] = copy.deepcopy(contract["start"]["shot_data"])
    if "required_text" in contract["start"]:
        result["обязательные_фрагменты_начала"] = copy.deepcopy(contract["start"]["required_text"])
        result["неизменяемая_основа_начала"] = _prompt_basis(contract["start"], "start")
    if contract.get("end") is not None:
        result.update(конец=contract["end"]["prompt"], refs_end=_references(contract["end"], card))
        if "required_text" in contract["end"]:
            result["обязательные_фрагменты_конца"] = copy.deepcopy(contract["end"]["required_text"])
            result["неизменяемая_основа_конца"] = _prompt_basis(contract["end"], "end")
        if isinstance(contract["end"].get("shot_data"), dict):
            result["данные_конца"] = copy.deepcopy(contract["end"]["shot_data"])
    return result


def validate_prompt_row(row: dict[str, Any], card: dict[str, Any]) -> None:
    if not isinstance(row.get("промт_картинки"), str) or not row["промт_картинки"].strip():
        raise ValueError("Отсутствует промт START")
    if card["image_prompt_v2"].get("end") is None:
        if "промт_картинки_конец" in row:
            raise ValueError("одна картинка: неожиданный END/конец запрещён")
    elif not isinstance(row.get("промт_картинки_конец"), str) or not row["промт_картинки_конец"].strip():
        raise ValueError("Для пары нужен END/конец")
    for phase, field in (("start", "промт_картинки"), ("end", "промт_картинки_конец")):
        state = card["image_prompt_v2"].get(phase)
        if isinstance(state, dict) and (state.get("shot_data") or {}).get("оптика_шота"):
            if row.get(field) != _prompt_basis(state, phase):
                raise ValueError(f"{phase}: ответ не равен неизменяемой основе шота; добавления и смена ролей запрещены")


async def run_prompts(session: Any, project: Any, *, node_key: str, max_attempts: int = 2) -> Any:
    if max_attempts not in (1, 2):
        raise ValueError("Промпты: допустимо одна попытка или одна корректировка")
    from sqlalchemy import select

    from app.models import Frame
    from app.services.plan_cinema import apply, nodes

    scenes = await apply.load_scenes(session, project)
    raw_scope = os.getenv("PLAN_CINEMA_SCENES", "").strip()
    if raw_scope:
        numbers = {int(value) for value in raw_scope.split(",") if value.strip()}
        scenes = [frame for frame in scenes if int(frame.number) in numbers]
    shot_ids = [value.strip() for value in os.getenv("PLAN_CINEMA_SHOT_IDS", "").split(",") if value.strip()] or None
    if not scenes:
        raise ValueError("Промты картинок: нет выбранных сцен")
    characters = await apply.load_characters(session, project)
    backgrounds = await apply.load_backgrounds(session, project)
    reports: list[dict[str, Any]] = []
    prepared = []
    for frame in scenes:
        original = copy.deepcopy(frame.attrs or {})
        _, selected = compile_cards(project, frame, characters, backgrounds, _METADATA_TEMPLATE, shot_ids, metadata_only=True)
        location = location_reference(project, original, backgrounds)
        inputs = [prompt_input(card) for card in selected]
        for card in selected:
            for phase in ("start", "end"):
                state = card["image_prompt_v2"].get(phase)
                if isinstance(state, dict) and "required_text" in state:
                    finalize(_prompt_basis(state, phase), state, card, "")
        prepared.append((frame, original, selected, location, inputs))
    for frame, _original, selected, location, inputs in prepared:
        visible_codes = {person["code"] for card in selected for phase in ("start", "end")
                         for person in (card["image_prompt_v2"].get(phase) or {}).get("visible_characters", [])}
        visible_registry = {code: value for code, value in characters.items() if code in visible_codes}
        instruction = (
            "АКТУАЛЬНЫЙ КОНТРАКТ НОДЫ ДЛЯ ЕДИНОЙ СЪЕМКИ (заменяет старые инструкции о Фонах/панелях):\n"
            "Составь полные промпты изображений строго из предоставленных состояний и данных каждой фазы. "
            "Если есть неизменяемая_основа_начала/конца, значение промт_картинки/промт_картинки_конец — ДОСЛОВНО вся соответствующая основа. "
            "Это уже готовый обязательный текст, не справка для пересказа. Ничего из основы не сокращай, не перефразируй и не добавляй от себя. "

            "Не придумывай новую камеру, не пересчитывай экранные стороны, не меняй позы и состав видимых. "
            "Один неподвижный момент, не действие целиком. Персонажа, отсутствующего в START, не показывай раньше входа. "
            "Отдельная нода Фоны не используется: полный исходник локации всегда Image 1. "
            "Сохрани полностью кто_где, позы, эмоции, задачу съемки и все данные камеры соответствующей фазы. "
            "Все обязательные_фрагменты соответствующей фазы включи дословно и полностью; отсутствие любого фрагмента отклонит ответ. "
            "Сохраняй места, расстояния, позы, эмоции и видимые части тела перечисленных персонажей. "
            "Пиши только положительный состав кадра. Не включай описание локации или её паспорт. "
            "Не перечисляй отсутствующих персонажей и не добавляй блок исключения людей. "
            "Для конца используй его собственное состояние, а не позы начала. "
            "Верхний/нижний вид референса выбирай только по ориентации_локации и сторонам света; не угадывай их. "
            "Не добавляй стиль, визуальные стилизации или STYLE; стиль из старого мастера не применяется. "
            "Не пиши нумерацию референсов в теле: код добавит её один раз. "
            "Итог вместе с референсами и физическими ограничениями строго <=4900 символов; без обрезки. "
            "Верни JSON {\"кадры\":[{\"id\":\"...\",\"промт_картинки\":\"полный START\"}]}. "
            "Только если вход содержит конец (точность старт/конец), добавь промт_картинки_конец с полным END. "
            "Для точности одна картинка запрещён ключ промт_картинки_конец, даже пустой. "
            "Только указанные id, без редактирования Шотов.\n"
            + nodes._json({"сцена": frame.number,
                           "референс_локации": {key: location.get(key) for key in ("code", "layout")},
                           "персонажи": visible_registry, "кадры": inputs})
        )
        selecting = any(uses_selection(card) for card in selected)
        if selecting:
            instruction = SELECTION_INSTRUCTION + (
                "\nВерни только JSON без вопросов. Лимит 4900 — ОТДЕЛЬНО ДЛЯ КАЖДОГО ИТОГОВОГО ПРОМПТА, "
                "НЕ для всего JSON и НЕ для суммы четырёх кадров. Суммарный ответ четырёх кадров может быть >20000 символов. "
                "Каждый промпт = заголовок КАДР: + визуальная постановка + полная основа ВЫБРАННОГО кандидата; "
                "повторный заголовок не нужен. Вложенные обязательные фрагменты в основе уже есть, не дублируй их. "
                "Итог каждого <=4900 С УЧЁТОМ референсов кода, но не JSON/выбора/опор.\n"
                "Причины, цитаты и метаданные выбора в лимит промпта не входят. Каждый кандидат уже проверен кодом "
                "отдельно с запасом под постановку; не отказывай из-за суммы обязательных фрагментов разных кадров.\n"
            ) + nodes._json({
                "сцена": frame.number, "персонажи": visible_registry, "кадры": inputs,
                "формат": {"кадры": [{"id": "...", "выбор": {"тип": "кадр", "момент": "конец", "причина": "...", "цитата": "..."},
                                       "визуальная_постановка": "...", "опоры_постановки": ["..."], "промт_картинки": "КАДР: полный текст"}]}})
        request = DIRECT_MASTER + "\n\n" + instruction
        exact_rows = []
        for card, value in zip(selected, inputs, strict=True):
            if "неизменяемая_основа_начала" not in value:
                continue
            row = {"id": card["id"], "промт_картинки": value["неизменяемая_основа_начала"]}
            if "неизменяемая_основа_конца" in value:
                row["промт_картинки_конец"] = value["неизменяемая_основа_конца"]
            exact_rows.append(row)
        if not selecting and len(exact_rows) == len(selected):
            request += "\nПоследнее уточнение: верни следующий JSON целиком, текст каждого промпта дословно, без сокращений. Это обязательный результат, не пример:\n" + nodes._json({"кадры": exact_rows})
        initial_request = request
        generated = []
        for attempt in range(max_attempts):
            payload = await nodes._ask_json(project, node_key, request, "Промты картинок только заданных состояний: одна картинка либо необходимая пара.")
            try:
                rows = payload.get("кадры") if isinstance(payload, dict) else None
                if not isinstance(rows, list) or sorted(row.get("id", "") for row in rows) != sorted(card["id"] for card in selected):
                    raise ValueError("Неверный состав id промптов")
                by_id = {row["id"]: row for row in rows}
                generated = copy.deepcopy(selected)
                for index, card in enumerate(generated):
                    source_card = selected[index]
                    row = by_id[card["id"]]
                    if uses_selection(source_card):
                        card = apply_selection(source_card, row)
                        generated[index] = card
                    else:
                        validate_prompt_row(row, card)
                    contract = card["image_prompt_v2"]
                    for phase, field in (("start", "промт_картинки"), ("end", "промт_картинки_конец")):
                        if contract.get(phase) is None:
                            card[field] = ""
                            continue
                        contract[phase]["prompt"] = finalize(by_id[card["id"]].get(field), contract[phase], card, "")
                        card[field] = contract[phase]["prompt"]
                    contract.update(source_mode=SOURCE_MODE, prompt_node=node_key)
                break
            except (ValueError, KeyError, TypeError) as exc:
                if attempt + 1 >= max_attempts:
                    raise
                request = initial_request + "\nИсправь отказ проверки: " + str(exc)
        # Refresh before writing: never replace a concurrently edited raw shot ladder.
        await session.execute(select(Frame).where(Frame.id == frame.id).execution_options(populate_existing=True))
        current = frame.attrs or {}
        fresh_characters = await apply.load_characters(session, project)
        fresh_backgrounds = await apply.load_backgrounds(session, project)
        fresh_location = location_reference(project, current, fresh_backgrounds)
        for card in selected:
            present: dict[str, Any] = next((row for row in current.get("кадры", []) if row.get("id") == card["id"]), {})
            if source_fingerprint(present, current, fresh_characters, fresh_location) != card["image_prompt_v2"]["source_fingerprint"]:
                raise ValueError("Шоты или референсы изменились во время работы ноды; запись отменена")
        by_id = {card["id"]: card for card in generated}
        merged = [by_id.get(card.get("id"), copy.deepcopy(card)) for card in current.get("кадры", [])]
        await apply.write_scene_attrs(session, project, str(frame.uuid), {"кадры": merged})
        if merged and merged[0].get("id") in by_id:
            frame.image_prompt = merged[0]["промт_картинки"]
        await session.commit()
        reports.append({"сцена": frame.number, "id": list(by_id), "max_chars": max(len(card[field]) for card in generated for field in ("промт_картинки", "промт_картинки_конец"))})
    path = apply.save_artifact(project, node_key, "direct-image-prompts-node.json", {"source_mode": SOURCE_MODE, "limit": LIMIT, "сцены": reports})
    return nodes.NodeResult(reply_text=f"Промты картинок: {sum(len(row['id']) for row in reports)} шотов; LLM, без Фонов; итог <=4900", output_paths=[Path(path)])
