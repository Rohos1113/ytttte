"""Actual LLM 'Промты картинок' node for unified Shots, without prepared backgrounds."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import uuid
from datetime import UTC, datetime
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
    data = state.get("shot_data")
    raw_chain = data.get("reference_chain") if isinstance(data, dict) else None
    chain: dict[str, Any] = raw_chain if isinstance(raw_chain, dict) else {}
    raw_previous = chain.get("previous")
    previous = raw_previous if isinstance(raw_previous, dict) else None
    if isinstance(previous, dict) and str(previous.get("name") or "").strip():
        self_start = (str(previous.get("shot_id") or "") == str(card.get("id") or "")
                      and previous.get("phase") == "start")
        if chain.get("start_fixed") is True:
            role = "старт этого шота; прошлый кадр той же стороны"
        elif chain.get("relation") == "opposite":
            role = ("старт этого шота; обратная сторона оси (±180°), фон не копировать"
                    if self_start else
                    "прошлый кадр той же сцены с обратной стороны оси (±180°), фон не копировать")
        else:
            role = "прошлый кадр той же стороны"
        labels.append(f"Image {len(labels) + 1} — референс {previous['name']} ({role}).")
    return "Рефы: " + " ".join(labels)


def finalize(body: Any, state: dict, card: dict, style: str, *, enforce_length: bool = True) -> str:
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
    del style  # Legacy call compatibility only; image prompts never receive style.
    result = "\n\n".join(part for part in (body.strip(), _references(state, card), _LOCK) if part)
    if enforce_length and len(result) > LIMIT:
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
    contract = card["image_prompt"]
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
    if card["image_prompt"].get("end") is None:
        if "промт_картинки_конец" in row:
            raise ValueError("одна картинка: неожиданный END/конец запрещён")
    elif not isinstance(row.get("промт_картинки_конец"), str) or not row["промт_картинки_конец"].strip():
        raise ValueError("Для пары нужен END/конец")
    for phase, field in (("start", "промт_картинки"), ("end", "промт_картинки_конец")):
        state = card["image_prompt"].get(phase)
        if isinstance(state, dict) and (state.get("shot_data") or {}).get("оптика_шота"):
            if row.get(field) != _prompt_basis(state, phase):
                raise ValueError(f"{phase}: ответ не равен неизменяемой основе шота; добавления и смена ролей запрещены")


def _location_reference(project: Any, attrs: dict, backgrounds: dict, card: Any = None) -> dict:
    """Call ``location_reference`` with allow_unready, tolerating legacy test doubles."""
    try:
        if card is not None:
            return location_reference(project, attrs, backgrounds, card, allow_unready=True)
        return location_reference(project, attrs, backgrounds, allow_unready=True)
    except TypeError as exc:
        if "allow_unready" not in str(exc):
            raise
        if card is not None:
            return location_reference(project, attrs, backgrounds, card)
        return location_reference(project, attrs, backgrounds)


def _attempt_report(project: Any, node_key: str, scene: int, ids: list[str], attempt: int,
                    request: str, payload: Any, error: BaseException | None) -> None:
    """Write one immutable diagnostic per attempt; never share response files between scenes."""
    data_dir = getattr(project, "data_dir", None)
    if not data_dir:
        return  # у учебных заглушек проекта нет диска; отчёт попытки не обязателен
    root = Path(data_dir) / "excel_gpt_uploads" / node_key / "attempts"
    root.mkdir(parents=True, exist_ok=True)
    response = json.dumps(payload, ensure_ascii=False, sort_keys=True) if payload is not None else ""
    causes: list[dict[str, Any]] = []
    current = error
    while current is not None and len(causes) < 8:
        causes.append({"type": type(current).__name__, "message": str(current),
                       "error_kind": (getattr(current, "context", {}) or {}).get("error_kind")})
        current = current.__cause__
    record = {"scene": scene, "shot_ids": ids, "attempt": attempt,
              "created_at": datetime.now(UTC).isoformat(), "accepted": error is None,
              "request_sha256": hashlib.sha256(request.encode()).hexdigest(), "request_chars": len(request),
              "response_sha256": hashlib.sha256(response.encode()).hexdigest() if payload is not None else None,
              "response_chars": len(response) if payload is not None else None, "errors": causes}
    target = root / f"scene-{scene:03d}-{uuid.uuid4().hex}.json"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)


def _accepted_unchanged(original: dict, compiled: dict, node_key: str) -> bool:
    old = original.get("image_prompt") or {}
    new = compiled.get("image_prompt") or {}
    current = (old.get("source_mode") == SOURCE_MODE and old.get("prompt_node") == node_key
               and old.get("source_fingerprint") == new.get("source_fingerprint")
               and old.get("status") == "ready")
    if not current:
        return False
    if old.get("authorship_policy") != "full-model-body-v1":
        for state in (old.get("start"), old.get("end")):
            if not isinstance(state, dict):
                continue
            visual = (state.get("shot_data") or {}).get("визуальная_постановка")
            if not isinstance(visual, str):
                continue
            marker = (old.get("image_selection") or {}).get("kind")
            label = "КАДР" if marker == "frame" else ("СТАРТ" if state is old.get("start") else "КОНЕЦ")
            basis = _prompt_basis(state, "frame").split("\n", 1)[1]
            assembled = label + ": один неподвижный момент, не монтаж и не коллаж.\n" + visual.strip() + "\n" + basis
            if state.get("prompt") == finalize(assembled, state, original, ""):
                return False
    for phase, field in (("start", "промт_картинки"), ("end", "промт_картинки_конец")):
        state = old.get(phase)
        if state is None:
            if original.get(field):
                return False
            continue
        prompt = original.get(field)
        if not isinstance(prompt, str) or not prompt or len(prompt) > LIMIT or state.get("prompt") != prompt:
            return False
        required = state.get("required_text") or []
        if any(not isinstance(text, str) or text not in prompt for text in required):
            from app.services.plan_cinema.prompt_shortening import verified_shortening

            if not verified_shortening(old, phase, state):
                return False
    return True


async def run_prompts(session: Any, project: Any, *, node_key: str, max_attempts: int = 2) -> Any:
    if max_attempts not in (1, 2):
        raise ValueError("Промпты: допустимо одна попытка или одна корректировка")
    from sqlalchemy import select

    from app.models import Frame
    from app.services.plan_cinema import apply, nodes
    from app.services.plan_cinema.locations_render import load_locations

    scenes = await apply.load_scenes(session, project)
    raw_scope = os.getenv("PLAN_CINEMA_SCENES", "").strip()
    if raw_scope:
        numbers = {int(value) for value in raw_scope.split(",") if value.strip()}
        scenes = [frame for frame in scenes if int(frame.number) in numbers]
    shot_ids = [value.strip() for value in os.getenv("PLAN_CINEMA_SHOT_IDS", "").split(",") if value.strip()] or None
    if not scenes:
        raise ValueError("Промты картинок: нет выбранных сцен")
    characters = await apply.load_characters(session, project)
    backgrounds = await load_locations(session, project)
    reports: list[dict[str, Any]] = []
    prepared = []
    for frame in scenes:
        original = copy.deepcopy(frame.attrs or {})
        _, selected = compile_cards(
            project, frame, characters, backgrounds, _METADATA_TEMPLATE, shot_ids,
            metadata_only=True, allow_unready_location=True,
        )
        originals = {card.get("id"): card for card in original.get("кадры", [])}
        selected = [card for card in selected if not _accepted_unchanged(originals.get(card["id"], {}), card, node_key)]
        if not selected:
            continue
        scene_code = str(original.get("фон") or "").strip()
        # У шотов с собственным фон_код ссылка выбирается по шоту, а не по сцене;
        # сценный референс нужен только для старых шотов без фон_код.
        needs_scene = any(
            not str(card.get("фон_код") or "").strip()
            or str(card.get("фон_код") or "").strip() == scene_code
            for card in selected
        )
        location = (
            _location_reference(project, original, backgrounds)
            if needs_scene else None
        )
        inputs = [prompt_input(card) for card in selected]
        prepared.append((frame, original, selected, location, inputs))
    async def execute_worker(item: Any) -> Any:
        frame, _original, selected, location, inputs = item
        visible_codes = {person["code"] for card in selected for phase in ("start", "end")
                         for person in (card["image_prompt"].get(phase) or {}).get("visible_characters", [])}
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
            "Цель: итог вместе с референсами и физическими ограничениями <=4900 символов; без обрезки. "
            "Если полные обязательные данные длиннее, не отказывай: верни их полностью; отдельный проход кода "
            "смыслово сократит текст и проверит сохранение всех фактов. "
            "Верни JSON {\"кадры\":[{\"id\":\"...\",\"промт_картинки\":\"полный START\"}]}. "
            "Только если вход содержит конец (точность старт/конец), добавь промт_картинки_конец с полным END. "
            "Для точности одна картинка запрещён ключ промт_картинки_конец, даже пустой. "
            "Только указанные id, без редактирования Шотов.\n"
            + nodes._json({"сцена": frame.number,
                           "референс_локации": {key: (location or {}).get(key) for key in ("code", "layout")},
                           "фон_коды_кадров": sorted({str(card.get("фон_код") or "") for card in selected if card.get("фон_код")}),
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
                "Причины, цитаты и метаданные выбора в лимит промпта не входят. Не отказывай из-за длины основы "
                "или суммы фрагментов разных кадров: верни полный текст; код отдельно выполнит смысловое сокращение "
                "слишком длинного промпта с проверкой сохранения фактов, никогда не обрезая строку.\n"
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
        repair_id = None
        previous_rows: dict[str, dict] = {}
        for attempt in range(max_attempts):
            payload = None
            try:
                payload = await nodes._ask_json(project, node_key, request, "Промты картинок только заданных состояний: одна картинка либо необходимая пара.")
                rows = payload.get("кадры") if isinstance(payload, dict) else None
                expected_ids = [repair_id] if repair_id else [card["id"] for card in selected]
                if not isinstance(rows, list) or sorted(row.get("id", "") for row in rows) != sorted(expected_ids):
                    raise ValueError("Неверный состав id промптов")
                by_id = {**previous_rows, **{row["id"]: row for row in rows}}
                previous_rows = copy.deepcopy(by_id)
                generated = copy.deepcopy(selected)
                for index, card in enumerate(generated):
                    source_card = selected[index]
                    row = by_id[card["id"]]
                    if uses_selection(source_card):
                        card = apply_selection(source_card, row, enforce_length=False)
                        generated[index] = card
                    else:
                        validate_prompt_row(row, card)
                    contract = card["image_prompt"]
                    for phase, field in (("start", "промт_картинки"), ("end", "промт_картинки_конец")):
                        if contract.get(phase) is None:
                            card[field] = ""
                            continue
                        from app.services.plan_cinema.prompt_shortening import shorten_prompt

                        prompt, evidence = await shorten_prompt(project, node_key, row.get(field), contract[phase], card)
                        contract[phase]["prompt"] = prompt
                        card[field] = prompt
                        if evidence is not None:
                            contract.setdefault("semantic_shortening", {})[phase] = evidence
                    contract.update(source_mode=SOURCE_MODE, prompt_node=node_key, prompt_author="llm", authorship_policy="full-model-body-v1")
                _attempt_report(project, node_key, int(frame.number), [card["id"] for card in selected], attempt + 1, request, payload, None)
                break
            except Exception as exc:
                from app.services.adaptive_batching import is_control_exception

                _attempt_report(project, node_key, int(frame.number), [card["id"] for card in selected], attempt + 1, request, payload, exc)
                if is_control_exception(exc) or len(selected) > 1:
                    raise
                if not isinstance(exc, (ValueError, KeyError, TypeError)) or attempt + 1 >= max_attempts:
                    raise
                request = initial_request + "\nИсправь отказ проверки: " + str(exc)
                if str(exc).startswith("Промпт ") and "> 4900" in str(exc) and previous_rows:
                    repair_id = card["id"]
                    repair_source = next(value for value in inputs if value["id"] == repair_id)
                    request = DIRECT_MASTER + "\nПерепиши ТОЛЬКО промпт шота " + repair_id + " так, чтобы итог каждого изображения вместе с референсами был <=4900 символов. Не обрезай строку; заново напиши полный верный текст, сохрани геометрию, видимых персонажей и обязательные факты. Ошибка точного измерения: " + str(exc) + "\nИсходник: " + nodes._json(repair_source) + "\nПрошлый ответ: " + nodes._json(previous_rows[repair_id]) + "\nВерни кадры с единственной записью этого id; остальные принятые ответы не переписывай."
                if selecting:
                    request += "\nПолный предыдущий ответ для адресного исправления: " + nodes._json(payload)
                    request += "\nВерни полный авторский промпт модели. Цитата выбора должна дословно совпадать с действием, задачей или камерой выбранного кандидата; не создавай цитату своими словами. Точные доступные источники и обязательные фрагменты уже переданы в выборе кадра. Исправь только замечание, не теряя остальные факты."
        return frame, selected, generated

    async def worker(item: Any) -> Any:
        from app.services.adaptive_batching import adaptive_ordered_batches

        frame, original, selected, location, inputs = item
        identity = {"authorship_policy": "full-model-body-v1", "scene": frame.number, "node": node_key, "master": DIRECT_MASTER,
                    "inputs": inputs, "sources": [card["image_prompt"]["source_fingerprint"] for card in selected]}
        data_dir = getattr(project, "data_dir", None)
        directory = (
            Path(data_dir) / "image-prompts-adaptive" / hashlib.sha256(nodes._json(identity).encode()).hexdigest()
            if data_dir else None
        )
        by_id = {value["id"]: value for value in inputs}

        async def call(part: list[dict], _prior: list[list[dict]]) -> list[dict]:
            result = await execute_worker((frame, original, part, location, [by_id[card["id"]] for card in part]))
            return result[2]

        parts = await adaptive_ordered_batches(selected, call=call, checkpoint_dir=directory, identity=identity)
        generated = [card for part in parts for card in part]
        if [card["id"] for card in generated] != [card["id"] for card in selected]:
            raise ValueError("Состав объединённых батчей промптов не совпадает с выбранными шотами")
        return frame, selected, generated

    async def commit(result: Any) -> None:
        frame, selected, generated = result
        # Refresh before writing: never replace a concurrently edited raw shot ladder.
        await session.execute(select(Frame).where(Frame.id == frame.id).execution_options(populate_existing=True))
        current = frame.attrs or {}
        fresh_characters = await apply.load_characters(session, project)
        fresh_backgrounds = await load_locations(session, project)
        scene_code = str(current.get("фон") or "").strip()
        default_location = None

        def location_for(present: dict[str, Any], code: str) -> dict[str, Any]:
            nonlocal default_location
            if code and code != scene_code:
                return _location_reference(project, current, fresh_backgrounds, present)
            if default_location is None:
                default_location = _location_reference(project, current, fresh_backgrounds)
            return default_location

        for card in selected:
            present: dict[str, Any] = next((row for row in current.get("кадры", []) if row.get("id") == card["id"]), {})
            code = str(present.get("фон_код") or card.get("фон_код") or "").strip()
            card_location = location_for(present, code)
            if source_fingerprint(present, current, fresh_characters, card_location) != card["image_prompt"]["source_fingerprint"]:
                raise ValueError("Шоты или референсы изменились во время работы ноды; запись отменена")
        by_id = {card["id"]: card for card in generated}
        merged = [by_id.get(card.get("id"), copy.deepcopy(card)) for card in current.get("кадры", [])]
        await apply.write_scene_attrs(session, project, str(frame.uuid), {"кадры": merged})
        if merged and merged[0].get("id") in by_id:
            frame.image_prompt = merged[0]["промт_картинки"]
        await session.commit()
        reports.append({"сцена": frame.number, "id": list(by_id), "max_chars": max(len(card[field]) for card in generated for field in ("промт_картинки", "промт_картинки_конец"))})
    await nodes._run_in_batches(
        prepared, worker, commit, size=4, stagger=0,
        project_id=getattr(project, "id", "?"), node_key=node_key, label=lambda item: item[0].number,
        rolling=True,
    )
    path = apply.save_artifact(project, node_key, "direct-image-prompts-node.json", {"source_mode": SOURCE_MODE, "limit": LIMIT, "сцены": reports})
    return nodes.NodeResult(reply_text=f"Промты картинок: {sum(len(row['id']) for row in reports)} шотов; LLM, без Фонов; итог <=4900", output_paths=[Path(path)])
